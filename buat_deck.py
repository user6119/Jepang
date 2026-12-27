"""
Membuat deck Anki (.apkg) dari Kanji_JFT_613.csv — versi robust.

Perbaikan utama vs versi sebelumnya:
- HTTP retry terbatas + timeout pendek (tidak menggantung).
- Paralelisasi 4 worker (ThreadPoolExecutor) untuk pencarian gambar/audio.
- Per-kata try/except: 1 error tidak crash semua.
- Progres real-time (flush=True).
- Cache terjemahan persisten (cache_translate.json).
- Laporan tanpa gambar selalu ditulis (try/finally).
- getdata() -> tobytes() (hindari deprecation Pillow).
- edge-tts dengan timeout 20 detik.
- Limit query & kandidat untuk mempercepat.
- MAX_WORDS env untuk uji cepat.
"""
import asyncio
import csv
import html
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import urllib.parse
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed

import genanki
import requests
from PIL import Image, ImageStat
from pykakasi import kakasi
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    import edge_tts
except Exception:
    edge_tts = None

# ---------- Konfigurasi ----------
CSV_FILE = "Kanji_JFT_613.csv"
KAISHI_APKG = "source/kaishi.apkg"
TEMPLATE_DIR = "template"
MEDIA_DIR = "media"
EXTRACT_DIR = "extracted_media"
AUDIO_CACHE_DIR = "audio_cache"
IMAGE_CACHE_DIR = "image_cache"
CACHE_KALIMAT = "cache_kalimat.json"
CACHE_TRANSLATE = "cache_translate.json"
LAPORAN_JSON = "laporan_tanpa_gambar.json"
LAPORAN_TXT = "laporan_tanpa_gambar.txt"
OUTPUT = "Kanji_JFT_613.apkg"
DECK_NAME = "Kanji JFT 613"
TTS_VOICE = "ja-JP-NanamiNeural"
GEMINI_MODEL = "gemini-2.0-flash"

MAX_IMAGE_WIDTH = 600
IMAGE_QUALITY = 80
MIN_YEAR = 2000
MIN_IMAGE_SIDE = 220
MIN_IMAGE_BYTES = 3000

MAX_WORKERS = int(os.environ.get("MAX_WORKERS", "4") or "4")
MAX_WORDS = int(os.environ.get("MAX_WORDS", "0") or "0")

HTTP_TIMEOUT_API = (4, 6)
HTTP_TIMEOUT_IMG = (5, 12)
HTTP_TIMEOUT_AUDIO = (4, 10)
TTS_TIMEOUT_SEC = 20

MODEL_ID = 1607392320
DECK_ID = 2059400110

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AnkiDeckBuilder/3.0; +https://github.com/user6119/Jepang)"
}

Image.MAX_IMAGE_PIXELS = 25_000_000

KAKASI = kakasi()
ZIP_LOCK = threading.Lock()
TRANSLATE_LOCK = threading.Lock()


def make_session():
    s = requests.Session()
    retry = Retry(
        total=1,
        connect=1,
        read=1,
        backoff_factor=0.4,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    s.headers.update(HEADERS)
    s.max_redirects = 5
    return s


SESSION = make_session()


def http_get(url, timeout=HTTP_TIMEOUT_API, **kwargs):
    try:
        return SESSION.get(url, timeout=timeout, **kwargs)
    except Exception:
        return None


def http_post(url, timeout=30, **kwargs):
    try:
        return SESSION.post(url, timeout=timeout, **kwargs)
    except Exception:
        return None


# ---------- Utility ----------
def baca(nama):
    with open(os.path.join(TEMPLATE_DIR, nama), encoding="utf-8") as f:
        return f.read()


def norm(s):
    s = (s or "").strip()
    s = s.replace("～", "").replace("~", "").replace("〜", "")
    s = re.sub(r"\s+", "", s)
    return s


def kandidat_kata(kata, yomi=""):
    hasil = set()
    k = (kata or "").strip()
    if k:
        hasil.add(k)
        hasil.add(norm(k))
        m = re.search(r"[（(]([^）)]+)[）)]", k)
        if m:
            isi = norm(m.group(1))
            luar = norm(re.sub(r"[（(][^）)]+[）)]", "", k))
            if isi:
                hasil.add(isi)
            if luar:
                hasil.add(luar)
        kn = norm(k)
        if kn.endswith("します"):
            base = kn[:-3]
            hasil.add(base + "する")
            if base:
                hasil.add(base)
        elif kn.endswith("ます"):
            stem = kn[:-2]
            hasil.add(stem)
            if stem:
                last = stem[-1]
                godan = {
                    "い": "う", "き": "く", "ぎ": "ぐ", "し": "す",
                    "ち": "つ", "に": "ぬ", "び": "ぶ", "み": "む", "り": "る"
                }
                if last in godan:
                    hasil.add(stem[:-1] + godan[last])
                hasil.add(stem + "る")
    y = (yomi or "").strip()
    if y:
        for bagian in re.split(r"[、／/,\s]+", y):
            b = norm(bagian)
            if b:
                hasil.add(b)
    return {h for h in hasil if h}


def furi_ke_ruby(teks):
    if not teks:
        return ""
    teks = re.sub(r"\]\s+(?=[一-龯々])", "]", teks)
    teks = re.sub(r"([一-龯々]+)\[([^\]]+)\]", r"<ruby>\1<rt>\2</rt></ruby>", teks)
    return teks


def teks_ke_furi_ruby(teks, kata_target=""):
    if not teks:
        return ""
    hasil = []
    for item in KAKASI.convert(teks):
        orig = item.get("orig", "")
        hira = item.get("hira", "")
        if re.search(r"[一-龯々]", orig) and hira and hira != orig:
            hasil.append(f"{orig}[{hira}]")
        else:
            hasil.append(orig)
    gabung = "".join(hasil)
    html_ruby = furi_ke_ruby(gabung)
    if kata_target:
        t = re.escape(kata_target)
        html_ruby = re.sub(rf"(?<!>)({t})(?!<)", r"<b>\1</b>", html_ruby, count=1)
    return html_ruby


NA_ADJ = {
    "好き", "上手", "苦手", "有名", "静か", "便利", "特別", "幸せ",
    "親切", "元気", "不便", "安全", "健康", "自由", "必要", "危険",
    "不安", "心配", "大切", "大変", "同じ", "最高", "普通", "丁寧",
    "日本的", "歴史的"
}

ADVERB = {
    "少し", "全部", "急に", "別に", "特に", "もう一度",
    "最近", "約", "毎朝", "毎日", "毎年", "先週", "今週",
    "来週", "今月", "来年", "今年", "去年", "昨年", "明日",
    "昨日", "今日", "今", "夕方", "午前", "午後"
}


def deteksi_kelas_kata(kata):
    k = (kata or "").strip()
    if not k:
        return ""
    if "～" in k or "~" in k or "〜" in k:
        return "AFIKS / POLA"
    if k.endswith("ます"):
        return "KATA KERJA"
    if k.endswith("な") or k in NA_ADJ or k.endswith("的"):
        return "KATA SIFAT -NA"
    if k in ADVERB:
        return "KATA KETERANGAN"
    if k.endswith("に") and k not in ("お金", "日曜日"):
        return "KATA KETERANGAN"
    if k.endswith("い") and k not in {"出会い", "最近"}:
        return "KATA SIFAT -I"
    return "KATA BENDA"


# ---------- Kaishi ----------
def baca_kaishi(path):
    if not os.path.isfile(path):
        print(f"[INFO] {path} tidak ditemukan.")
        return {}, {}

    os.makedirs(EXTRACT_DIR, exist_ok=True)
    media_map = {}
    with zipfile.ZipFile(path, "r") as zf:
        nama_entries = set(zf.namelist())
        if "media" in nama_entries:
            raw_media = zf.read("media")
            try:
                media_json = json.loads(raw_media.decode("utf-8"))
            except Exception:
                try:
                    import zstandard as zstd
                    media_json = json.loads(
                        zstd.ZstdDecompressor().decompress(raw_media).decode("utf-8")
                    )
                except Exception:
                    media_json = {}
            for entry_idx, fname in media_json.items():
                media_map[fname] = entry_idx

        db_entry = None
        for cand in ("collection.anki21b", "collection.anki21", "collection.anki2"):
            if cand in nama_entries:
                db_entry = cand
                break
        if not db_entry:
            return {}, media_map

        raw = zf.read(db_entry)
        if db_entry == "collection.anki21b" or raw[:4] != b"SQLi":
            try:
                import zstandard as zstd
                raw = zstd.ZstdDecompressor().decompress(raw)
            except Exception:
                return {}, media_map

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".sqlite")
        tmp.write(raw)
        tmp.close()
        conn = sqlite3.connect(tmp.name)
        cur = conn.cursor()

        field_names = None
        try:
            models_json = json.loads(cur.execute("SELECT models FROM col LIMIT 1").fetchone()[0])
            for _, m in models_json.items():
                fnames = [f["name"] for f in m.get("flds", [])]
                if any("Word Audio" in x or "Sentence Furigana" in x for x in fnames):
                    field_names = fnames
                    break
        except Exception:
            pass

        if not field_names:
            field_names = [
                "Word", "Word Reading", "Word Meaning", "Word Furigana",
                "Word Audio", "Sentence", "Sentence Meaning", "Sentence Furigana",
                "Sentence Audio", "Notes", "Pitch Accent", "Pitch Accent Notes",
                "Frequency", "Picture"
            ]
        idx = {name: i for i, name in enumerate(field_names)}

        def getf(flds, name):
            i = idx.get(name)
            if i is None or i >= len(flds):
                return ""
            return flds[i].strip()

        index = {}
        for (flds_raw,) in cur.execute("SELECT flds FROM notes").fetchall():
            flds = flds_raw.split("\x1f")
            word = getf(flds, "Word")
            reading = getf(flds, "Word Reading")
            audio = getf(flds, "Word Audio")
            sent_furi = getf(flds, "Sentence Furigana")
            sent = getf(flds, "Sentence")
            sent_meaning = getf(flds, "Sentence Meaning")
            if not word:
                continue
            data = {
                "audio": audio,
                "contoh_ruby": furi_ke_ruby(sent_furi or sent),
                "arti_kalimat": sent_meaning,
            }
            for key in kandidat_kata(word, reading):
                if key not in index:
                    index[key] = data

        conn.close()
        try:
            os.unlink(tmp.name)
        except Exception:
            pass
        print(f"[INFO] Kaishi dimuat: {len(index)} kunci.", flush=True)
        return index, media_map


def ekstrak_audio_kaishi(fname, media_map, zf, dest_name):
    if not fname or not media_map or not zf:
        return None
    entry = media_map.get(fname)
    if not entry:
        return None
    dest = os.path.join(AUDIO_CACHE_DIR, dest_name)
    if os.path.isfile(dest):
        return dest
    with ZIP_LOCK:
        try:
            if entry not in zf.namelist():
                return None
            data = zf.read(entry)
        except Exception:
            return None
    os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)
    try:
        with open(dest, "wb") as f:
            f.write(data)
    except Exception:
        return None
    return dest


# ---------- Audio web & TTS ----------
def simpan_audio_valid(resp, dest):
    if resp is None or resp.status_code != 200:
        return None
    ct = resp.headers.get("Content-Type", "")
    content = resp.content or b""
    if "audio" not in ct and content[:4] not in (b"OggS", b"ID3\x03", b"ID3\x04"):
        if len(content) < 1000:
            return None
    if len(content) > 5_000_000:
        return None
    os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)
    try:
        with open(dest, "wb") as f:
            f.write(content)
    except Exception:
        return None
    return dest


def cari_audio_wikimedia(kata, dest):
    try:
        q = urllib.parse.quote(f"filetype:audio {kata}")
        url = (
            "https://commons.wikimedia.org/w/api.php"
            f"?action=query&list=search&srsearch={q}&srnamespace=6&format=json&srlimit=5"
        )
        r = http_get(url, timeout=HTTP_TIMEOUT_API)
        if r is None or r.status_code != 200:
            return None
        for item in r.json().get("query", {}).get("search", []):
            title = item.get("title", "")
            if not title.lower().endswith((".ogg", ".mp3", ".wav", ".oga")):
                continue
            info_url = (
                "https://commons.wikimedia.org/w/api.php"
                f"?action=query&titles={urllib.parse.quote(title)}&prop=imageinfo"
                "&iiprop=url&format=json"
            )
            ri = http_get(info_url, timeout=HTTP_TIMEOUT_API)
            if ri is None or ri.status_code != 200:
                continue
            for _, p in ri.json().get("query", {}).get("pages", {}).items():
                ii = p.get("imageinfo", [])
                if ii and ii[0].get("url"):
                    ra = http_get(ii[0]["url"], timeout=HTTP_TIMEOUT_AUDIO)
                    hasil = simpan_audio_valid(ra, dest)
                    if hasil:
                        return hasil
    except Exception:
        pass
    return None


def cari_audio_wiktionary(kata, dest):
    try:
        url = f"https://ja.wiktionary.org/api/rest_v1/page/media-list/{urllib.parse.quote(kata)}"
        r = http_get(url, timeout=HTTP_TIMEOUT_API)
        if r is None or r.status_code != 200:
            url = f"https://en.wiktionary.org/api/rest_v1/page/media-list/{urllib.parse.quote(kata)}"
            r = http_get(url, timeout=HTTP_TIMEOUT_API)
        if r is None or r.status_code != 200:
            return None
        for it in r.json().get("items", []):
            if it.get("type") != "audio":
                continue
            src = it.get("srcset") or []
            if not src:
                continue
            src_url = src[0].get("src")
            if src_url.startswith("//"):
                src_url = "https:" + src_url
            ra = http_get(src_url, timeout=HTTP_TIMEOUT_AUDIO)
            hasil = simpan_audio_valid(ra, dest)
            if hasil:
                return hasil
    except Exception:
        pass
    return None


def cari_audio_ojad(kata, dest):
    try:
        url = f"https://www.gavo.t.u-tokyo.ac.jp/ojad/search/index/word:{urllib.parse.quote(kata)}"
        r = http_get(url, timeout=HTTP_TIMEOUT_API)
        if r is None or r.status_code != 200:
            return None
        matches = re.findall(r'(/ojad/sound4/mp3/[^"\']+\.mp3)', r.text)
        for m in matches[:3]:
            audio_url = "https://www.gavo.t.u-tokyo.ac.jp" + m
            ra = http_get(audio_url, timeout=HTTP_TIMEOUT_AUDIO, headers={**HEADERS, "Referer": url})
            hasil = simpan_audio_valid(ra, dest)
            if hasil:
                return hasil
    except Exception:
        pass
    return None


def cari_audio_manusia_web(kata, dest):
    for fn in (cari_audio_ojad, cari_audio_wiktionary, cari_audio_wikimedia):
        try:
            res = fn(kata, dest)
            if res:
                return res
        except Exception:
            continue
    return None


def buat_tts(teks, dest):
    if not edge_tts or not teks:
        return None
    os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)

    async def _run():
        comm = edge_tts.Communicate(teks, TTS_VOICE)
        await asyncio.wait_for(comm.save(dest), timeout=TTS_TIMEOUT_SEC)

    try:
        asyncio.run(_run())
        if os.path.isfile(dest) and os.path.getsize(dest) > 500:
            return dest
    except Exception as e:
        print(f"[WARN] TTS gagal untuk {teks}: {e}", flush=True)
    return None


# ---------- Filter gambar ----------
FORBIDDEN_KEYWORDS = [
    "black and white", "black-and-white", "b&w", "grayscale", "greyscale",
    "monochrome", "sepia", "vintage", "old photo", "historical", "archive",
    "antique", "retro", "19th century", "18th century", "17th century",
    "1800s", "1900s", "early 1900", "daguerreotype", "tintype", "cyanotype",
    "woodblock", "ukiyo-e", "ukiyoe", "painting", "drawing", "sketch",
    "illustration", "vector", "clipart", "clip art", "anime", "manga",
    "cartoon", "comic", "diagram", "map", "chart", "graph", "logo",
    "stamp", "poster", "postcard", "banner", "icon", "emblem", "engraving",
    "lithograph", "etching", "calligraphy", "scroll", "manuscript", "screenshot"
]

FORBIDDEN_CATEGORY_HINTS = [
    "illustration", "drawing", "painting", "ukiyo", "woodblock", "anime",
    "manga", "cartoon", "diagram", "map", "logo", "stamp", "poster",
    "engraving", "lithograph", "black and white", "monochrome", "sepia",
    "vintage", "historical images", "19th-century"
]

# Override Jepang: dipersingkat dari versi sebelumnya karena sudah tercakup
# di database; pertahankan yang paling sering gagal.
JAPAN_OVERRIDE = {
    "お茶": "Japanese green tea",
    "お酒": "Japanese sake",
    "和食": "Japanese cuisine washoku",
    "定食": "teishoku Japanese set meal",
    "旅館": "ryokan inn Japan",
    "温泉": "onsen hot spring Japan",
    "神社": "Shinto shrine Japan",
    "お寺": "Buddhist temple Japan",
    "駅": "train station Japan",
    "電車": "Japanese train",
    "着物": "kimono Japan",
    "祭り": "Japanese festival matsuri",
    "日本": "Mount Fuji Japan",
    "東京": "Tokyo skyline Japan",
    "京都": "Kyoto temple Japan",
    "正月": "Japanese New Year decoration",
    "寿司": "sushi Japan",
}


def _parse_year(date_str):
    if not date_str:
        return None
    m = re.search(r"\b(1[89]\d{2}|20\d{2})\b", str(date_str))
    if m:
        try:
            return int(m.group(1))
        except Exception:
            return None
    return None


def _teks_mengandung_forbidden(teks):
    if not teks:
        return False
    low = str(teks).lower()
    return any(kw in low for kw in FORBIDDEN_KEYWORDS)


def _kategori_forbidden(cats):
    if not cats:
        return False
    low = str(cats).lower()
    return any(hint in low for hint in FORBIDDEN_CATEGORY_HINTS)


def gambar_valid_warna(img):
    try:
        rgb = img.convert("RGB")
        hsv = rgb.convert("HSV")
        s_stat = ImageStat.Stat(hsv.getchannel("S"))
        mean_sat = s_stat.mean[0] if s_stat.mean else 0
        if mean_sat < 28:
            return False

        rgb_stat = ImageStat.Stat(rgb)
        stds = rgb_stat.stddev
        if max(stds) < 25 or (sum(stds) / 3.0) < 15:
            return False

        small = rgb.resize((80, 80))
        data = small.tobytes()  # hindari deprecation getdata
        total = len(data) // 3
        if total == 0:
            return False
        colorful = 0
        sepia_like = 0
        for i in range(0, len(data), 3):
            r, g, b = data[i], data[i + 1], data[i + 2]
            mx = max(r, g, b)
            mn = min(r, g, b)
            if mx - mn >= 18:
                colorful += 1
            if r > g > b and (r - b) > 15 and (r - g) < 60 and (g - b) < 45:
                sepia_like += 1

        if colorful / total < 0.15:
            return False
        if sepia_like / total > 0.80:
            return False
        return True
    except Exception:
        return False


def _lolos_filter_metadata(title, desc, cats, date_str, width=None, height=None):
    if _teks_mengandung_forbidden(title):
        return False
    if _teks_mengandung_forbidden(desc):
        return False
    if _kategori_forbidden(cats):
        return False
    year = _parse_year(date_str)
    if year is not None and year < MIN_YEAR:
        return False
    if width and height:
        if min(width, height) < MIN_IMAGE_SIDE:
            return False
        ratio = max(width, height) / max(1, min(width, height))
        if ratio > 3.2:
            return False
    return True


def simpan_gambar_valid(resp, dest, meta=None):
    if resp is None or resp.status_code != 200:
        return None
    ct = resp.headers.get("Content-Type", "")
    if "image" not in ct:
        return None
    content = resp.content or b""
    if len(content) < MIN_IMAGE_BYTES:
        return None
    if len(content) > 8_000_000:  # hindari file raksasa
        return None
    try:
        img = Image.open(io.BytesIO(content))
        img.load()
        if min(img.width, img.height) < MIN_IMAGE_SIDE:
            return None
        meta = meta or {}
        if not _lolos_filter_metadata(
            meta.get("title", ""), meta.get("desc", ""),
            meta.get("cats", ""), meta.get("date", ""),
            img.width, img.height
        ):
            return None
        if not gambar_valid_warna(img):
            return None
        img = img.convert("RGB")
        if img.width > MAX_IMAGE_WIDTH:
            ratio = MAX_IMAGE_WIDTH / img.width
            img = img.resize((MAX_IMAGE_WIDTH, int(img.height * ratio)), Image.LANCZOS)
        os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
        img.save(dest, "JPEG", quality=IMAGE_QUALITY, optimize=True)
        return dest
    except Exception:
        return None


def simpan_gambar_lokal(path, dest):
    try:
        img = Image.open(path)
        img.load()
        if not gambar_valid_warna(img):
            return None
        img = img.convert("RGB")
        if img.width > MAX_IMAGE_WIDTH:
            ratio = MAX_IMAGE_WIDTH / img.width
            img = img.resize((MAX_IMAGE_WIDTH, int(img.height * ratio)), Image.LANCZOS)
        os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
        img.save(dest, "JPEG", quality=IMAGE_QUALITY, optimize=True)
        return dest
    except Exception:
        return None


# ---------- Terjemahan dengan cache ----------
TRANSLATE_CACHE = {}


def load_translate_cache():
    if os.path.isfile(CACHE_TRANSLATE):
        try:
            with open(CACHE_TRANSLATE, encoding="utf-8") as f:
                TRANSLATE_CACHE.update(json.load(f))
        except Exception:
            pass


def save_translate_cache():
    try:
        with open(CACHE_TRANSLATE, "w", encoding="utf-8") as f:
            json.dump(TRANSLATE_CACHE, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def translate_id_to_en(text):
    if not text:
        return text
    key = text.strip().lower()
    with TRANSLATE_LOCK:
        if key in TRANSLATE_CACHE:
            return TRANSLATE_CACHE[key]
    hasil = text
    try:
        r = http_get(
            "https://api.mymemory.translated.net/get",
            timeout=HTTP_TIMEOUT_API,
            params={"q": text, "langpair": "id|en"},
        )
        if r is not None and r.status_code == 200:
            cand = r.json().get("responseData", {}).get("translatedText", "")
            if cand and cand.lower() != text.lower():
                hasil = cand
    except Exception:
        pass
    with TRANSLATE_LOCK:
        TRANSLATE_CACHE[key] = hasil
    return hasil


def cari_gambar_wikimedia(query, dest):
    try:
        q = urllib.parse.quote(f"filetype:bitmap {query}")
        url = (
            "https://commons.wikimedia.org/w/api.php"
            f"?action=query&generator=search&gsrsearch={q}&gsrnamespace=6&gsrlimit=5"
            "&prop=imageinfo&iiprop=url|extmetadata|size&iiurlwidth=600&format=json"
        )
        r = http_get(url, timeout=HTTP_TIMEOUT_API)
        if r is None or r.status_code != 200:
            return None
        pages = r.json().get("query", {}).get("pages", {})
        # Sort by index agar hasil paling relevan diproses dulu
        items = sorted(pages.values(), key=lambda p: p.get("index", 999))
        for p in items:
            title = p.get("title", "")
            if not title.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                continue
            if _teks_mengandung_forbidden(title):
                continue
            ii = p.get("imageinfo", [])
            if not ii:
                continue
            info = ii[0]
            img_url = info.get("thumburl") or info.get("url")
            if not img_url:
                continue
            extmeta = info.get("extmetadata", {}) or {}
            desc = extmeta.get("ImageDescription", {}).get("value", "")
            cats = extmeta.get("Categories", {}).get("value", "")
            date_str = (
                extmeta.get("DateTimeOriginal", {}).get("value", "")
                or extmeta.get("DateTime", {}).get("value", "")
            )
            if not _lolos_filter_metadata(
                title, desc, cats, date_str,
                info.get("width"), info.get("height")
            ):
                continue
            ra = http_get(img_url, timeout=HTTP_TIMEOUT_IMG)
            hasil = simpan_gambar_valid(
                ra, dest,
                meta={"title": title, "desc": desc, "cats": cats, "date": date_str}
            )
            if hasil:
                return hasil
    except Exception:
        pass
    return None


def cari_gambar_openverse(query, dest):
    try:
        url = "https://api.openverse.org/v1/images/"
        params = {
            "q": query,
            "page_size": 5,
            "license_type": "all-cc",
            "mature": "false",
        }
        r = http_get(url, timeout=HTTP_TIMEOUT_API, params=params)
        if r is None or r.status_code != 200:
            return None
        for item in r.json().get("results", []):
            title = item.get("title") or ""
            tags_list = item.get("tags") or []
            tags = " ".join([t.get("name", "") for t in tags_list if isinstance(t, dict)])
            date_str = item.get("created_at") or item.get("date_taken") or ""
            w = item.get("width")
            h = item.get("height")
            if not _lolos_filter_metadata(title, tags, "", date_str, w, h):
                continue
            img_url = item.get("url") or item.get("thumbnail")
            if not img_url:
                continue
            ra = http_get(img_url, timeout=HTTP_TIMEOUT_IMG)
            hasil = simpan_gambar_valid(
                ra, dest,
                meta={"title": title, "desc": tags, "cats": "", "date": date_str}
            )
            if hasil:
                return hasil
    except Exception:
        pass
    return None


def cari_gambar_web(kata, arti, dest):
    k = (kata or "").strip()
    kn = norm(k)
    override = JAPAN_OVERRIDE.get(k) or JAPAN_OVERRIDE.get(kn)

    arti_bersih = re.split(r"[,;/]", (arti or "").strip())[0].strip()
    en = translate_id_to_en(arti_bersih) if arti_bersih else ""

    # 1. Override (paling cepat, 1 query)
    if override:
        for fn in (cari_gambar_wikimedia, cari_gambar_openverse):
            res = fn(override, dest)
            if res:
                return res

    # 2. Query Jepang
    japan_queries = []
    if en:
        japan_queries.append(f"{en} Japan")
    if k and "～" not in k:
        japan_queries.append(f"{k} Japan")
    for q in japan_queries[:2]:  # batasi 2 query
        for fn in (cari_gambar_wikimedia, cari_gambar_openverse):
            res = fn(q, dest)
            if res:
                return res

    # 3. Fallback umum
    general = []
    if en:
        general.append(en)
    if arti_bersih:
        general.append(arti_bersih)
    for q in general[:2]:
        for fn in (cari_gambar_wikimedia, cari_gambar_openverse):
            res = fn(q, dest)
            if res:
                return res

    return None


# ---------- Kalimat fallback ----------
def cari_tatoeba(kata):
    try:
        q = urllib.parse.quote(kata)
        url = f"https://tatoeba.org/en/api_v0/search?from=jpn&to=ind&query={q}&orphans=no&unapproved=no&sort=relevance"
        r = http_get(url, timeout=HTTP_TIMEOUT_API)
        if r is None or r.status_code != 200:
            url = f"https://tatoeba.org/en/api_v0/search?from=jpn&query={q}&sort=relevance"
            r = http_get(url, timeout=HTTP_TIMEOUT_API)
        if r is None or r.status_code != 200:
            return None
        kandidat = []
        for res in r.json().get("results", []):
            text = (res.get("text") or "").strip()
            if not text or kata not in text or len(text) > 30:
                continue
            trans_ind = ""
            trans_eng = ""
            for tr in res.get("translations", []):
                lang = tr.get("lang")
                if lang == "ind" and not trans_ind:
                    for t in tr.get("text", []):
                        trans_ind = t
                elif lang == "eng" and not trans_eng:
                    for t in tr.get("text", []):
                        trans_eng = t
            arti = trans_ind or trans_eng
            if arti:
                kandidat.append((len(text), text, arti))
        if not kandidat:
            return None
        kandidat.sort(key=lambda x: x[0])
        _, text, arti = kandidat[0]
        return {
            "contoh_ruby": teks_ke_furi_ruby(text, kata),
            "arti_kalimat": arti,
        }
    except Exception:
        return None


def cari_wiktionary_contoh(kata):
    try:
        url = (
            "https://en.wiktionary.org/w/api.php"
            f"?action=parse&page={urllib.parse.quote(kata)}&prop=wikitext&format=json"
        )
        r = http_get(url, timeout=HTTP_TIMEOUT_API)
        if r is None or r.status_code != 200:
            return None
        wikitext = r.json().get("parse", {}).get("wikitext", {}).get("*", "")
        matches = re.findall(r"#[:*]?\s*(?:{{(?:ja-x|usex|ux)\|)([^|}]+)", wikitext)
        for m in matches:
            if len(m) <= 30 and re.search(r"[一-龯ぁ-んァ-ン]", m):
                return {
                    "contoh_ruby": teks_ke_furi_ruby(m, kata),
                    "arti_kalimat": ""
                }
    except Exception:
        pass
    return None


def generate_gemini(kata, yomi, arti):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{GEMINI_MODEL}:generateContent?key={api_key}"
        )
        prompt = (
            "Buat 1 kalimat bahasa Jepang pendek level JLPT N5/A2 yang wajib memakai kata target. "
            "Balas HANYA JSON valid tanpa markdown, format: "
            '{"kalimat":"kanji[furigana]...","arti":"terjemahan Indonesia singkat"}. '
            f"Kata target: {kata} (bacaan: {yomi}, arti: {arti}). "
            "Furigana ditulis dalam kurung siku setelah kanji, contoh: 食べ[た]べます."
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3}
        }
        r = http_post(url, timeout=25, json=payload, headers={"Content-Type": "application/json"})
        if r is None or r.status_code != 200:
            return None
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        text = text.strip().strip("```json").strip("```").strip()
        obj = json.loads(text)
        kal = obj.get("kalimat", "")
        arti_k = obj.get("arti", "")
        if kal:
            return {"contoh_ruby": furi_ke_ruby(kal), "arti_kalimat": arti_k}
    except Exception:
        return None
    return None


def cari_kalimat_lengkap(nomor, kata, yomi, arti, kaishi_data, cache):
    if kaishi_data and kaishi_data.get("contoh_ruby"):
        return kaishi_data["contoh_ruby"], kaishi_data.get("arti_kalimat", "")
    key = str(nomor)
    if key in cache and cache[key].get("contoh_ruby"):
        return cache[key]["contoh_ruby"], cache[key].get("arti_kalimat", "")

    for fn in (cari_tatoeba, cari_wiktionary_contoh):
        res = fn(kata)
        if res and res.get("contoh_ruby"):
            cache[key] = res
            return res["contoh_ruby"], res.get("arti_kalimat", "")

    res = generate_gemini(kata, yomi, arti)
    if res and res.get("contoh_ruby"):
        cache[key] = res
        return res["contoh_ruby"], res.get("arti_kalimat", "")
    return "", ""


# ---------- Proses 1 kata (dipanggil dari worker) ----------
def proses_kata(row, kaishi_index, kaishi_media_map, zf_kaishi, cache_kalimat):
    nomor = (row.get("番号") or "").strip()
    kanji_mentah = (row.get("漢字") or "").strip()
    yomi_mentah = (row.get("読み方") or "").strip()
    arti_mentah = (row.get("意味") or "").strip()

    stat = {
        "audio_kaishi": 0, "audio_web": 0, "audio_tts": 0,
        "gambar_web": 0, "gambar_cache_lokal": 0,
        "kalimat_cache": 0, "error": None,
    }

    result = {
        "nomor": nomor,
        "kanji_mentah": kanji_mentah,
        "yomi_mentah": yomi_mentah,
        "arti_mentah": arti_mentah,
        "gambar_field": "",
        "gambar_path": None,
        "audio_tag": "",
        "audio_path": None,
        "contoh": "",
        "arti_kal": "",
        "kelas_final": "",
        "stat": stat,
    }

    try:
        # GAMBAR
        gambar_dest = os.path.join(IMAGE_CACHE_DIR, f"kotoba_{nomor}.jpg")
        gambar_field = ""

        gambar_csv = (row.get("Gambar") or row.get("URL_Gambar") or "").strip()
        if gambar_csv.startswith(("http://", "https://")):
            r = http_get(gambar_csv, timeout=HTTP_TIMEOUT_IMG)
            if simpan_gambar_valid(r, gambar_dest):
                gambar_field = os.path.basename(gambar_dest)
                stat["gambar_cache_lokal"] = 1

        if not gambar_field:
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                p = os.path.join(MEDIA_DIR, f"{nomor}{ext}")
                if os.path.isfile(p):
                    if simpan_gambar_lokal(p, gambar_dest):
                        gambar_field = os.path.basename(gambar_dest)
                        stat["gambar_cache_lokal"] = 1
                    break

        if not gambar_field and os.path.isfile(gambar_dest):
            try:
                img_c = Image.open(gambar_dest)
                if gambar_valid_warna(img_c):
                    gambar_field = os.path.basename(gambar_dest)
                    stat["gambar_cache_lokal"] = 1
            except Exception:
                pass

        if not gambar_field:
            hasil = cari_gambar_web(kanji_mentah, arti_mentah, gambar_dest)
            if hasil:
                gambar_field = os.path.basename(hasil)
                stat["gambar_web"] = 1

        if gambar_field:
            result["gambar_field"] = gambar_field
            result["gambar_path"] = gambar_dest

        # DATA KAISHI
        kaishi_data = None
        for key in kandidat_kata(kanji_mentah, yomi_mentah):
            if key in kaishi_index:
                kaishi_data = kaishi_index[key]
                break

        # AUDIO
        audio_dest = os.path.join(AUDIO_CACHE_DIR, f"kotoba_{nomor}.mp3")
        audio_path = None
        is_verb = kanji_mentah.endswith("ます")

        if os.path.isfile(audio_dest):
            audio_path = audio_dest
        else:
            for ext in (".mp3", ".ogg", ".wav", ".m4a"):
                p_local = os.path.join(MEDIA_DIR, f"{nomor}{ext}")
                if os.path.isfile(p_local):
                    try:
                        with open(p_local, "rb") as rf, open(audio_dest, "wb") as wf:
                            wf.write(rf.read())
                        audio_path = audio_dest
                    except Exception:
                        pass
                    break

        if (not audio_path and not is_verb
                and kaishi_data and kaishi_data.get("audio", "").startswith("[sound:")):
            fname = kaishi_data["audio"][7:-1]
            audio_path = ekstrak_audio_kaishi(fname, kaishi_media_map, zf_kaishi, f"kotoba_{nomor}.mp3")
            if audio_path:
                stat["audio_kaishi"] = 1

        if not audio_path:
            kata_cari = kanji_mentah.replace("～", "")
            audio_path = cari_audio_manusia_web(kata_cari, audio_dest)
            if audio_path:
                stat["audio_web"] = 1

        if not audio_path:
            teks_tts = kanji_mentah if is_verb else (kanji_mentah or yomi_mentah)
            audio_path = buat_tts(teks_tts, audio_dest)
            if audio_path:
                stat["audio_tts"] = 1

        if audio_path and os.path.isfile(audio_path):
            result["audio_tag"] = f"[sound:{os.path.basename(audio_path)}]"
            result["audio_path"] = audio_path

        # KALIMAT
        sebelum = len(cache_kalimat)
        contoh, arti_kal = cari_kalimat_lengkap(
            nomor, kanji_mentah, yomi_mentah, arti_mentah, kaishi_data, cache_kalimat
        )
        if len(cache_kalimat) > sebelum:
            stat["kalimat_cache"] = 1
        result["contoh"] = contoh
        result["arti_kal"] = html.escape(arti_kal) if arti_kal else ""

        # KELAS KATA
        kelas_csv = (row.get("Kelas_Kata") or "").strip()
        result["kelas_final"] = kelas_csv if kelas_csv else deteksi_kelas_kata(kanji_mentah)

    except Exception as e:
        stat["error"] = f"{type(e).__name__}: {e}"

    return result


# ---------- Program utama ----------
def main():
    os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)
    os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)

    load_translate_cache()

    model = genanki.Model(
        MODEL_ID,
        "Kotoba JFT",
        fields=[
            {"name": "No"}, {"name": "Kanji"}, {"name": "Furigana"},
            {"name": "Arti"}, {"name": "Gambar"}, {"name": "Audio"},
            {"name": "Contoh_Kalimat"}, {"name": "Arti_Kalimat"},
            {"name": "Level"}, {"name": "Kelas_Kata"},
        ],
        templates=[{
            "name": "Kotoba",
            "qfmt": baca("front.html"),
            "afmt": baca("back.html"),
        }],
        css=baca("style.css"),
    )
    deck = genanki.Deck(DECK_ID, DECK_NAME)

    cache_kalimat = {}
    if os.path.isfile(CACHE_KALIMAT):
        try:
            with open(CACHE_KALIMAT, encoding="utf-8") as f:
                cache_kalimat = json.load(f)
        except Exception:
            cache_kalimat = {}

    kaishi_index, kaishi_media_map = baca_kaishi(KAISHI_APKG)
    zf_kaishi = zipfile.ZipFile(KAISHI_APKG, "r") if os.path.isfile(KAISHI_APKG) else None

    with open(CSV_FILE, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    if MAX_WORDS > 0:
        rows = rows[:MAX_WORDS]

    total = len(rows)
    print(f"[INFO] Memproses {total} kata dengan {MAX_WORKERS} worker.", flush=True)

    hasil_semua = []
    selesai = 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futures = {ex.submit(proses_kata, r, kaishi_index, kaishi_media_map, zf_kaishi, cache_kalimat): r
                   for r in rows}
        for fut in as_completed(futures):
            selesai += 1
            try:
                res = fut.result()
            except Exception as e:
                print(f"[ERROR] Worker gagal: {e}", flush=True)
                continue
            hasil_semua.append(res)
            s = res["stat"]
            status_img = "OK" if res["gambar_field"] else "-"
            status_aud = "OK" if res["audio_path"] else "-"
            err = f" ERR={s['error']}" if s["error"] else ""
            print(
                f"[{selesai}/{total}] {res['nomor']} {res['kanji_mentah']} | gambar={status_img} audio={status_aud}{err}",
                flush=True
            )

    # Tambahkan ke deck secara berurutan
    media_files = []
    media_seen = set()
    statistik = {
        "audio_kaishi": 0, "audio_web": 0, "audio_tts": 0,
        "gambar_web": 0, "gambar_cache_lokal": 0,
        "gambar_kosong": 0, "kalimat_cache": 0, "error_kata": 0,
    }
    tanpa_gambar = []

    for res in sorted(hasil_semua, key=lambda x: int(x["nomor"]) if x["nomor"].isdigit() else 0):
        s = res["stat"]
        for k in ("audio_kaishi", "audio_web", "audio_tts", "gambar_web", "gambar_cache_lokal", "kalimat_cache"):
            statistik[k] += s.get(k, 0)
        if s.get("error"):
            statistik["error_kata"] += 1

        if res["gambar_path"] and res["gambar_path"] not in media_seen:
            media_files.append(res["gambar_path"])
            media_seen.add(res["gambar_path"])
        if res["audio_path"] and res["audio_path"] not in media_seen:
            media_files.append(res["audio_path"])
            media_seen.add(res["audio_path"])

        if not res["gambar_field"]:
            statistik["gambar_kosong"] += 1
            tanpa_gambar.append({
                "no": res["nomor"],
                "kanji": res["kanji_mentah"],
                "furigana": res["yomi_mentah"],
                "arti": res["arti_mentah"],
                "kelas_kata": res["kelas_final"],
            })

        nomor = res["nomor"]
        kanji = html.escape(res["kanji_mentah"])
        yomi = html.escape(res["yomi_mentah"])
        arti = html.escape(res["arti_mentah"])
        kelas = html.escape(res["kelas_final"])
        level = "A2"

        deck.add_note(
            genanki.Note(
                model=model,
                fields=[
                    nomor, kanji, yomi, arti,
                    res["gambar_field"], res["audio_tag"],
                    res["contoh"], res["arti_kal"],
                    level, kelas,
                ],
                guid=genanki.guid_for("kanji-jft", nomor),
            )
        )

    if zf_kaishi:
        try:
            zf_kaishi.close()
        except Exception:
            pass

    # Simpan laporan & cache
    try:
        with open(CACHE_KALIMAT, "w", encoding="utf-8") as f:
            json.dump(cache_kalimat, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    save_translate_cache()

    try:
        with open(LAPORAN_JSON, "w", encoding="utf-8") as f:
            json.dump(tanpa_gambar, f, ensure_ascii=False, indent=2)
        with open(LAPORAN_TXT, "w", encoding="utf-8") as f:
            f.write(f"Total kartu tanpa gambar: {len(tanpa_gambar)}\n")
            f.write("=" * 45 + "\n")
            for item in tanpa_gambar:
                f.write(
                    f"[{item['no']}] {item['kanji']} ({item['furigana']}) - "
                    f"{item['arti']} | {item['kelas_kata']}\n"
                )
    except Exception:
        pass

    package = genanki.Package(deck)
    package.media_files = media_files
    package.write_to_file(OUTPUT)

    print(f"Selesai: {len(hasil_semua)} kartu, {len(media_files)} media -> {OUTPUT}", flush=True)
    print(f"Statistik: {statistik}", flush=True)
    print(f"Kartu tanpa gambar: {len(tanpa_gambar)} -> {LAPORAN_JSON} & {LAPORAN_TXT}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[FATAL] {type(e).__name__}: {e}", flush=True)
        raise