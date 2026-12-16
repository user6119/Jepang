"""
Membuat deck Anki (.apkg) dari Kanji_JFT_613.csv

Pemakaian:
    pip install genanki
    python buat_deck.py

Opsional (nanti, kalau sudah punya):
    media/<nomor>.jpg  atau .png   -> gambar kartu nomor tsb
    media/<nomor>.mp3              -> audio kartu nomor tsb
Contoh: media/1.jpg dan media/1.mp3 untuk 魚.
"""
import csv
import html
import os

import genanki

CSV_FILE = "Kanji_JFT_613.csv"
MEDIA_DIR = "media"
OUTPUT = "Kanji_JFT_613.apkg"
DECK_NAME = "Kanji JFT 613"

# ID ini harus tetap supaya impor ulang memperbarui kartu, bukan menggandakan.
MODEL_ID = 1607392319
DECK_ID = 2059400110

CSS = """
.card { font-family: "Noto Sans JP", sans-serif; text-align: center;
        font-size: 22px; color: #222; background: #fff; }
.kanji { font-size: 64px; margin: 12px 0; }
.yomi { font-size: 30px; color: #2a6; }
.arti { font-size: 24px; margin-top: 8px; }
.gambar img { max-width: 90%; max-height: 240px; margin-top: 12px; }
.nightMode .card, .night_mode .card { background: #1e1e1e; color: #eee; }
"""

model = genanki.Model(
    MODEL_ID,
    "Kanji JFT",
    fields=[
        {"name": "No"},
        {"name": "Kanji"},
        {"name": "Yomi"},
        {"name": "Arti"},
        {"name": "Gambar"},
        {"name": "Audio"},
    ],
    templates=[
        {
            "name": "Kanji -> Bacaan & Arti",
            "qfmt": '<div class="kanji">{{Kanji}}</div>',
            "afmt": (
                '{{FrontSide}}<hr id="answer">'
                '<div class="yomi">{{Yomi}}</div>'
                '<div class="arti">{{Arti}}</div>'
                '<div class="gambar">{{Gambar}}</div>'
                "{{Audio}}"
            ),
        },
        {
            "name": "Arti -> Kanji",
            "qfmt": '<div class="arti">{{Arti}}</div><div class="gambar">{{Gambar}}</div>',
            "afmt": (
                '{{FrontSide}}<hr id="answer">'
                '<div class="kanji">{{Kanji}}</div>'
                '<div class="yomi">{{Yomi}}</div>'
                "{{Audio}}"
            ),
        },
    ],
    css=CSS,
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

        gambar_html = ""
        gambar = cari_media(nomor, (".jpg", ".jpeg", ".png", ".webp"))
        if gambar:
            media_files.append(gambar)
            gambar_html = f'<img src="{os.path.basename(gambar)}">'

        audio_tag = ""
        audio = cari_media(nomor, (".mp3", ".ogg", ".wav"))
        if audio:
            media_files.append(audio)
            audio_tag = f"[sound:{os.path.basename(audio)}]"

        deck.add_note(
            genanki.Note(
                model=model,
                fields=[nomor, kanji, yomi, arti, gambar_html, audio_tag],
                guid=genanki.guid_for("kanji-jft", nomor),
            )
        )
        jumlah += 1

package = genanki.Package(deck)
package.media_files = media_files
package.write_to_file(OUTPUT)
print(f"Selesai: {jumlah} kartu, {len(media_files)} file media -> {OUTPUT}")
