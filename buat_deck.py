"""
Membuat deck Anki (.apkg) dari Kanji_JFT_613.csv memakai desain kartu sendiri.

Struktur repo:
    buat_deck.py
    Kanji_JFT_613.csv
    template/front.html   <- desain sisi depan
    template/back.html    <- desain sisi belakang
    template/style.css    <- CSS
    media/                <- opsional: 1.jpg, 1.mp3, dst. (nama = nomor kata)

Pemakaian:
    pip install genanki
    python buat_deck.py
"""
import csv
import html
import os

import genanki

CSV_FILE = "Kanji_JFT_613.csv"
TEMPLATE_DIR = "template"
MEDIA_DIR = "media"
OUTPUT = "Kanji_JFT_613.apkg"
DECK_NAME = "Kanji JFT 613"

# ID tetap supaya impor ulang memperbarui kartu, bukan menggandakan.
MODEL_ID = 1607392320
DECK_ID = 2059400110

# Tambahan CSS: sembunyikan kotak contoh kalimat bila kosong.
CSS_TAMBAHAN = "\n.example-box:has(.example-jp:empty) { display: none; }\n"


def baca(nama):
    with open(os.path.join(TEMPLATE_DIR, nama), encoding="utf-8") as f:
        return f.read()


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
    templates=[
        {
            "name": "Kotoba",
            "qfmt": baca("front.html"),
            "afmt": baca("back.html"),
        }
    ],
    css=baca("style.css") + CSS_TAMBAHAN,
)

deck = genanki.Deck(DECK_ID, DECK_NAME)
media_files = []


def cari_media(nomor, ekstensi):
    for ext in ekstensi:
        path = os.path.join(MEDIA_DIR, f"{nomor}{ext}")
        if os.path.isfile(path):
            return path
    return None


jumlah = 0
with open(CSV_FILE, encoding="utf-8-sig", newline="") as f:
    for row in csv.DictReader(f):
        nomor = row["番号"].strip()
        kanji = html.escape(row["漢字"].strip())
        yomi = html.escape(row["読み方"].strip())
        arti = html.escape(row["意味"].strip())

        # Template memakai <img src="{{Gambar}}">, jadi field hanya berisi nama file.
        gambar_nama = ""
        gambar = cari_media(nomor, (".jpg", ".jpeg", ".png", ".webp"))
        if gambar:
            media_files.append(gambar)
            gambar_nama = os.path.basename(gambar)

        audio_tag = ""
        audio = cari_media(nomor, (".mp3", ".ogg", ".wav"))
        if audio:
            media_files.append(audio)
            audio_tag = f"[sound:{os.path.basename(audio)}]"

        deck.add_note(
            genanki.Note(
                model=model,
                fields=[nomor, kanji, yomi, arti, gambar_nama, audio_tag, "", "", "", ""],
                guid=genanki.guid_for("kanji-jft", nomor),
            )
        )
        jumlah += 1

package = genanki.Package(deck)
package.media_files = media_files
package.write_to_file(OUTPUT)
print(f"Selesai: {jumlah} kartu, {len(media_files)} file media -> {OUTPUT}")
