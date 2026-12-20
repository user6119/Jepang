"""
Membuat deck Anki (.apkg) dari Kanji_JFT_613.csv.

Sumber data:
- Kanji, Furigana, Arti, No -> Kanji_JFT_613.csv
- Audio, Contoh Kalimat + Furigana, Arti Kalimat -> source/kaishi.apkg
- Gambar -> URL di CSV (kolom Gambar/URL_Gambar) atau file lokal media/{nomor}.jpg
- Level -> default "A2" (atau dari CSV jika ada)
- Kelas_Kata -> dari CSV jika ada, atau dideteksi otomatis
"""
import csv
import html
import json
import os
import re
import sqlite3
import tempfile
import zipfile

import genanki

CSV_FILE = "Kanji_JFT_613.csv"
KAISHI_APKG = "source/kaishi.apkg"
TEMPLATE_DIR = "template"
MEDIA_DIR = "media"
EXTRACT_DIR = "extracted_media"
OUTPUT = "Kanji_JFT_613.apkg"
DECK_NAME = "Kanji JFT 613"

MODEL_ID = 1607392320
DECK_ID = 2059400110


def baca(nama):
    with open(os.path.join(TEMPLATE_DIR, nama), encoding="utf-8") as f:
        return f.read()


# ---------- Normalisasi & kandidat pencocokan ----------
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

        # Isi dalam kurung: ～式（成人式） -> 成人式, 式
        m = re.search(r"[（(]([^）)]+)[）)]", k)
        if m:
            isi = norm(m.group(1))
            luar = norm(re.sub(r"[（(][^）)]+[）)]", "", k))
            if isi:
                hasil.add(isi)
            if luar:
                hasil.add(luar)

        kn = norm(k)
        # Kata kerja ～します -> ～する
        if kn.endswith("します"):
            base = kn[:-3]
            hasil.add(base + "する")
            if base:
                hasil.add(base)
        # Kata kerja ～ます -> bentuk kamus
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


# ---------- Furigana Kaishi -> <ruby> ----------
def furi_ke_ruby(teks):
    if not teks:
        return ""
    teks = re.sub(r"\]\s+(?=[一-龯々])", "]", teks)
    teks = re.sub(r"([一-龯々]+)\[([^\]]+)\]", r"<ruby>\1<rt>\2</rt></ruby>", teks)
    return teks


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


# ---------- Baca Kaishi .apkg ----------
def baca_kaishi(path):
    if not os.path.isfile(path):
        print(f"[INFO] File {path} tidak ditemukan. Lewati pengambilan dari Kaishi.")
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
                except Exception as e:
                    print("[WARN] Gagal baca media JSON Kaishi:", e)
                    media_json = {}
            for entry_idx, fname in media_json.items():
                media_map[fname] = entry_idx

        db_entry = None
        for cand in ("collection.anki21b", "collection.anki21", "collection.anki2"):
            if cand in nama_entries:
                db_entry = cand
                break
        if not db_entry:
            print("[WARN] Database collection tidak ditemukan di .apkg Kaishi.")
            return {}, media_map

        raw = zf.read(db_entry)
        if db_entry == "collection.anki21b" or raw[:4] != b"SQLi":
            try:
                import zstandard as zstd
                raw = zstd.ZstdDecompressor().decompress(raw)
            except Exception as e:
                print("[WARN] Gagal dekompresi database Kaishi:", e)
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
        rows = cur.execute("SELECT flds FROM notes").fetchall()
        for (flds_raw,) in rows:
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
        print(f"[INFO] Kaishi dimuat: {len(index)} kunci pencarian.")
        return index, media_map


def ekstrak_audio(fname, media_map, zf):
    if not fname or not media_map:
        return None
    entry = media_map.get(fname)
    if not entry or entry not in zf.namelist():
        return None
    dest = os.path.join(EXTRACT_DIR, fname)
    if not os.path.isfile(dest):
        with open(dest, "wb") as f:
            f.write(zf.read(entry))
    return dest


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

kaishi_index, kaishi_media_map = baca_kaishi(KAISHI_APKG)
zf_kaishi = zipfile.ZipFile(KAISHI_APKG, "r") if os.path.isfile(KAISHI_APKG) else None

jumlah = 0
ketemu_kaishi = 0

with open(CSV_FILE, encoding="utf-8-sig", newline="") as f:
    for row in csv.DictReader(f):
        nomor = (row.get("番号") or "").strip()
        kanji_mentah = (row.get("漢字") or "").strip()
        yomi_mentah = (row.get("読み方") or "").strip()
        arti = html.escape((row.get("意味") or "").strip())

        kanji = html.escape(kanji_mentah)
        yomi = html.escape(yomi_mentah)

        # Gambar
        gambar_field = ""
        gambar_csv = (row.get("Gambar") or row.get("URL_Gambar") or "").strip()
        if gambar_csv.startswith(("http://", "https://")):
            gambar_field = gambar_csv
        else:
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                p = os.path.join(MEDIA_DIR, f"{nomor}{ext}")
                if os.path.isfile(p):
                    media_files.append(p)
                    gambar_field = os.path.basename(p)
                    break

        # Ambil dari Kaishi
        audio_tag = ""
        contoh = ""
        arti_kal = ""

        for key in kandidat_kata(kanji_mentah, yomi_mentah):
            if key in kaishi_index:
                d = kaishi_index[key]
                audio_tag = d["audio"]
                contoh = d["contoh_ruby"]
                arti_kal = html.escape(d["arti_kalimat"])
                ketemu_kaishi += 1
                break

        if audio_tag.startswith("[sound:") and zf_kaishi:
            fname = audio_tag[7:-1]
            path = ekstrak_audio(fname, kaishi_media_map, zf_kaishi)
            if path and path not in media_seen:
                media_files.append(path)
                media_seen.add(path)

        # Level & Kelas Kata
        level = html.escape((row.get("Level") or "A2").strip())
        kelas_csv = (row.get("Kelas_Kata") or "").strip()
        kelas = html.escape(kelas_csv if kelas_csv else deteksi_kelas_kata(kanji_mentah))

        deck.add_note(
            genanki.Note(
                model=model,
                fields=[
                    nomor,
                    kanji,
                    yomi,
                    arti,
                    gambar_field,
                    audio_tag,
                    contoh,
                    arti_kal,
                    level,
                    kelas,
                ],
                guid=genanki.guid_for("kanji-jft", nomor),
            )
        )
        jumlah += 1

if zf_kaishi:
    zf_kaishi.close()

package = genanki.Package(deck)
package.media_files = media_files
package.write_to_file(OUTPUT)
print(f"Selesai: {jumlah} kartu, {ketemu_kaishi} cocok dengan Kaishi, {len(media_files)} media -> {OUTPUT}")
