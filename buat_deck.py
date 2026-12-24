"""
Membuat deck Anki (.apkg) dari Kanji_JFT_613.csv.

Sumber data:
- Kanji, Furigana, Arti, No -> CSV
- Audio:
  * Kata kerja (～ます): hanya bentuk sopan (lokal -> OJAD/Wiktionary/Wikimedia -> edge-tts).
  * Non-kata kerja: Kaishi Word Audio -> manusia lain -> edge-tts.
- Contoh kalimat + furigana + arti kalimat:
  * Kaishi -> cache -> Tatoeba -> Wiktionary -> Gemini -> kosong.
- Gambar:
  * URL CSV -> file lokal -> cache -> Wikimedia/Openverse -> kosong.
  * Tidak memakai gambar AI, tidak mengambil dari Kaishi.
- Level: default A2
- Kelas_Kata: deteksi otomatis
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
import urllib.parse
import zipfile

import genanki
import requests
from PIL import Image
from pykakasi import kakasi

try:
    import edge_tts
except Exception:
    edge_tts = None

CSV_FILE = "Kanji_JFT_613.csv"
KAISHI_APKG = "source/kaishi.apkg"
TEMPLATE_DIR = "template"
MEDIA_DIR = "media"
EXTRACT_DIR = "extracted_media"
AUDIO_CACHE_DIR = "audio_cache"
IMAGE_CACHE_DIR = "image_cache"
CACHE_KALIMAT = "cache_kalimat.json"
OUTPUT = "Kanji_JFT_613.apkg"
DECK_NAME = "Kanji JFT 613"
TTS_VOICE = "ja-JP-NanamiNeural"
GEMINI_MODEL = "gemini-2.0-flash"

MAX_IMAGE_WIDTH = 600
IMAGE_QUALITY = 80

MODEL_ID = 1607392320
DECK_ID = 2059400110

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AnkiDeckBuilder/1.0; +https://github.com/user6119/Jepang)"
}

KAKASI = kakasi()


def baca(nama):
    with open(os.path.join(TEMPLATE_DIR, nama), encoding="utf-8") as f:
        return f.read()


# ---------- Normalisasi & pencocokan ----------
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
                godan_map = {
                    "い": "う", "き": "く", "ぎ": "ぐ", "し": "す",
                    "ち": "つ", "に": "ぬ", "び": "ぶ", "み": "む", "り": "る"
                }
                if last in godan_map:
                    hasil.add(stem[:-1] + godan_map[last])
                hasil.add(stem + "る")

    y = (yomi or "").strip()
    if y:
        for bagian in re.split(r"[、／/,\s]+", y):
            b = norm(bagian)
            if b:
                hasil.add(b)

    return {h for h in hasil if h}


# ---------- Furigana ----------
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


# ---------- Deteksi Kelas Kata ----------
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

    if os.path.isdir(EXTRACT_DIR):
        for f in os.listdir(EXTRACT_DIR):
            os.remove(os.path.join(EXTRACT_DIR, f))
    else:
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
        os.unlink(tmp.name)
        print(f"[INFO] Kaishi dimuat: {len(index)} kunci.")
        return index, media_map


def ekstrak_audio_kaishi(fname, media_map, zf, dest_name):
    if not fname or not media_map or not zf:
        return None
    entry = media_map.get(fname)
    if not entry or entry not in zf.namelist():
        return None
    os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)
    dest = os.path.join(AUDIO_CACHE_DIR, dest_name)
    if not os.path.isfile(dest):
        with open(dest, "wb") as f:
            f.write(zf.read(entry))
    return dest


# ---------- Audio web manusia ----------
def simpan_audio_valid(resp, dest):
    if resp.status_code != 200:
        return None
    ct = resp.headers.get("Content-Type", "")
    if "audio" not in ct and not resp.content[:4] in (b"OggS", b"ID3\x03", b"ID3\x04"):
        if len(resp.content) < 1000:
            return None
    os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)
    with open(dest, "wb") as f:
        f.write(resp.content)
    return dest


def cari_audio_wikimedia(kata, dest):
    try:
        q = urllib.parse.quote(f"filetype:audio {kata}")
        url = (
            "https://commons.wikimedia.org/w/api.php"
            f"?action=query&list=search&srsearch={q}&srnamespace=6&format=json&srlimit=5"
        )
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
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
            ri = requests.get(info_url, headers=HEADERS, timeout=15).json()
            for _, p in ri.get("query", {}).get("pages", {}).items():
                ii = p.get("imageinfo", [])
                if ii and ii[0].get("url"):
                    ra = requests.get(ii[0]["url"], headers=HEADERS, timeout=20)
                    hasil = simpan_audio_valid(ra, dest)
                    if hasil:
                        return hasil
    except Exception:
        pass
    return None


def cari_audio_wiktionary(kata, dest):
    try:
        url = f"https://ja.wiktionary.org/api/rest_v1/page/media-list/{urllib.parse.quote(kata)}"
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            url = f"https://en.wiktionary.org/api/rest_v1/page/media-list/{urllib.parse.quote(kata)}"
            r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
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
            ra = requests.get(src_url, headers=HEADERS, timeout=20)
            hasil = simpan_audio_valid(ra, dest)
            if hasil:
                return hasil
    except Exception:
        pass
    return None


def cari_audio_ojad(kata, dest):
    try:
        url = f"https://www.gavo.t.u-tokyo.ac.jp/ojad/search/index/word:{urllib.parse.quote(kata)}"
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            return None
        matches = re.findall(r'(/ojad/sound4/mp3/[^"\']+\.mp3)', r.text)
        for m in matches[:5]:
            audio_url = "https://www.gavo.t.u-tokyo.ac.jp" + m
            ra = requests.get(audio_url, headers={**HEADERS, "Referer": url}, timeout=20)
            hasil = simpan_audio_valid(ra, dest)
            if hasil:
                return hasil
    except Exception:
        pass
    return None


def cari_audio_manusia_web(kata, dest):
    for fn in (cari_audio_ojad, cari_audio_wiktionary, cari_audio_wikimedia):
        res = fn(kata, dest)
        if res:
            return res
    return None


# ---------- TTS ----------
def buat_tts(teks, dest):
    if not edge_tts or not teks:
        return None
    os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)

    async def _run():
        comm = edge_tts.Communicate(teks, TTS_VOICE)
        await comm.save(dest)

    try:
        asyncio.run(_run())
        if os.path.isfile(dest) and os.path.getsize(dest) > 500:
            return dest
    except Exception as e:
        print(f"[WARN] TTS gagal untuk {teks}: {e}")
    return None


# ---------- Gambar ----------
def translate_id_to_en(text):
    try:
        r = requests.get(
            "https://api.mymemory.translated.net/get",
            params={"q": text, "langpair": "id|en"},
            headers=HEADERS, timeout=15
        )
        if r.status_code == 200:
            data = r.json()
            hasil = data.get("responseData", {}).get("translatedText", "")
            if hasil and hasil.lower() != text.lower():
                return hasil
    except Exception:
        pass
    return text


def simpan_gambar_valid(resp, dest):
    if resp.status_code != 200:
        return None
    ct = resp.headers.get("Content-Type", "")
    if "image" not in ct:
        return None
    if len(resp.content) < 2000:
        return None
    try:
        img = Image.open(io.BytesIO(resp.content))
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
        img = Image.open(path).convert("RGB")
        if img.width > MAX_IMAGE_WIDTH:
            ratio = MAX_IMAGE_WIDTH / img.width
            img = img.resize((MAX_IMAGE_WIDTH, int(img.height * ratio)), Image.LANCZOS)
        os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
        img.save(dest, "JPEG", quality=IMAGE_QUALITY, optimize=True)
        return dest
    except Exception:
        return None


def cari_gambar_wikimedia(query, dest):
    try:
        q = urllib.parse.quote(f"filetype:bitmap {query}")
        url = (
            "https://commons.wikimedia.org/w/api.php"
            f"?action=query&list=search&srsearch={q}&srnamespace=6&format=json&srlimit=5"
        )
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            return None
        for item in r.json().get("query", {}).get("search", []):
            title = item.get("title", "")
            if not title.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                continue
            info_url = (
                "https://commons.wikimedia.org/w/api.php"
                f"?action=query&titles={urllib.parse.quote(title)}&prop=imageinfo"
                "&iiprop=url&iiurlwidth=600&format=json"
            )
            ri = requests.get(info_url, headers=HEADERS, timeout=15).json()
            for _, p in ri.get("query", {}).get("pages", {}).items():
                ii = p.get("imageinfo", [])
                if ii:
                    img_url = ii[0].get("thumburl") or ii[0].get("url")
                    if img_url:
                        ra = requests.get(img_url, headers=HEADERS, timeout=20)
                        hasil = simpan_gambar_valid(ra, dest)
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
        r = requests.get(url, params=params, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            return None
        for item in r.json().get("results", []):
            img_url = item.get("url") or item.get("thumbnail")
            if not img_url:
                continue
            ra = requests.get(img_url, headers=HEADERS, timeout=20)
            hasil = simpan_gambar_valid(ra, dest)
            if hasil:
                return hasil
    except Exception:
        pass
    return None


def cari_gambar_web(kata, arti, dest):
    queries = []
    if arti:
        en = translate_id_to_en(arti)
        if en and en != arti:
            queries.append(en)
        queries.append(arti)
    k = norm(kata)
    if k:
        queries.append(k)

    for q in queries:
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
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            url = f"https://tatoeba.org/en/api_v0/search?from=jpn&query={q}&sort=relevance"
            r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200:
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
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200:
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
        r = requests.post(url, headers={"Content-Type": "application/json"}, json=payload, timeout=30)
        if r.status_code != 200:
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

    res = cari_tatoeba(kata)
    if res and res.get("contoh_ruby"):
        cache[key] = res
        return res["contoh_ruby"], res.get("arti_kalimat", "")

    res = cari_wiktionary_contoh(kata)
    if res and res.get("contoh_ruby"):
        cache[key] = res
        return res["contoh_ruby"], res.get("arti_kalimat", "")

    res = generate_gemini(kata, yomi, arti)
    if res and res.get("contoh_ruby"):
        cache[key] = res
        return res["contoh_ruby"], res.get("arti_kalimat", "")

    return "", ""


# ---------- Bangun Deck ----------
model = genanki.Model(
    MODEL_ID,
    "Kotoba JFT",
    fields=[
        {"name": "No"},
        {"name": "Kanji"},
        {"name": "Furigana"},
        {"name": "Arti"},
        {"name": "Gambar"},
        {"name": "Audio"},
        {"name": "Contoh_Kalimat"},
        {"name": "Arti_Kalimat"},
        {"name": "Level"},
        {"name": "Kelas_Kata"},
    ],
    templates=[{
        "name": "Kotoba",
        "qfmt": baca("front.html"),
        "afmt": baca("back.html"),
    }],
    css=baca("style.css"),
)

deck = genanki.Deck(DECK_ID, DECK_NAME)
media_files = []
media_seen = set()

cache_kalimat = {}
if os.path.isfile(CACHE_KALIMAT):
    try:
        with open(CACHE_KALIMAT, encoding="utf-8") as f:
            cache_kalimat = json.load(f)
    except Exception:
        cache_kalimat = {}

kaishi_index, kaishi_media_map = baca_kaishi(KAISHI_APKG)
zf_kaishi = zipfile.ZipFile(KAISHI_APKG, "r") if os.path.isfile(KAISHI_APKG) else None

os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)
os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)

jumlah = 0
statistik = {"audio_kaishi": 0, "audio_web": 0, "audio_tts": 0, "gambar_web": 0, "kalimat_cache": 0}

with open(CSV_FILE, encoding="utf-8-sig", newline="") as f:
    for row in csv.DictReader(f):
        nomor = (row.get("番号") or "").strip()
        kanji_mentah = (row.get("漢字") or "").strip()
        yomi_mentah = (row.get("読み方") or "").strip()
        arti_mentah = (row.get("意味") or "").strip()
        arti = html.escape(arti_mentah)
        kanji = html.escape(kanji_mentah)
        yomi = html.escape(yomi_mentah)

        # ---------- GAMBAR ----------
        gambar_field = ""
        gambar_dest = os.path.join(IMAGE_CACHE_DIR, f"kotoba_{nomor}.jpg")

        # 1. URL dari CSV
        gambar_csv = (row.get("Gambar") or row.get("URL_Gambar") or "").strip()
        if gambar_csv.startswith(("http://", "https://")):
            try:
                r = requests.get(gambar_csv, headers=HEADERS, timeout=20)
                if simpan_gambar_valid(r, gambar_dest):
                    gambar_field = os.path.basename(gambar_dest)
            except Exception:
                pass

        # 2. File lokal di media/
        if not gambar_field:
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                p = os.path.join(MEDIA_DIR, f"{nomor}{ext}")
                if os.path.isfile(p):
                    if simpan_gambar_lokal(p, gambar_dest):
                        gambar_field = os.path.basename(gambar_dest)
                    break

        # 3. Cache sebelumnya
        if not gambar_field and os.path.isfile(gambar_dest):
            gambar_field = os.path.basename(gambar_dest)

        # 4. Cari di internet (Wikimedia/Openverse)
        if not gambar_field:
            hasil = cari_gambar_web(kanji_mentah, arti_mentah, gambar_dest)
            if hasil:
                gambar_field = os.path.basename(hasil)
                statistik["gambar_web"] += 1

        if gambar_field and gambar_dest not in media_seen:
            media_files.append(gambar_dest)
            media_seen.add(gambar_dest)

        # ---------- DATA KAISHI ----------
        kaishi_data = None
        for key in kandidat_kata(kanji_mentah, yomi_mentah):
            if key in kaishi_index:
                kaishi_data = kaishi_index[key]
                break

        # ---------- AUDIO ----------
        audio_dest = os.path.join(AUDIO_CACHE_DIR, f"kotoba_{nomor}.mp3")
        audio_path = None
        is_verb = kanji_mentah.endswith("ます")

        # 1. Cache/lokal
        if os.path.isfile(audio_dest):
            audio_path = audio_dest
        else:
            for ext in (".mp3", ".ogg", ".wav", ".m4a"):
                p_local = os.path.join(MEDIA_DIR, f"{nomor}{ext}")
                if os.path.isfile(p_local):
                    with open(p_local, "rb") as rf, open(audio_dest, "wb") as wf:
                        wf.write(rf.read())
                    audio_path = audio_dest
                    break

        # 2. Kaishi (hanya non-kata kerja)
        if not audio_path and not is_verb and kaishi_data and kaishi_data.get("audio", "").startswith("[sound:"):
            fname = kaishi_data["audio"][7:-1]
            audio_path = ekstrak_audio_kaishi(fname, kaishi_media_map, zf_kaishi, f"kotoba_{nomor}.mp3")
            if audio_path:
                statistik["audio_kaishi"] += 1

        # 3. Audio manusia web
        if not audio_path:
            kata_cari = kanji_mentah.replace("～", "")
            audio_path = cari_audio_manusia_web(kata_cari, audio_dest)
            if audio_path:
                statistik["audio_web"] += 1

        # 4. TTS fallback
        if not audio_path:
            teks_tts = kanji_mentah if is_verb else (kanji_mentah or yomi_mentah)
            audio_path = buat_tts(teks_tts, audio_dest)
            if audio_path:
                statistik["audio_tts"] += 1

        audio_tag = ""
        if audio_path and os.path.isfile(audio_path):
            if audio_path not in media_seen:
                media_files.append(audio_path)
                media_seen.add(audio_path)
            audio_tag = f"[sound:{os.path.basename(audio_path)}]"

        # ---------- CONTOH KALIMAT ----------
        sebelum = len(cache_kalimat)
        contoh, arti_kal = cari_kalimat_lengkap(
            nomor, kanji_mentah, yomi_mentah, arti_mentah, kaishi_data, cache_kalimat
        )
        if len(cache_kalimat) > sebelum:
            statistik["kalimat_cache"] += 1
        arti_kal_esc = html.escape(arti_kal) if arti_kal else ""

        # ---------- LEVEL & KELAS KATA ----------
        level = html.escape((row.get("Level") or "A2").strip())
        kelas_csv = (row.get("Kelas_Kata") or "").strip()
        kelas = html.escape(kelas_csv if kelas_csv else deteksi_kelas_kata(kanji_mentah))

        deck.add_note(
            genanki.Note(
                model=model,
                fields=[
                    nomor, kanji, yomi, arti,
                    gambar_field, audio_tag,
                    contoh, arti_kal_esc,
                    level, kelas,
                ],
                guid=genanki.guid_for("kanji-jft", nomor),
            )
        )
        jumlah += 1

if zf_kaishi:
    zf_kaishi.close()

with open(CACHE_KALIMAT, "w", encoding="utf-8") as f:
    json.dump(cache_kalimat, f, ensure_ascii=False, indent=2)

package = genanki.Package(deck)
package.media_files = media_files
package.write_to_file(OUTPUT)
print(f"Selesai: {jumlah} kartu, {len(media_files)} media -> {OUTPUT}")
print(f"Statistik: {statistik}")