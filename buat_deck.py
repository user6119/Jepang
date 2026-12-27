"""
Membuat deck Anki (.apkg) dari Kanji_JFT_613.csv.

Fitur:
- Audio: kata kerja (～ます) hanya bentuk sopan; non-kata kerja pakai Kaishi.
  Urutan: cache/lokal -> Kaishi (non-verba) -> OJAD/Wiktionary/Wikimedia -> edge-tts.
- Contoh kalimat + furigana + arti kalimat:
  Kaishi -> cache -> Tatoeba -> Wiktionary -> Gemini -> kosong.
- Gambar:
  Prioritas nuansa Jepang (override + query Japan/Japanese + kategori Commons).
  Fallback gambar umum sesuai arti/kata.
  Menolak: tahun < 2000, hitam-putih/grayscale/sepia, vintage/jadul,
  ilustrasi/lukisan/sketsa/vektor/anime/manga/diagram/logo/stempel/poster.
  Tidak memakai gambar AI dan tidak mengambil dari field Picture Kaishi.
- Laporan otomatis kartu tanpa gambar:
  laporan_tanpa_gambar.json & laporan_tanpa_gambar.txt
- Level: default A2; Kelas_Kata: deteksi otomatis.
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
from PIL import Image, ImageStat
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

MODEL_ID = 1607392320
DECK_ID = 2059400110

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AnkiDeckBuilder/2.0; +https://github.com/user6119/Jepang)"
}

KAKASI = kakasi()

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

JAPAN_OVERRIDE = {
    "魚": "fish market Japan",
    "肉": "meat dish Japan",
    "卵": "eggs Japan",
    "水": "glass of water Japan",
    "食べます": "Japanese meal eating",
    "飲みます": "drinking tea Japan",
    "～時": "clock time Japan",
    "～分": "clock minute",
    "月曜日": "calendar Monday Japan",
    "火曜日": "calendar Tuesday Japan",
    "水曜日": "calendar Wednesday Japan",
    "木曜日": "calendar Thursday Japan",
    "金曜日": "calendar Friday Japan",
    "土曜日": "calendar Saturday Japan",
    "日曜日": "calendar Sunday Japan",
    "東": "east direction Japan",
    "西": "west direction Japan",
    "南": "south direction Japan",
    "北": "north direction Japan",
    "東口": "train station east exit Japan",
    "西口": "train station west exit Japan",
    "南口": "train station south exit Japan",
    "北口": "train station north exit Japan",
    "お金": "Japanese yen coins",
    "～円": "Japanese yen coin",
    "百円": "100 yen coin Japan",
    "千円": "1000 yen bill Japan",
    "一万円": "10000 yen bill Japan",
    "百": "Japanese yen coins",
    "千": "Japanese yen coins",
    "万": "Japanese yen bills",
    "日本": "Mount Fuji Japan",
    "東京": "Tokyo skyline Japan",
    "私": "Japanese woman portrait",
    "父": "Japanese father family",
    "母": "Japanese mother family",
    "子供": "Japanese children",
    "男": "Japanese man",
    "女": "Japanese woman",
    "人": "Japanese people street",
    "お父さん": "Japanese father",
    "お母さん": "Japanese mother",
    "国": "Japan country landscape",
    "外国": "foreign country travel",
    "～語": "language study",
    "日本語": "Japanese language books",
    "英語": "English language books",
    "中国語": "Chinese language books",
    "～人": "Japanese people",
    "日本人": "Japanese people",
    "本": "book Japan",
    "読書": "reading book Japan",
    "春": "cherry blossom Japan spring",
    "夏": "summer festival Japan",
    "秋": "autumn leaves Japan",
    "冬": "winter snow Japan",
    "花": "cherry blossom flower Japan",
    "海": "sea coast Japan",
    "山": "Mount Fuji Japan",
    "川": "river Japan",
    "今日": "calendar today Japan",
    "明日": "calendar tomorrow Japan",
    "昨日": "calendar yesterday Japan",
    "毎日": "calendar daily Japan",
    "天気": "weather forecast Japan",
    "晴れ": "sunny blue sky Japan",
    "雨": "rain Japan",
    "雪": "snow Japan",
    "雲": "clouds sky Japan",
    "風": "wind chime Japan",
    "空": "blue sky Japan",
    "町": "Japanese town street",
    "店": "Japanese shop store",
    "人気": "crowded street Japan",
    "多い": "crowded street Japan",
    "少ない": "quiet street Japan",
    "高い": "expensive price tag",
    "安い": "cheap sale price",
    "広い": "wide landscape Japan",
    "道": "Japanese street road",
    "通り": "Japanese street road",
    "右": "right turn sign Japan",
    "左": "left turn sign Japan",
    "赤い": "red color object",
    "青い": "blue color object",
    "黒い": "black color object",
    "白い": "white color object",
    "時間": "clock time",
    "場所": "location map pin",
    "駅": "train station Japan",
    "日": "sun sky",
    "出かけます": "leaving house Japan",
    "待ちます": "waiting at train station Japan",
    "止まります": "train at station Japan",
    "食事": "Japanese meal table",
    "仕事": "office worker Japan",
    "朝": "morning breakfast Japan",
    "昼": "lunch time Japan",
    "夜": "night city Japan",
    "乗ります": "boarding train Japan",
    "学校": "school building Japan",
    "小学校": "elementary school Japan",
    "中学校": "junior high school Japan",
    "高校": "high school Japan",
    "大学": "university campus Japan",
    "先生": "teacher classroom Japan",
    "学生": "students Japan",
    "勉強": "studying Japan",
    "文化": "Japanese culture",
    "音楽": "music instruments",
    "旅行": "travel Japan",
    "留学": "study abroad Japan",
    "友達": "friends Japan",
    "楽しい": "happy friends Japan",
    "週": "calendar week",
    "食べ物": "Japanese food",
    "飲物": "Japanese drinks",
    "お茶": "Japanese green tea",
    "お酒": "Japanese sake",
    "作ります": "cooking Japanese food",
    "持っていきます": "Japanese bento box",
    "お願いします": "bowing Japan",
    "料理": "Japanese cuisine",
    "味": "tasting food",
    "色": "color palette",
    "野菜": "vegetables market Japan",
    "中": "inside box",
    "入っています": "inside container",
    "会社": "Japanese office building",
    "本社": "company headquarters building",
    "支社": "branch office",
    "出張": "business trip Japan",
    "空港": "airport Japan",
    "出発": "departure board airport",
    "到着": "arrival airport Japan",
    "電話": "telephone Japan",
    "電気": "electricity light switch",
    "電車": "Japanese train",
    "車": "Japanese car",
    "体": "human body",
    "頭": "human head",
    "目": "human eye",
    "口": "human mouth",
    "耳": "human ear",
    "手": "human hand",
    "足": "human foot leg",
    "毎朝": "morning Japan",
    "週末": "weekend Japan",
    "元気": "energetic Japanese person",
    "外": "outside house",
    "起きます": "waking up morning",
    "歩きます": "walking Japan street",
    "走ります": "running Japan",
    "泳ぎます": "swimming Japan pool",
    "お祝い": "celebration Japan",
    "誕生日": "birthday cake Japan",
    "結婚": "Japanese wedding ceremony",
    "絵": "framed picture art museum",
    "写真": "camera photography Japan",
    "時計": "clock watch Japan",
    "着ます": "wearing kimono Japan",
    "先週": "calendar last week",
    "今月": "calendar this month",
    "来年": "calendar next year",
    "今年": "calendar this year",
    "去年": "calendar last year",
    "家": "Japanese house exterior",
    "自己紹介": "self introduction bowing Japan",
    "名前": "name card Japan",
    "本屋": "bookstore Japan",
    "近く": "Japanese neighborhood",
    "住みます": "Japanese apartment building",
    "働きます": "working office Japan",
    "兄": "older brother Japan",
    "兄いさん": "older brother Japan",
    "姉": "older sister Japan",
    "お姉さん": "older sister Japan",
    "弟": "younger brother Japan",
    "妹": "younger sister Japan",
    "家族": "Japanese family",
    "長い": "long road",
    "短い": "short pencil",
    "低い": "low table Japan",
    "上手": "playing guitar skilled",
    "歌": "singing Japan",
    "歌います": "singing karaoke Japan",
    "客": "customer restaurant Japan",
    "注文": "ordering food Japan",
    "洋食": "western food plate",
    "和食": "Japanese cuisine washoku",
    "牛肉": "beef meat",
    "地方": "Japanese countryside region",
    "有名": "famous landmark Japan",
    "生": "raw fish sashimi Japan",
    "冷たい": "cold water glass",
    "ご飯": "bowl of white rice Japan",
    "塩": "salt shaker",
    "食べ方": "how to eat Japanese",
    "熱い": "hot tea cup",
    "入れます": "pouring tea Japan",
    "木": "tree trunk",
    "森": "forest Japan",
    "島": "island Japan",
    "自然": "nature Japan landscape",
    "船": "ship boat Japan",
    "暑い": "hot summer sun Japan",
    "帰ります": "returning home Japan",
    "予約します": "reserving train ticket Japan",
    "運転します": "driving car Japan",
    "旅行中": "sightseeing Japan",
    "観光地": "tourist spot Japan",
    "女性": "Japanese woman",
    "男性": "Japanese man",
    "動物": "animal",
    "空気": "fresh air sky",
    "料金": "price ticket",
    "無料": "free sign",
    "明るい": "bright room sunlight",
    "便利": "convenient modern",
    "一年中": "four seasons Japan",
    "受付": "reception desk Japan",
    "広場": "public plaza Japan",
    "同じ": "same identical objects",
    "集まります": "people gathering Japan",
    "始まります": "event starting Japan",
    "終わります": "event ending Japan",
    "教えます": "teacher teaching class Japan",
    "祭り": "Japanese festival matsuri",
    "日本祭り": "Japanese festival matsuri",
    "会場": "event venue Japan",
    "入場料": "entrance ticket Japan",
    "参加者": "participants event Japan",
    "急ぎます": "hurrying train station Japan",
    "正月": "Japanese New Year decoration",
    "年末": "year end Japan",
    "年始": "New Year Japan",
    "親": "Japanese parents family",
    "忙しい": "busy office Japan",
    "特別": "special",
    "帰国": "returning Japan airport",
    "喜びます": "happy smiling people Japan",
    "幸せ": "happy family Japan",
    "成長": "growing plant",
    "長生き": "elderly Japanese person",
    "願い事": "wishing shrine Japan",
    "合格": "passing exam Japan",
    "試験": "exam classroom Japan",
    "大人": "Japanese adult",
    "～式（成人式）": "coming of age ceremony Japan",
    "～市（さいたま市）": "Saitama city Japan",
    "商品": "products shelf Japan",
    "電気製品": "electronics store Japan",
    "電子レンジ": "microwave oven",
    "～機（そうじ機）": "vacuum cleaner",
    "店員": "store clerk Japan",
    "調子": "condition",
    "悪い": "bad",
    "動きます": "moving machine",
    "考えます": "thinking person",
    "音": "sound speaker",
    "出ます": "exiting door",
    "機能": "machine function",
    "省エネ": "energy saving Japan",
    "日本製": "made in Japan label",
    "重い": "heavy box",
    "軽い": "light feather",
    "静か": "quiet library Japan",
    "早く": "fast running",
    "方（こっちの方）": "direction arrow",
    "洗います": "washing hands water",
    "満足します": "satisfied smiling person",
    "京都": "Kyoto temple Japan",
    "神社": "Shinto shrine Japan",
    "お寺": "Buddhist temple Japan",
    "仏教": "Buddhist temple Japan",
    "歴史": "history old castle Japan",
    "世界": "world globe",
    "中心": "center",
    "日本的": "traditional Japanese style",
    "歴史的": "historic Japanese building",
    "飲食": "eating drinking",
    "禁止": "prohibited sign",
    "説明": "explanation presentation",
    "道具": "Japanese tools",
    "博物館": "museum Japan",
    "必要": "necessary",
    "～階（２階）": "building floor",
    "油": "cooking oil",
    "紙": "paper sheets",
    "温度": "thermometer temperature",
    "活動": "activity",
    "会議室": "meeting room Japan",
    "寒い": "cold snow winter",
    "出します": "sending mail Japan",
    "服": "clothes Japan",
    "自転車": "bicycle Japan",
    "自動車": "car Japan",
    "売ります": "selling shop Japan",
    "貸します": "lending",
    "返します": "returning book",
    "変わります": "changing",
    "子供用": "children products",
    "人生": "life journey",
    "歌手": "singer stage",
    "選手": "athlete sports",
    "画家": "artist gallery",
    "作家": "writer books",
    "入学": "school entrance ceremony Japan",
    "卒業": "graduation ceremony Japan",
    "病気": "sick hospital",
    "若い": "young Japanese person",
    "生まれます": "baby born",
    "思い出": "memories photo album",
    "生活": "daily life Japan",
    "映画": "Japanese movie theater",
    "夫": "Japanese husband",
    "妻": "Japanese wife",
    "両親": "Japanese parents",
    "不便": "inconvenient",
    "選びます": "choosing",
    "寝ます": "sleeping bed",
    "サッカー場": "soccer stadium Japan",
    "試合": "sports match Japan",
    "強い": "strong",
    "弱い": "weak",
    "勝ちます": "winning sports",
    "負けます": "losing sports",
    "庭": "Japanese garden",
    "公園": "park Japan",
    "病院": "hospital building Japan",
    "交通": "traffic Japan",
    "通勤": "commuting train Japan",
    "安全": "safety",
    "危ない": "danger warning sign",
    "遠い": "far distance",
    "～以上": "more than",
    "～以下": "less than",
    "海外": "overseas travel",
    "食生活": "Japanese diet food",
    "健康": "healthy food Japan",
    "家庭料理": "Japanese home cooking",
    "材料": "cooking ingredients",
    "米": "Japanese rice bowl",
    "朝食": "Japanese breakfast",
    "昼食": "Japanese lunch",
    "夕食": "Japanese dinner",
    "外食": "eating out restaurant Japan",
    "定食": "teishoku Japanese set meal",
    "住所": "Japanese address house",
    "訪問": "visiting house",
    "経験": "experience",
    "親切": "kind Japanese person",
    "座ります": "sitting chair",
    "立ちます": "standing train Japan",
    "計画": "planning schedule",
    "自信": "confident",
    "方法": "method",
    "目的": "purpose",
    "難しい": "difficult study",
    "習います": "learning class Japan",
    "学びます": "studying Japan",
    "初級": "beginner Japanese class",
    "中級": "intermediate Japanese class",
    "上級": "advanced Japanese class",
    "相手": "partner conversation",
    "気持ち": "feelings heart",
    "恋人": "couple lovers Japan",
    "出会い": "meeting people",
    "最近": "recent",
    "最高": "best",
    "出席": "attendance class",
    "招待": "invitation card",
    "社会人": "working adult Japan",
    "職場": "workplace office Japan",
    "給料": "salary money",
    "人間関係": "friendship people",
    "親友": "best friends Japan",
    "恋愛": "romance couple",
    "相談": "consultation talking",
    "心": "heart",
    "心配": "worry",
    "不安": "anxiety",
    "お客様": "customer Japan",
    "手続き": "paperwork procedure",
    "飛行機": "airplane",
    "変更": "schedule change",
    "予定": "schedule planner",
    "利用": "using train Japan",
    "忘れ物": "lost item",
    "助けます": "helping people",
    "体力": "physical strength sports",
    "協力": "cooperation teamwork Japan",
    "担当": "staff in charge",
    "報告": "report meeting",
    "連絡": "contact phone",
    "募集": "recruiting sign",
    "輸出": "export shipping",
    "輸入": "import shipping",
    "会話": "Japanese conversation",
    "漢字": "kanji writing Japan",
    "質問": "question classroom",
    "読解": "reading comprehension Japan",
    "文型": "grammar pattern Japan",
    "文法": "Japanese grammar book",
    "練習": "practice classroom",
    "温泉": "onsen hot spring Japan",
    "犬": "dog Japan",
    "夕方": "evening sunset Japan",
    "季節": "four seasons Japan",
    "食堂": "Japanese cafeteria",
    "銀行": "bank Japan",
    "門": "gate Japan",
    "登ります": "climbing mountain Japan",
    "教科書": "textbook Japan",
    "教室": "classroom Japan",
    "参加します": "participating event",
    "用意します": "preparing",
    "豚肉": "pork meat",
    "皿": "plate dish Japan",
    "お湯": "hot water",
    "調理方法": "cooking method Japan",
    "甘い": "sweet cake",
    "辛い": "spicy food",
    "数字": "numbers",
    "机": "desk table",
    "都合": "schedule convenience",
    "用事": "errand",
    "氏名": "name form",
    "理由": "reason",
    "連絡先": "contact address",
    "吸います": "smoking",
    "取ります": "taking",
    "伝えます": "telling message",
    "熱": "fever thermometer",
    "薬": "medicine",
    "医者": "doctor Japan",
    "眠い": "sleepy",
    "記入します": "filling form Japan",
    "顔": "face",
    "泣きます": "crying",
    "会計": "cashier payment Japan",
    "電話番号": "phone number",
    "牛乳": "milk",
    "禁煙": "no smoking sign Japan",
    "自由": "freedom",
    "切ります": "cutting",
    "焼きます": "grilling food Japan",
    "旅館": "ryokan inn Japan",
    "遊びます": "playing park",
    "調べます": "checking",
    "事故": "car accident",
    "故障": "out of order sign",
    "指定席": "reserved seat train Japan",
    "光ります": "shining light",
    "お知らせ": "notice board Japan",
    "水道": "water tap",
    "工事": "construction Japan",
    "開きます": "opening door",
    "生産します": "factory production Japan",
    "体験": "hands-on experience Japan",
    "国際交流": "international exchange Japan",
    "申し込みます": "applying form",
    "昨年": "last year",
    "毎年": "every year",
    "袋": "plastic bag",
    "店長": "store manager Japan",
    "全員": "everyone",
    "習慣": "Japanese custom",
    "普通": "normal train Japan",
    "暗い": "dark night",
    "怒ります": "angry",
    "入院します": "hospital room",
    "退院します": "hospital discharge",
    "急に": "suddenly",
    "営業します": "store open sign Japan",
    "案内します": "guiding tour Japan",
    "値段": "price tag",
    "消費税": "tax receipt",
    "図書館": "library Japan",
    "閉まります": "closed sign",
    "利用します": "using",
    "窓口": "service window counter Japan",
    "郵便局": "post office Japan",
    "近所": "Japanese neighborhood",
    "自動": "automatic machine",
    "危険": "danger sign",
    "～種類": "types",
    "消します": "turning off light",
    "捨てます": "throwing trash",
    "分けます": "dividing",
    "燃えます": "burning fire",
    "設定します": "smartphone settings",
    "地震": "earthquake Japan",
    "台風": "typhoon Japan",
    "声": "voice",
    "大切な": "important",
    "進みます": "advancing",
    "授業": "class Japan",
    "大変な": "troubled",
    "困ります": "troubled",
    "違います": "different",
    "慣れます": "getting used to Japan",
    "増えます": "increasing",
    "笑います": "laughing",
    "希望": "wish hope",
    "特に": "especially",
    "建てます": "building house Japan",
    "続けます": "continuing",
    "役に立ちます": "useful",
}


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


def simpan_audio_valid(resp, dest):
    if resp.status_code != 200:
        return None
    ct = resp.headers.get("Content-Type", "")
    if "audio" not in ct and resp.content[:4] not in (b"OggS", b"ID3\x03", b"ID3\x04"):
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
    for kw in FORBIDDEN_KEYWORDS:
        if kw in low:
            return True
    return False


def _kategori_forbidden(cats):
    if not cats:
        return False
    low = str(cats).lower()
    for hint in FORBIDDEN_CATEGORY_HINTS:
        if hint in low:
            return True
    return False


def gambar_valid_warna(img):
    try:
        rgb = img.convert("RGB")
        hsv = rgb.convert("HSV")
        s_channel = hsv.getchannel("S")
        s_stat = ImageStat.Stat(s_channel)
        mean_sat = s_stat.mean[0] if s_stat.mean else 0
        if mean_sat < 28:
            return False

        rgb_stat = ImageStat.Stat(rgb)
        stds = rgb_stat.stddev
        if max(stds) < 25 or (sum(stds) / 3.0) < 15:
            return False

        small = rgb.resize((100, 100))
        pixels = list(small.getdata())
        total = len(pixels)
        if total == 0:
            return False
        colorful = 0
        sepia_like = 0
        for r, g, b in pixels:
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
    if resp.status_code != 200:
        return None
    ct = resp.headers.get("Content-Type", "")
    if "image" not in ct:
        return None
    if len(resp.content) < 3000:
        return None
    try:
        img = Image.open(io.BytesIO(resp.content))
        if min(img.width, img.height) < MIN_IMAGE_SIDE:
            return None

        meta = meta or {}
        if not _lolos_filter_metadata(
            meta.get("title", ""),
            meta.get("desc", ""),
            meta.get("cats", ""),
            meta.get("date", ""),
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


def translate_id_to_en(text):
    try:
        r = requests.get(
            "https://api.mymemory.translated.net/get",
            params={"q": text, "langpair": "id|en"},
            headers=HEADERS, timeout=15
        )
        if r.status_code == 200:
            hasil = r.json().get("responseData", {}).get("translatedText", "")
            if hasil and hasil.lower() != text.lower():
                return hasil
    except Exception:
        pass
    return text


def cari_gambar_wikimedia(query, dest):
    try:
        q = urllib.parse.quote(f"filetype:bitmap {query}")
        url = (
            "https://commons.wikimedia.org/w/api.php"
            f"?action=query&generator=search&gsrsearch={q}&gsrnamespace=6&gsrlimit=8"
            "&prop=imageinfo&iiprop=url|extmetadata|size&iiurlwidth=600&format=json"
        )
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return None
        pages = r.json().get("query", {}).get("pages", {})
        for _, p in pages.items():
            title = p.get("title", "")
            if not title.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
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

            ra = requests.get(img_url, headers=HEADERS, timeout=25)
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
            "page_size": 10,
            "license_type": "all-cc",
            "mature": "false",
        }
        r = requests.get(url, params=params, headers=HEADERS, timeout=20)
        if r.status_code != 200:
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
            ra = requests.get(img_url, headers=HEADERS, timeout=25)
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

    japan_queries = []
    if override:
        japan_queries.append(override)
    if en:
        japan_queries.append(f"{en} Japan")
        japan_queries.append(f"{en} Japanese")
    if k:
        japan_queries.append(f"{k} Japan")

    general_queries = []
    if en:
        general_queries.append(en)
    if arti_bersih:
        general_queries.append(arti_bersih)
    if k:
        general_queries.append(k)

    for q in japan_queries:
        for fn in (cari_gambar_wikimedia, cari_gambar_openverse):
            res = fn(q, dest)
            if res:
                return res

    for q in general_queries:
        for fn in (cari_gambar_wikimedia, cari_gambar_openverse):
            res = fn(q, dest)
            if res:
                return res

    return None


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
tanpa_gambar = []
statistik = {
    "audio_kaishi": 0,
    "audio_web": 0,
    "audio_tts": 0,
    "gambar_web": 0,
    "gambar_cache_lokal": 0,
    "gambar_kosong": 0,
    "kalimat_cache": 0,
}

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

        gambar_csv = (row.get("Gambar") or row.get("URL_Gambar") or "").strip()
        if gambar_csv.startswith(("http://", "https://")):
            try:
                r = requests.get(gambar_csv, headers=HEADERS, timeout=20)
                if simpan_gambar_valid(r, gambar_dest):
                    gambar_field = os.path.basename(gambar_dest)
                    statistik["gambar_cache_lokal"] += 1
            except Exception:
                pass

        if not gambar_field:
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                p = os.path.join(MEDIA_DIR, f"{nomor}{ext}")
                if os.path.isfile(p):
                    if simpan_gambar_lokal(p, gambar_dest):
                        gambar_field = os.path.basename(gambar_dest)
                        statistik["gambar_cache_lokal"] += 1
                    break

        if not gambar_field and os.path.isfile(gambar_dest):
            try:
                img_c = Image.open(gambar_dest)
                if gambar_valid_warna(img_c):
                    gambar_field = os.path.basename(gambar_dest)
                    statistik["gambar_cache_lokal"] += 1
            except Exception:
                pass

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

        if not audio_path and not is_verb and kaishi_data and kaishi_data.get("audio", "").startswith("[sound:"):
            fname = kaishi_data["audio"][7:-1]
            audio_path = ekstrak_audio_kaishi(fname, kaishi_media_map, zf_kaishi, f"kotoba_{nomor}.mp3")
            if audio_path:
                statistik["audio_kaishi"] += 1

        if not audio_path:
            kata_cari = kanji_mentah.replace("～", "")
            audio_path = cari_audio_manusia_web(kata_cari, audio_dest)
            if audio_path:
                statistik["audio_web"] += 1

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
        kelas_final = kelas_csv if kelas_csv else deteksi_kelas_kata(kanji_mentah)
        kelas = html.escape(kelas_final)

        # ---------- LAPORAN TANPA GAMBAR ----------
        if not gambar_field:
            statistik["gambar_kosong"] += 1
            tanpa_gambar.append({
                "no": nomor,
                "kanji": kanji_mentah,
                "furigana": yomi_mentah,
                "arti": arti_mentah,
                "kelas_kata": kelas_final,
            })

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

# ---------- SIMPAN CACHE & LAPORAN ----------
with open(CACHE_KALIMAT, "w", encoding="utf-8") as f:
    json.dump(cache_kalimat, f, ensure_ascii=False, indent=2)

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

package = genanki.Package(deck)
package.media_files = media_files
package.write_to_file(OUTPUT)

print(f"Selesai: {jumlah} kartu, {len(media_files)} media -> {OUTPUT}")
print(f"Statistik: {statistik}")
print(f"Kartu tanpa gambar: {len(tanpa_gambar)} -> {LAPORAN_JSON} & {LAPORAN_TXT}")