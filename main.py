#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto-kaisetsu-youtube: YouTube 解説動画の自動生成・投稿スクリプト (v3)

コンセプト: 「日常の謎を棒人間の4コマ寸劇 × A vs B徹底比較で解き明かす、
ミステリー雑学解説動画」

v3 の設計:
  1. 台本構成: 導入 (4コマ寸劇で疑問提示) → A vs B 徹底比較 →
     謎解きメカニズム図解 → 豆知識と結論。語り口は謎解き・探究風。
  2. ビジュアルは3パターン (comic_4koma / ab_comparison / mystery_reveal) を
     自動切替し、要素が1つずつ増える差分演出 (reveal) で動きを出す。
     1シーン 4〜6 秒、1動画 80〜120 シーン。
  3. 配色はオフホワイト〜クリーム背景に濃紺・ゴールド・レッド・ブルー。
     棒人間エンジン (表情・ポーズ10種＋小道具) を Pillow で描画。
  4. ズーム演出なし。安全余白 100px、実測ベースの自動改行＋自動縮小で
     はみ出し防止。フォントは M PLUS 1p の太字系を自動DL。
  5. 字幕は display_text から作る音声同期 SRT を FFmpeg で焼き付け。
     読み上げは誤読防止の tts_text を使用。TTS rate +13%。
  6. BGM はマイナー調アンビエントパッドを音量15%で合成。
     コマ進行・ポイント登場に効果音 (ピコン/ポン) を挿入。
  7. タイトルは分類タグなしの自然な日本語。サムネイルは棒人間＋
     極太文字の対比デザイン。

必要な環境変数:
  GEMINI_API_KEY / YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET /
  YOUTUBE_REFRESH_TOKEN / VIDEO_PRIVACY (任意) / TTS_VOICE (任意)
"""

import base64
import io
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
import wave
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------- 設定
WIDTH = 1920
HEIGHT = 1080
FPS = 30
MARGIN = 100  # 安全余白 (px)
SAFE_MARGIN = 80  # 全テキストが画面端から最低限離れる距離 (px)
# 字幕以外の画面文字のフォント下限 (px @1920x1080)。収まらない場合は
# 下限未満に縮めず、折り返し・短縮（…）・レイアウト拡張で対応する。
HEADING_MIN_SIZE = 64   # 見出し
POINT_MIN_SIZE = 48     # 要点・比較ポイント・吹き出し
LABEL_MIN_SIZE = 40     # ラベル・図解内文字

# 台本生成モデルは安い順（2026-12-12 ユーザー指示）。
# 費用内訳で台本生成（gemini-3.8-flash）が全体の約96%・1本約40円を
# 占めたため、出力トークンの大半を占めるセクション生成・日本語校正・
# 補足Q&A生成は lite 優先にする。構成・文字数・禁止事項はプロンプト
# 固定＋品質チェック再生成で担保する。上位モデルはフォールバックとして
# 後ろに残し、429/503即切替＋実行内スキップの仕組みは従来通り。
MODELS = ["gemini-3.5-flash-lite", "gemini-3.5-flash",
          "gemini-3-flash-preview", "gemini-3.8-flash", "gemini-4-hydrogen"]
# アウトライン（core_message・実験・NGデータ・解決策・タイトルを決める
# 1回だけ）は質に直結し、出力もセクション生成より小さいため上位モデル
# 優先を維持する。失敗時は安いモデルへ順にフォールバックする。
OUTLINE_MODELS = ["gemini-3.8-flash", "gemini-4-hydrogen",
                  "gemini-3.5-flash", "gemini-3.5-flash-lite",
                  "gemini-3-flash-preview"]
SCENE_MIN, SCENE_MAX = 75, 95  # 8ブロック構成・計約85シーン（2026-12-12 8分尺化）
# 動画尺の絶対条件: 8分15秒以上（495秒以上、上限なし。2026-12-12
# ユーザー指示で上限を撤廃）。8分未満は禁止。
VIDEO_MIN_SECONDS = 495.0
# 台本文字数（display_text合計、ブランド挿入前）の目安。ブランド約85字
# 込みで約3,150字以上となり、話速350〜360字/分で495秒以上になる想定。
# 長くなる分には問題ないため、文字数の上限ガードは置かない。
SCRIPT_CHAR_TARGET_MIN = 3050
SCRIPT_CHAR_MIN = 2950   # これ未満は拡充再生成、それでも不足なら length_ng
SECTION_CHAR_TARGETS = {0: 130, 1: 440, 2: 440, 3: 440,
                        4: 450, 5: 480, 6: 430, 7: 320}  # 合計3,130字

# 公開設定は public 固定（2026-12-11 ユーザー指示）。
# workflow 側の VIDEO_PRIVACY=private よりこちらを優先する。
VIDEO_PRIVACY = "public"
# 一回限りの予約投稿（2026-12-12 ユーザー指示）: publish_request.json が
# あり対象stock_idが一致する実行だけ private＋publishAt でアップロードし、
# 指定時刻に自動公開する。通常実行は public のまま。
UPLOAD_PRIVACY = VIDEO_PRIVACY
UPLOAD_PUBLISH_AT = None
PUBLISH_REQUEST_ID = None
# 音声は Gemini TTS 2話者の掛け合い（2026-12-11 ユーザー指示で全面刷新、
# 同日16:38訂正で 生徒（ダラけ君）=Puck、先生（ハック博士）=Algieba に確定）。
# ハック博士（先生・解説）= Algieba（落ち着いて優しく、約1.05倍ペース）、
# ダラけ君（生徒・ツッコミ）= Puck（明るく感情豊か、少し速め）。
# 1シーン=1セリフをまるごと1本合成し、字幕チャンクは文字数比で配分する。
# Gemini が全滅したシーンのみ VOICEVOX へ最終フォールバックする。
# TTSモデルは両モデル併用（2026-12-12 バッチ化に伴い復帰）。
# Tier 1 の上限は各モデル RPD 100回/日（RPM 10）で、1セリフ=
# 1リクエストだと1本約95回・1日2本で約190回となり上限に当たる
# （主候補110/100超過・liteも70/100を確認）。複数セリフを
# マルチスピーカーTTSで1リクエストにまとめるバッチ方式にし
# （下記 TTS_BATCH_SIZE）、429時は即次モデルへ切り替えて
# 合計200回/日の枠を使う。
GEMINI_TTS_MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]
# バッチTTS: 1リクエストにまとめるセリフ数と合計文字数の上限。
# 8セリフ×約35字=約280字（約50秒）で、95シーンでも約12回/本。
TTS_BATCH_SIZE = 8
TTS_BATCH_MAX_CHARS = 420
# バッチ合成の統計（ログ用）。リクエスト数は成功・失敗とも数える。
TTS_STATS = {"requests": 0, "batches": 0, "batch_fallbacks": 0,
             "single_requests": 0}
# 429（クォータ超過）・過負荷等で使えなくなったモデルは、その実行
# （プロセス）内では以降スキップする（2026-12-12 run #28 で主候補TTSが
# 毎シーン429→3回リトライ→予備成功を繰り返し1シーン約33秒かかった
# ため）。台本生成側（MODELS）とTTS側（GEMINI_TTS_MODELS）で別々に持つ。
_GEMINI_MODEL_SKIP = set()
_GEMINI_TTS_MODEL_SKIP = set()
VOICEVOX_URL = os.environ.get("VOICEVOX_URL", "http://127.0.0.1:50021")
VV_SPEED = 1.05          # VOICEVOXフォールバック時の speedScale
DIALOGUE_SPEAKERS = {
    # speakerキー -> 表示名 / Gemini voiceName / style / VOICEVOX話者名 / style ID
    "darake": {"label": "ダラけ君", "voice": "Puck",
               "style": ("明るく感情豊かな若い声で、少し速めで元気な口調。"
                         "驚きやツッコミは大げさなくらい感情を込めて、"
                         "はっきり聞き取りやすく"),
               # VOICEVOXフォールバックでもダラけ君（俺）に高い女性声を
               # 割り当てない（2026-12-12恒久対策）: 少年系の白上虎太郎。
               "vv_name": "白上虎太郎", "vv_id": 12},
    "hack": {"label": "ハック博士", "voice": "Algieba",
             "style": ("落ち着いた解説ナレーションで、はっきり聞き取りやすく、"
                       "標準より少しだけ速め（1.05倍程度）のペースで、"
                       "優しく分かりやすく"),
             "vv_name": "青山龍星", "vv_id": 13},
}
DIALOGUE_SPEAKER_IDS = {k: v["vv_id"] for k, v in DIALOGUE_SPEAKERS.items()}
SCENE_PAD = 0.4          # セリフ後の間（同話者継続時。0.35〜0.5秒）
SCENE_PAUSE_SAME = 0.4   # 同じ話者が続く場合の無音（秒）
SCENE_PAUSE_CHANGE = 0.6  # 話者が切り替わる場合の無音（秒）
SENTENCE_PAUSE = 0.15    # 文と文の間の無音（秒）
CHUNK_PAUSE = 0.0        # 1文途中のチャンク間に無音は入れない（字幕同期用）
CARD_SECONDS = 1.5
BGM_VOLUME = 0.13  # 2026-12-11改善: 声を邪魔しないよう0.27から約半分へ
# 独自ブランド要素（2026-12-11 ユーザー指示）
BRAND_INTRO_PHRASE = "さあ、あなたの脳のバグを仕組みで書き換えましょう。"
BRAND_ENDING_PHRASE = "気合や根性は不要。脳の仕組みを味方につけて勝ちましょう。"

# 構成ローテーション（動画ごとに必ず切り替える）
ANGLES = ["quiz_mystery", "what_if_sim", "myth_buster"]
# 構成ローテーションは維持。話者は構成によらず2人掛け合い固定。
ANIM_FPS = 24            # 24fps連続フレームアニメーション（連番描画→FFmpeg結合）
SUBTITLE_BASE_SIZE = 68  # 字幕の基準サイズ（現行SRT相当）。幅に合わせ自動縮小
SUBTITLE_MAX_W = WIDTH - 160
CUR_SPEAKER_ID = 13  # 互換用（通常は DIALOGUE_SPEAKER_IDS を使う）
CUR_SPEAKER_NAME = "Gemini TTS Algieba/Puck 掛け合い"
VOICEVOX_FALLBACK_USED = False  # VOICEVOXフォールバックを1シーンでも使ったらTrue
VOICEVOX_FALLBACK_SPEAKERS = []  # 実際に使ったVOICEVOXキャラ名（順序保持・重複なし）
# 台本レビュー待ち（draft）ストックの上限（2026-12-11 ユーザー指示で
# 3本→14本=7日分に引き上げ）。一括生成もこの上限を超えない。
DRAFT_STOCK_LIMIT = 14

HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "history.json")
TOPICS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "topics_queue.json")

# 統一アートディレクション（2026-12-12 ユーザー決定）:
# 背景オフホワイト #F8FAFC＋薄グレー方眼、パレット最大3色
# （ダークグレー #1E293B / ブルー #2563EB / コーラルレッド #EF4444）。
# 強調・シリアス場面のみダークネイビー #0F172A に反転する。
# テーマ多種化・章ごと切替はしない。GOLD は互換のためブルーを指す。
THEMES = {
    "unified": {
        "bg_top": (248, 250, 252), "bg_bottom": (248, 250, 252),
        "ink": (30, 41, 59), "subink": (100, 116, 139),
        "gold": (37, 99, 235), "red": (239, 68, 68), "blue": (37, 99, 235),
        "panel": (255, 255, 255), "soft": (241, 245, 249),
        "cream": (239, 246, 255), "head": (255, 255, 255),
    },
    "dark_navy": {  # 強調・シリアス場面のみの反転
        "bg_top": (15, 23, 42), "bg_bottom": (15, 23, 42),
        "ink": (248, 250, 252), "subink": (148, 163, 184),
        "gold": (96, 165, 250), "red": (248, 113, 113),
        "blue": (96, 165, 250),
        "panel": (30, 41, 59), "soft": (30, 41, 59),
        "cream": (30, 58, 95), "head": (15, 23, 42),
    },
}
DESIGN_ORDER = ["unified"]
VIDEO_START_THEME = "unified"
CUR_THEME = "unified"
# 動画ごとの視覚シード。制作開始時に履歴本数等から設定し、背景パターン・
# 色味・構図バリアントの開始位置を動画ごとにずらして同じ絵の繰り返しを防ぐ。
VIDEO_VISUAL_SEED = 0
BG_TOP = THEMES[CUR_THEME]["bg_top"]
BG_BOTTOM = THEMES[CUR_THEME]["bg_bottom"]
INK = THEMES[CUR_THEME]["ink"]
SUBINK = THEMES[CUR_THEME]["subink"]
GOLD = THEMES[CUR_THEME]["gold"]
RED = THEMES[CUR_THEME]["red"]
BLUE = THEMES[CUR_THEME]["blue"]
WHITE = THEMES[CUR_THEME]["panel"]
PANEL_BG = THEMES[CUR_THEME]["panel"]
SOFT = THEMES[CUR_THEME]["soft"]
CREAM = THEMES[CUR_THEME]["cream"]
HEAD = THEMES[CUR_THEME]["head"]

# キャラ色・役割の完全固定（2026-12-12 根本刷新）:
# ダラけ君=常にチャコールグレー #475569・電球なし・左 /
# ハック博士=常にディープネイビー #0F172A・電球＋眼鏡・右。
# ダーク反転時のみ視認性のため明度を上げた同系統色を使う
# （グレーのダラけ君 / 白に近いハック博士、の区別は維持）。
DARA_INK = (71, 85, 105)
HACK_INK = (15, 23, 42)
DARA_INK_DARK = (203, 213, 225)  # #CBD5E1 ダーク背景で沈まない明るさ
HACK_INK_DARK = (248, 250, 252)


def _char_ink(character):
    """キャラ固定色を返す（呼び出し側の ink 指定より優先）。"""
    dark = CUR_THEME == "dark_navy"
    if character == "dara":
        return DARA_INK_DARK if dark else DARA_INK
    if character == "hack":
        return HACK_INK_DARK if dark else HACK_INK
    return None


def apply_theme(name, quiet=False):
    """カラーテーマを切り替える（章ごとに呼ばれるため同名は無操作）。"""
    global CUR_THEME, BG_TOP, BG_BOTTOM, INK, SUBINK, GOLD, RED, BLUE
    global WHITE, PANEL_BG, SOFT, CREAM, HEAD
    if name not in THEMES:
        name = "unified"
    if name == CUR_THEME and globals().get("_BG_CACHE") is not None:
        return
    CUR_THEME = name
    t = THEMES[name]
    BG_TOP, BG_BOTTOM = t["bg_top"], t["bg_bottom"]
    INK, SUBINK = t["ink"], t["subink"]
    GOLD, RED, BLUE = t["gold"], t["red"], t["blue"]
    WHITE = PANEL_BG = t["panel"]
    SOFT, CREAM, HEAD = t["soft"], t["cream"], t["head"]
    globals()["_BG_CACHE"] = None
    if not quiet:
        log(f"カラーテーマ: {name}")


def theme_for_section(section):
    """章テーマは使わない（統一パレット優先）。常に unified。"""
    return "unified"


def hex_of(rgb):
    return "#%02x%02x%02x" % rgb

POSES = ["question", "surprise", "idea", "smug", "troubled",
         "point", "think", "happy", "explain", "shock",
         "peek", "headache", "shout", "sly"]
# 章カードで章番号順に回すポーズ（疑問→驚き→考察→ひらめき→指摘→喜び）。
# render_chapter_card / make_anim_chapter_segment が参照する。
# 全て POSES 内で、_POSE_TO_ACTION / _POSE_TO_FACE にも対応があるものだけを使う。
SECTION_POSES = ["question", "surprise", "think", "idea", "point", "happy"]
PROPS = ["none", "magnifier", "bulb", "question_mark", "exclamation", "sweat",
         "heart", "scale", "brain"]


def log(msg):
    now = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{now}] {msg}", flush=True)


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


def run_cmd(cmd, label="コマンド"):
    log(f"{label} を実行します")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        tail = (proc.stderr or "")[-3000:]
        fail(f"{label} が失敗しました (exit {proc.returncode}):\n{tail}")
    return proc


def with_retry(func, tries=3, delay=10, label="処理", fatal=None):
    last = None
    for i in range(tries):
        try:
            return func()
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            last = e
            log(f"{label} に失敗 ({i + 1}/{tries}): {e}")
            if fatal is not None and fatal(e):
                log(f"{label}: 回復見込みのないエラーのため即座に打ち切ります")
                break
            if i < tries - 1:
                time.sleep(delay * (i + 1))
    raise last


def _with_timeout(func, timeout_s, label):
    """func をデーモンスレッドで実行し、timeout_s 秒で打ち切る。

    2026-12-10 の実行 #17 では Gemini の呼び出しが応答を返さないまま
    24 分間ログが止まったため、1 回の呼び出しに上限を設ける。
    タイムアウト時はスレッド側が残ってもプロセス終了は妨げない。
    """
    import queue
    import threading

    q = queue.Queue()

    def _run():
        try:
            q.put(("ok", func()))
        except BaseException as e:  # noqa: BLE001
            q.put(("err", e))

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    try:
        kind, val = q.get(timeout=timeout_s)
    except queue.Empty:
        raise TimeoutError(f"{label} が {timeout_s} 秒以内に応答しませんでした")
    if kind == "err":
        raise val
    return val


# ---------------------------------------------------------------- フォント
_FONT_URLS = {
    "black": "https://raw.githubusercontent.com/google/fonts/main/ofl/mplus1p/MPLUS1p-Black.ttf",
    "xbold": "https://raw.githubusercontent.com/google/fonts/main/ofl/mplus1p/MPLUS1p-ExtraBold.ttf",
    "bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/mplus1p/MPLUS1p-Bold.ttf",
    "regular": "https://raw.githubusercontent.com/google/fonts/main/ofl/mplus1p/MPLUS1p-Regular.ttf",
    # 数値用極太欧文 Montserrat ExtraBold（可変フォントを800で固定）。
    # 既存フォントと同じく実行時ダウンロードなのでActionsでも使える。
    "num": "https://raw.githubusercontent.com/google/fonts/main/ofl/montserrat/Montserrat%5Bwght%5D.ttf",
    # 大見出し・結論強調用 Zen Kaku Gothic New Black（OFL）。
    # リポジトリ同梱は日本語フォントが数MB級でコネクタのアップロード
    # 制約に当たるため、既存方式と同じ実行時取得にする（Actionsでも取得可）。
    "heading": "https://raw.githubusercontent.com/google/fonts/main/ofl/zenkakugothicnew/ZenKakuGothicNew-Black.ttf",
    # 吹き出し・字幕用 Zen Maru Gothic Bold（OFL、丸みで親しみやすく）。
    "round": "https://raw.githubusercontent.com/google/fonts/main/ofl/zenmarugothic/ZenMaruGothic-Bold.ttf",
    # サムネ専用（いずれも OFL、商用利用可。日本語フォントは数MB級で
    # リポジトリ同梱が重いため既存方式と同じ実行時取得にする）:
    # 極太インパクト見出し Dela Gothic One /
    # 心理・警告ワード用極太明朝 Noto Serif JP（可変を900で固定）/
    # 巨大数字用 Anton。
    "dela": "https://raw.githubusercontent.com/google/fonts/main/ofl/delagothicone/DelaGothicOne-Regular.ttf",
    "serifblack": "https://raw.githubusercontent.com/google/fonts/main/ofl/notoserifjp/NotoSerifJP%5Bwght%5D.ttf",
    "anton": "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf",
    # 洗練・引き算サムネ用 Noto Sans JP（可変を900で固定、OFL）
    "sansblack": "https://raw.githubusercontent.com/google/fonts/main/ofl/notosansjp/NotoSansJP%5Bwght%5D.ttf",
}
# フォント取得失敗時の代替順（本番で崩れないためのフォールバック）
_FONT_FALLBACKS = {
    "heading": ("heading", "black", "xbold", "bold"),
    "round": ("round", "xbold", "bold"),
    "num": ("num", "black", "xbold", "bold"),
    "numblack": ("num", "black", "xbold", "bold"),
    "dela": ("dela", "heading", "black", "xbold", "bold"),
    "serifblack": ("serifblack", "heading", "black", "xbold", "bold"),
    "anton": ("anton", "num", "black", "xbold", "bold"),
    "sansblack": ("sansblack", "heading", "black", "xbold", "bold"),
}
_FONT_FILES = {}
_FALLBACK_FONT = None


def _find_system_japanese_font():
    roots = ["/usr/share/fonts", "/usr/local/share/fonts",
             os.path.expanduser("~/.local/share/fonts"),
             os.path.expanduser("~/.fonts")]
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                low = name.lower()
                if "notosanscjk" in low and low.endswith((".ttc", ".otf", ".ttf")):
                    return os.path.join(dirpath, name)
    return None


def setup_fonts(workdir):
    """太字フォントをダウンロードし、libass からも見える場所へ配置する。"""
    global _FALLBACK_FONT
    font_dir = os.path.join(workdir, "fonts")
    os.makedirs(font_dir, exist_ok=True)
    for weight, url in _FONT_URLS.items():
        dest = os.path.join(font_dir, os.path.basename(url))
        try:
            if not os.path.exists(dest):
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = r.read()
                with open(dest, "wb") as f:
                    f.write(data)
            _FONT_FILES[weight] = dest
            log(f"フォント取得: {weight}")
        except Exception as e:  # noqa: BLE001
            log(f"警告: フォント {weight} の取得に失敗: {e}")
    if _FONT_FILES:
        try:
            libass_dir = os.path.expanduser("~/.local/share/fonts")
            os.makedirs(libass_dir, exist_ok=True)
            for path in _FONT_FILES.values():
                target = os.path.join(libass_dir, os.path.basename(path))
                if not os.path.exists(target):
                    with open(path, "rb") as src, open(target, "wb") as dst:
                        dst.write(src.read())
            subprocess.run(["fc-cache", "-f"], capture_output=True, timeout=60)
        except Exception as e:  # noqa: BLE001
            log(f"警告: libass用フォント配置に失敗: {e}")
    _FALLBACK_FONT = _find_system_japanese_font()
    if not _FONT_FILES and not _FALLBACK_FONT:
        log("警告: 日本語フォントが見つかりません")


def get_font(size, weight="bold"):
    from PIL import ImageFont
    path = None
    for cand in _FONT_FALLBACKS.get(weight, (weight, "bold")):
        path = _FONT_FILES.get(cand)
        if path:
            break
    path = path or _FALLBACK_FONT
    if path is None:
        return ImageFont.load_default()
    font = ImageFont.truetype(path, size)
    if weight in ("num", "numblack"):
        try:
            # Montserrat可変フォント: num=ExtraBold(800) / numblack=Black(900)
            font.set_variation_by_axes([900 if weight == "numblack" else 800])
        except Exception:
            pass
    elif weight in ("serifblack", "sansblack"):
        try:
            # Noto Serif/Sans JP可変フォントをBlack(900)で固定
            font.set_variation_by_axes([900])
        except Exception:
            pass
    return font


# ---------------------------------------------------------------- テキスト計測
def text_w(draw, text, font):
    return draw.textlength(text, font=font)


# 大見出しは字間をわずかに詰めて力強く組む（トラッキング -4%）
_HEADING_TRACKING = -0.04


def tracked_text_w(draw, text, font, size):
    if len(text) <= 1:
        return text_w(draw, text, font)
    return text_w(draw, text, font) + _HEADING_TRACKING * size * (len(text) - 1)


def draw_tracked_text(draw, xy, text, font, size, fill, stroke=0,
                      stroke_fill=None):
    """字間を詰めて1文字ずつ描く（見出し用）。描画幅を返す。"""
    x, y = xy
    adv_total = 0.0
    for ch in text:
        draw.text((x + adv_total, y), ch, font=font, fill=fill,
                  stroke_width=stroke, stroke_fill=stroke_fill)
        adv_total += draw.textlength(ch, font=font) + _HEADING_TRACKING * size
    return adv_total - _HEADING_TRACKING * size if text else 0.0


def marker_color(kind="blue", alpha=1.0):
    """蛍光マーカー色。白背景はパステル、ダーク背景は濃色半透明。"""
    dark = CUR_THEME == "dark_navy"
    if dark:
        base = {"blue": (37, 99, 235), "coral": (239, 68, 68),
                "yellow": (250, 204, 21)}[kind]
        return base + (int(150 * alpha),)
    base = {"blue": (147, 197, 253), "coral": (252, 165, 165),
            "yellow": (254, 240, 138)}[kind]  # #93C5FD / #FCA5A5 / #FEF08A
    return base + (int(255 * alpha),)


def draw_marker(draw, x, y_top, w, size, kind="blue", alpha=1.0):
    """文字の下端35%・背後に敷く蛍光マーカー線（文字より先に描く）。

    y_top は PIL の描画 y（アセンダー上端）。実インクは概ね
    y_top+0.25size〜y_top+1.20size に出るため、マーカー帯は
    その下端35%（y_top+0.87size〜y_top+1.20size）に固定する。
    インク上端を基準に持つ呼び出し側は y_top-0.25size を渡すこと
    （2026-12-12: 文字中央を横切るバグの根絶）。
    """
    my = y_top + size * 1.08
    draw.line([x - size * 0.12, my, x + w + size * 0.12, my],
              fill=marker_color(kind, alpha), width=max(6, int(size * 0.30)))


# 文節改行: 単語の途中で切らない（例:「マイク/ロ」禁止）。
# 助詞・句読点の直後、カタカナ語・英数字の境界を改行候補にする。
_NO_LINE_START = "、。！？）」』】・ー〜っゃゅょぁぃぅぇぉゎ々"
_PARTICLES = "はがをにへとでもやのて"
# 数字＋単位は絶対に分離しない（「100 / 回」「300 / 日」改行バグ防止）
_NUMBER_UNITS = "回日時分秒週間ヶ月年個本 人円倍歳行組％%g種つ"
_DIGITS = "0123456789０１２３４５６７８９"


def _bunsetsu_segments(text):
    """改行してよい境界でテキストを文節単位に分割する。"""
    segs, cur = [], ""
    n = len(text)
    for i, ch in enumerate(text):
        cur += ch
        nxt = text[i + 1] if i + 1 < n else ""
        if not nxt:
            break
        boundary = False
        if ch in _DIGITS and nxt in _NUMBER_UNITS.replace(" ", ""):
            boundary = False  # 数字と単位の間では絶対に切らない
        elif ch in "、。！？":
            boundary = True
        elif cur.endswith(("から", "まで", "より", "ほど", "だけ",
                           "くらい", "ぐらい", "ながら")) and \
                nxt not in _NO_LINE_START:
            boundary = True  # 複合助詞の直後（「人ほど/開始」のような切れ方）
        elif ("\u3041" <= ch <= "\u3096") and ("\u4e00" <= nxt <= "\u9fff") \
                and len(cur) >= 2 and ("\u3041" <= cur[-2] <= "\u3096") \
                and ch not in _PARTICLES:
            boundary = True  # ひらがな語の直後（「あるある/脱出劇」）
        elif ch in _PARTICLES and nxt not in _NO_LINE_START \
                and not ("\u30a1" <= ch <= "\u30f6"):
            # 助詞の直後。ただし動詞の送り仮名（下がる・減ってしまう等）
            # の途中では切らない
            if ch == "で" and nxt == "も":
                boundary = False  # 「何度でも」を切らない
            elif ch == "が" and nxt in "るういくすつぬぶむ":
                boundary = False
            elif ch in "はにへ" and nxt in "るう":
                boundary = False
            else:
                boundary = True
        elif ("\u30a1" <= ch <= "\u30f6") != ("\u30a1" <= nxt <= "\u30f6") \
                and nxt not in _NO_LINE_START:
            boundary = True  # カタカナ語の前後で切る（語中では切らない）
        elif ch.isascii() and ch.isalnum() and not (nxt.isascii()
                                                    and nxt.isalnum()) \
                and nxt not in _NUMBER_UNITS.replace(" ", ""):
            boundary = True
        if boundary and len(cur) >= 2:
            segs.append(cur)
            cur = ""
    if cur:
        segs.append(cur)
    return segs or [text]


def wrap_text(draw, text, font, max_width):
    """文節単位で折り返す。文節自体が枠より長い場合のみ文字単位で切るが、
    カタカナ語・英数字の途中と行頭禁則文字の前では切らない。"""
    text = str(text or "")
    if not text:
        return []
    lines, cur = [], ""
    for seg in _bunsetsu_segments(text):
        if cur and text_w(draw, cur + seg, font) > max_width:
            lines.append(cur)
            cur = ""
        while text_w(draw, seg, font) > max_width and len(seg) > 1:
            # 長い文節は収まる最大位置まで入れる（禁則位置は避ける）
            cut = 1
            for k in range(1, len(seg) + 1):
                if text_w(draw, cur + seg[:k], font) <= max_width:
                    cut = k
                else:
                    break
            while cut > 1 and seg[cut] in _NO_LINE_START:
                cut -= 1
            # 数字＋単位・数字列の途中では切らない（語頭側へ戻す）
            while cut > 1 and cut < len(seg) and (
                    (seg[cut - 1] in _DIGITS and seg[cut] in _DIGITS)
                    or (seg[cut - 1] in _DIGITS
                        and seg[cut] in _NUMBER_UNITS.replace(" ", ""))):
                cut -= 1
            # カタカナ語の途中では切らない（語頭まで戻す）
            if cut < len(seg) and "\u30a1" <= seg[cut - 1] <= "\u30f6" \
                    and "\u30a1" <= seg[cut] <= "\u30f6":
                k = cut
                while k > 1 and "\u30a1" <= seg[k - 1] <= "\u30f6":
                    k -= 1
                if k > 1 or cur:
                    cut = max(k, 1) if not cur else k
                    if cut == 0:
                        lines.append(cur)
                        cur = ""
                        continue
            # 文字単位で切る場合も、直近の語境界（助詞直後・文字種の
            # 変わり目）まで戻して単語の途中切れを避ける
            if cut < len(seg):
                def _kind(c):
                    if "\u30a1" <= c <= "\u30f6":
                        return "k"
                    if "\u3041" <= c <= "\u3096":
                        return "h"
                    if "\u4e00" <= c <= "\u9fff":
                        return "j"
                    return "o"
                for k in range(cut, max(1, cut // 2), -1):
                    if k < len(seg) and seg[k] not in _NO_LINE_START and not (
                            seg[k - 1] == "で" and seg[k] == "も") and (
                            seg[k - 1] in _PARTICLES
                            or _kind(seg[k - 1]) != _kind(seg[k])):
                        cut = k
                        break
            lines.append(cur + seg[:cut])
            cur, seg = "", seg[cut:]
        cur += seg
    if cur:
        lines.append(cur)
    return lines


def fit_text(draw, text, max_width, max_lines, start_size,
             min_size=LABEL_MIN_SIZE, weight="bold", line_ratio=1.25):
    """枠内に収まるフォントサイズと折り返し行を返す。

    min_size 未満には縮めない。下限でも収まらない場合は文字を短縮し、
    末尾に「…」を付けて max_lines 以内に収める（意味の核を残すため
    先頭側を優先して残す）。
    """
    text = str(text or "")
    min_size = max(1, int(min_size))
    size = max(int(start_size), min_size)
    while size > min_size:
        font = get_font(size, weight)
        lines = wrap_text(draw, text, font, max_width)
        if len(lines) <= max_lines:
            return font, lines, size
        size = max(min_size, size - 4)
    font = get_font(min_size, weight)
    lines = wrap_text(draw, text, font, max_width)
    if len(lines) <= max_lines:
        return font, lines, min_size
    if max_lines == 1:
        # 1行指定（見出し等）は「…」で切るより、1行に収まるまで
        # 自動縮小する（フォント下限の例外。絶対下限32pxで止める）
        size = min_size
        while size > 32:
            size = max(32, size - 4)
            font = get_font(size, weight)
            lines = wrap_text(draw, text, font, max_width)
            if len(lines) <= 1:
                return font, lines, size
    # 下限サイズのまま短縮して収める
    lo, hi = 1, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(wrap_text(draw, text[:mid] + "…", font, max_width)) <= max_lines:
            lo = mid
        else:
            hi = mid - 1
    return font, wrap_text(draw, text[:lo] + "…", font, max_width), min_size


# ---------------------------------------------------------------- 背景
_BG_CACHE = None


def bg_image():
    """オフホワイト〜クリームの縦グラデーション背景。"""
    global _BG_CACHE
    if _BG_CACHE is not None:
        return _BG_CACHE.copy()
    from PIL import Image
    img = Image.new("RGB", (WIDTH, HEIGHT))
    px = img.load()
    for y in range(HEIGHT):
        t = y / max(HEIGHT - 1, 1)
        color = tuple(int(BG_TOP[i] + (BG_BOTTOM[i] - BG_TOP[i]) * t)
                      for i in range(3))
        for x in range(WIDTH):
            px[x, y] = color
    _BG_CACHE = img
    return img.copy()


# ---------------------------------------------------------------- 履歴
def load_history():
    if not os.path.exists(HISTORY_PATH):
        return {"videos": []}
    with open(HISTORY_PATH, encoding="utf-8") as f:
        return json.load(f)


def save_history(history):
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 一回限りスキップ
# ユーザー指示（2026-12-11 18:29 JST）: 「明日の朝だけ自動投稿なしにして」
# 2026-12-12（土）朝の定期実行（06:15 JST開始）だけ動画制作・投稿を
# スキップし、同日夜（18:15 JST開始）からは通常通り再開する。
# 日時ウィンドウ方式なので、過ぎれば自動で無効になる一回限りの判定。
# 台本生成専用モード（未処理 stock_request あり）は投稿ではないため
# スキップ対象外（呼び出し側で判定する）。
JST = timezone(timedelta(hours=9))
ONE_OFF_SKIP_START = datetime(2026, 12, 12, 4, 0, tzinfo=JST)
ONE_OFF_SKIP_END = datetime(2026, 12, 12, 12, 0, tzinfo=JST)
# ユーザー指示（2026-12-12 17:41 JST）: 「今夜のやつ開始８時にして」
# 今夜18:15 JST開始の定期実行だけスキップし、20:00開始の手動実行で
# 投稿する。手動実行（workflow_dispatch）はスキップしない。
ONE_OFF_SKIP_WINDOWS = [
    (ONE_OFF_SKIP_START, ONE_OFF_SKIP_END),
    (datetime(2026, 12, 12, 18, 0, tzinfo=JST),
     datetime(2026, 12, 12, 19, 0, tzinfo=JST)),
]


def should_skip_one_off_morning(now=None, event_name=None):
    """2026-12-12朝の定期実行かどうかを判定する。

    GitHub Actions の schedule 実行のみ対象（workflow_dispatch の
    手動実行はスキップしない）。イベント名が取得できない場合は
    ユーザー指示を優先して日時だけで判定する。
    """
    if event_name is None:
        event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    if event_name and event_name != "schedule":
        return False
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_jst = now.astimezone(JST)
    return any(start <= now_jst < end
               for start, end in ONE_OFF_SKIP_WINDOWS)


def pending_stock_request(history):
    """未処理の台本一括生成リクエスト (count, id) を返す。無ければ (0, None)。"""
    count = history.get("stock_request") or 0
    request_id = None
    if not count and os.path.exists("stock_request.json"):
        try:
            with open("stock_request.json", encoding="utf-8") as f:
                req = json.load(f)
            if req.get("id") and req["id"] != history.get("stock_request_done"):
                count = int(req.get("count") or 0)
                request_id = req["id"]
        except Exception as e:
            log(f"stock_request.json の読み込みをスキップ: {str(e)[:120]}")
    if not isinstance(count, int) or count < 0:
        count = 0
    return count, request_id


# ---------------------------------------------------------------- 企画キュー
def load_topics_queue():
    """topics_queue.json（企画100本選定フロー）を読み込む。無ければ空。"""
    try:
        with open(TOPICS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {"topics": []}
    except (OSError, ValueError):
        return {"topics": []}


def save_topics_queue(queue):
    try:
        with open(TOPICS_PATH, "w", encoding="utf-8") as f:
            json.dump(queue, f, ensure_ascii=False, indent=2)
    except OSError as e:
        log(f"topics_queue.json 保存をスキップ: {str(e)[:120]}")


def pick_topic(history):
    """新規台本生成に使う企画を1本選ぶ。

    status=approved を番号順に優先し、0件のときだけ pending から自動で
    1本選ぶ（安全フォールバック）。ワークフローは history.json しか
    コミットしないため、使用済み企画IDは history 側
    （topics_used / topics_done）でも管理し、キュー側の status が
    古くても二重使用しない二重管理にする。
    """
    queue = load_topics_queue()
    topics = sorted(queue.get("topics") or [],
                    key=lambda t: int(t.get("id") or 0))
    used = set(history.get("topics_used") or [])
    used |= set(history.get("topics_done") or [])
    for wanted in ("approved", "pending"):
        for topic in topics:
            if topic.get("status") == wanted \
                    and int(topic.get("id") or 0) not in used:
                if wanted == "pending":
                    log("approved企画が0件のため pending から自動選択: "
                        f"{topic.get('label', topic.get('id'))} "
                        f"{topic.get('title', '')}")
                return topic
    return None


def mark_topic_used(history, topic):
    """台本生成に使った企画を history に記録する（再使用防止）。"""
    if not topic:
        return
    tid = int(topic.get("id") or 0)
    used = history.setdefault("topics_used", [])
    if tid and tid not in used:
        used.append(tid)


def mark_topic_done(history, topic_id):
    """投稿完了した企画を done にする（history＋キュー両方）。"""
    if not topic_id:
        return
    tid = int(topic_id)
    done = history.setdefault("topics_done", [])
    if tid not in done:
        done.append(tid)
    queue = load_topics_queue()
    changed = False
    for topic in queue.get("topics") or []:
        if int(topic.get("id") or 0) == tid and topic.get("status") != "done":
            topic["status"] = "done"
            changed = True
    if changed:
        queue["updated_at"] = datetime.now(timezone.utc).isoformat()
        save_topics_queue(queue)
        _sync_topics_snapshot(history, queue)
    log(f"企画 #{tid:03d} を done に更新しました")

# ---------------------------------------------------------------- 企画自動補充
# ユーザー指示（2026-12-11、17:29訂正）: approved企画の残りが10本以下に
# なったら、未選定（pending）を全部破棄して新規企画100本に入れ替える
# （追加補充ではなくリセット）。approved/done と topic_profile は保持し、
# 破棄したpendingは selection_history に rejected として記録して
# 重複回避・好み学習に使う。ワークフローは history.json しか
# コミットしないため、キュー全体のスナップショットを history.json に保存し、
# 次回実行時に復元することで補充を引き継ぐ（ワークフロー変更不要）。
TOPICS_REFILL_THRESHOLD = 10   # approved残数がこれ以下でリセット
TOPICS_RESET_COOLDOWN_DAYS = 3  # 前回リセットからこの日数は再実行しない
TOPICS_RESET_MIN_GENERATED = 50  # 生成がこれ未満なら旧pendingを消さず中止


def _parse_ts(value):
    """ISO8601文字列を aware datetime に。読めなければ None。"""
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _queue_updated_at(queue):
    """キューの更新時刻（updated_at 優先、無ければ generated_at）。"""
    if not isinstance(queue, dict):
        return None
    return _parse_ts(queue.get("updated_at")) \
        or _parse_ts(queue.get("generated_at"))


def _sync_topics_snapshot(history, queue):
    """キュー全体＋topic_profile＋補充履歴を history にスナップショット保存。

    ワークフローがコミットする history.json 経由で、Actions内で発生した
    補充・done更新を次回実行へ引き継ぐための永続化。
    """
    import copy
    history["topics_queue_snapshot"] = {
        "updated_at": queue.get("updated_at") or queue.get("generated_at"),
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "queue": copy.deepcopy(queue),
        "refill_events": copy.deepcopy(
            history.get("topics_refill_events") or []),
    }


def resolve_topics_queue(history):
    """リポジトリの topics_queue.json と history スナップショットの
    どちらが新しいかで正を決め、キューを返す。

    - スナップショットの方が新しい（Actions内で補充済み）→ そちらを正とし、
      ローカルの topics_queue.json にも書き戻す（pick_topic等が読むため）。
    - ファイルの方が新しい／同時刻（Museが手動pushした）→ ファイルを正とし、
      スナップショットをファイル内容で更新する。
    手動変更時は approve_topics.py / research_topics.py が updated_at を
    現在時刻に更新するため、手動pushが正しく優先される。
    """
    file_queue = load_topics_queue()
    snap = history.get("topics_queue_snapshot") or {}
    snap_queue = snap.get("queue") if isinstance(snap, dict) else None
    if isinstance(snap_queue, dict) and snap_queue.get("topics"):
        snap_ts = _queue_updated_at(snap_queue) or _parse_ts(
            snap.get("updated_at"))
        file_ts = _queue_updated_at(file_queue)
        if snap_ts and (file_ts is None or snap_ts > file_ts):
            log("企画キュー: historyスナップショットが新しいため復元します"
                f"（{len(snap_queue['topics'])}本 / "
                f"updated_at={snap_queue.get('updated_at')}）")
            save_topics_queue(snap_queue)
            _sync_topics_snapshot(history, snap_queue)
            return snap_queue
    if file_queue.get("topics"):
        _sync_topics_snapshot(history, file_queue)
    return file_queue


def topics_remaining_counts(history, queue):
    """(approved残数, pending残数)。使用済み（topics_used/done）は除く。"""
    used = set(history.get("topics_used") or [])
    used |= set(history.get("topics_done") or [])
    approved = pending = 0
    for t in queue.get("topics") or []:
        if int(t.get("id") or 0) in used:
            continue
        if t.get("status") == "approved":
            approved += 1
        elif t.get("status") == "pending":
            pending += 1
    return approved, pending


def should_refill_topics(history, queue, now=None):
    """pendingリセット（入れ替え）すべきか (bool, 理由) を返す。

    条件: approved残数 <= 10（ユーザー指示）。
    ガード: 前回リセットから3日未満は再実行しない
    （リセット直後はapprovedが増えるまで条件を満たし続けるため、
      選定の猶予としてクールダウンを置く。pending上限ガードは
      入れ替え方式では不要なので置かない）。
    """
    now = now or datetime.now(timezone.utc)
    approved, pending = topics_remaining_counts(history, queue)
    if approved > TOPICS_REFILL_THRESHOLD:
        return False, f"approved残{approved}本（閾値{TOPICS_REFILL_THRESHOLD}超）"
    events = history.get("topics_refill_events") or []
    if events:
        last = _parse_ts(events[-1].get("at"))
        if last and (now - last).days < TOPICS_RESET_COOLDOWN_DAYS:
            return False, (f"approved残{approved}本だが前回リセット"
                           f"（{events[-1].get('at')}）から"
                           f"{TOPICS_RESET_COOLDOWN_DAYS}日未満のため見送り")
    return True, f"approved残{approved}本 / pending{pending}本を入れ替え"

def maybe_refill_topics(history, queue=None, generate_fn=None):
    """approved残数が閾値以下なら未選定pendingを全破棄し、新規企画100本に
    入れ替える（ユーザー指示 2026-12-11 17:29訂正: 追加補充ではなくリセット）。

    - approved（採用済み・未使用）と done（使用済み）は保持。
      id/label は既存最大IDの次から連番継続（再採番しないため
      history の topics_used/topics_done と衝突しない安全方式）。
    - 破棄したpendingは topic_profile.selection_history に
      action="rejected" で記録（重複回避リスト兼・好み学習材料）。
    - 生成を先に行い、成功（50本以上）を確認してから旧pendingを消す。
      生成失敗・不足時は旧pendingを残して中止（次回再試行）。
    - 失敗しても例外を投げずログのみ（本処理を止めない）。
    - リセットしたら history にイベントとスナップショットを記録する
      （Museが検知して選定Space反映・ユーザー通知するため）。
    戻り値: 追加本数（リセットなし/失敗は0）。
    generate_fn(queue, history) -> 追加企画リスト（テスト用差し替え口）。
    """
    try:
        if queue is None:
            queue = resolve_topics_queue(history)
        ok, reason = should_refill_topics(history, queue)
        if not ok:
            log(f"企画リセット: 不要（{reason}）")
            return 0
        approved_before, pending_before = topics_remaining_counts(
            history, queue)
        old_pending = [t for t in queue.get("topics") or []
                       if t.get("status") == "pending"]
        log(f"企画リセット: 開始（{reason}）新規100本を生成して"
            f"未選定{len(old_pending)}本と入れ替えます")
        if generate_fn is None:
            api_key = os.environ.get("GEMINI_API_KEY")
            if not api_key:
                log("企画リセット: GEMINI_API_KEY未設定のためスキップ")
                return 0
            import research_topics
            from google import genai
            client = genai.Client(api_key=api_key)

            def generate_fn(q, h):  # noqa: F811
                return research_topics.generate_topics(
                    q, h, client, log=log)
        # 先に生成（旧pendingも重複回避対象になる）。成功確認後に破棄する。
        new_topics = generate_fn(queue, history) or []
        if len(new_topics) < TOPICS_RESET_MIN_GENERATED:
            # 生成不足: 追加分を取り除き、旧pendingは残して中止
            new_ids = {int(t.get("id") or 0) for t in new_topics}
            queue["topics"] = [t for t in queue.get("topics") or []
                               if int(t.get("id") or 0) not in new_ids]
            log(f"企画リセット: 生成{len(new_topics)}本"
                f"（{TOPICS_RESET_MIN_GENERATED}本未満）のため中止、"
                "旧pendingを保持（次回再試行）")
            return 0
        old_ids = {int(t.get("id") or 0) for t in old_pending}
        queue["topics"] = [t for t in queue.get("topics") or []
                           if int(t.get("id") or 0) not in old_ids]
        # 破棄分を「選ばれなかった企画」として好み学習に記録
        try:
            import topic_profile
            used_ids = set(history.get("topics_used") or [])
            used_ids |= set(history.get("topics_done") or [])
            topic_profile.record_selection(
                queue,
                [t for t in old_pending
                 if int(t.get("id") or 0) not in used_ids],
                action="rejected", round_="auto_reset")
        except Exception as e:  # noqa: BLE001 記録失敗でリセットは止めない
            log(f"企画リセット: rejected記録をスキップ: {str(e)[:120]}")
        queue["updated_at"] = datetime.now(timezone.utc).isoformat()
        queue["source"] = "auto_reset"
        save_topics_queue(queue)
        approved_after, pending_after = topics_remaining_counts(
            history, queue)
        event = {
            "at": datetime.now(timezone.utc).isoformat(),
            "type": "reset",
            "added": len(new_topics),
            "discarded_pending": len(old_pending),
            "approved_remaining_before": approved_before,
            "approved_remaining_after": approved_after,
            "pending_before": pending_before,
            "pending_after": pending_after,
            "first_id": new_topics[0].get("id"),
            "last_id": new_topics[-1].get("id"),
            "source": "auto_reset",
        }
        history.setdefault("topics_refill_events", []).append(event)
        _sync_topics_snapshot(history, queue)
        save_history(history)
        log(f"企画リセット: 完了 未選定{len(old_pending)}本を破棄し"
            f"新規{len(new_topics)}本に入れ替え"
            f"（#{event['first_id']:03d}〜#{event['last_id']:03d} / "
            f"approved残{approved_after}本 / pending{pending_after}本）")
        return len(new_topics)
    except Exception as e:  # noqa: BLE001 本処理を止めない
        log(f"企画リセット: 失敗（本処理は続行）: {str(e)[:200]}")
        return 0


# ---------------------------------------------------------------- 棒人間エンジン
def draw_brain_icon(draw, cx, cy, r):
    """脳の簡易アイコン（ピンクの塊＋脳ミソ曲線）。"""
    if globals().get("_UNIFIED_VIDEO", True):
        pink, dark = (219, 234, 254), (37, 99, 235)
    else:  # サムネ用バッジは従来色のまま
        pink, dark = (249, 168, 212), (219, 39, 119)
    draw.ellipse([cx - r, cy - r * 0.85, cx + r, cy + r * 0.85],
                 fill=pink, outline=dark, width=max(3, int(r * 0.09)))
    draw.line([cx, cy - r * 0.8, cx, cy + r * 0.8], fill=dark,
              width=max(3, int(r * 0.07)))
    for s in (-1, 1):
        for k in range(2):
            yy = cy - r * 0.35 + k * r * 0.55
            draw.arc([cx + s * r * 0.12 - r * 0.3, yy - r * 0.22,
                      cx + s * r * 0.12 + r * 0.3, yy + r * 0.22],
                     start=300 if s > 0 else 120, end=120 if s > 0 else 300,
                     fill=dark, width=max(2, int(r * 0.06)))


# ---------------------------------------------------------------- 独自ブランド要素
def draw_character_marks(draw, head_cx, head_cy, r, character, ink, t=0.0,
                         face=None, head_fill=None, sweat_scale=1.0):
    """看板キャラの区別アイコン（最小限）。

    hack=頭上のミニマル電球＋白い眼鏡 / dara=汗1〜2個のみ。
    黄色集中線・キラキラ・困り眉は廃止。ink は顔面側の色
    （塗りつぶし頭の上では白系）を受け取る。
    """
    if character == "hack":
        # 頭上の青い小ドットは「点・ホコリ」に見えるため動画では廃止
        # （2026-12-12 ユーザー指示）。区別は眼鏡で十分。サムネは不変
        # のため従来のミニマル電球を残す。ひらめき時は prop="bulb" の
        # 黄色い電球が別途ハッキリ出る。
        # 頭頂部の青ピン/電球ドットは動画・サムネとも廃止
        # （2026-12-12 ユーザー指示。区別は眼鏡のみ）
        # 眼鏡: 頭の塗りと必ず反転させる。ダーク背景では博士の頭が
        # 白系シルエットになるため、白い眼鏡だと消える（2026-12-12
        # バグ修正）。明るい頭には濃紺、暗い頭には白で描く。
        _hf = head_fill or (15, 23, 42)
        _lum = 0.299 * _hf[0] + 0.587 * _hf[1] + 0.114 * _hf[2]
        glass = (15, 23, 42) if _lum > 140 else (248, 250, 252)
        ex, ey, gr = r * 0.38, head_cy - r * 0.08, r * 0.32
        for sgn in (-1, 1):
            bx = head_cx + sgn * ex
            draw.ellipse([bx - gr, ey - gr * 0.82, bx + gr, ey + gr * 0.82],
                         outline=glass, width=max(3, int(r * 0.10)))
        draw.line([head_cx - ex + gr, ey, head_cx + ex - gr, ey],
                  fill=glass, width=max(3, int(r * 0.10)))
    elif character == "dara" and face != "happy":
        # 汗1〜2個だけ（眉・キラキラは描かない）
        for sgn in (-1, 1):
            sx = head_cx + sgn * r * 1.18
            sy = head_cy - r * 0.42 + ((t * 0.7 + (0.5 if sgn > 0 else 0))
                                       % 1.0) * r * 0.55
            sr = r * 0.17 * sweat_scale
            draw.polygon([(sx, sy - sr * 1.5),
                          (sx - sr * 0.8, sy + sr * 0.4),
                          (sx + sr * 0.8, sy + sr * 0.4)],
                         fill=(96, 165, 250))
            draw.ellipse([sx - sr * 0.8, sy, sx + sr * 0.8,
                          sy + sr * 1.4], fill=(96, 165, 250))


def draw_channel_badge(draw, cx, cy, r):
    """円形シンボルバッジ「脳×稲妻」を描く（サムネ右上固定）。"""
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(13, 27, 62),
                 outline=(255, 255, 255), width=max(4, int(r * 0.09)))
    draw.ellipse([cx - r * 0.86, cy - r * 0.86, cx + r * 0.86,
                  cy + r * 0.86], outline=(250, 204, 21),
                 width=max(2, int(r * 0.045)))
    draw_brain_icon(draw, cx - r * 0.18, cy, r * 0.52)
    # 稲妻
    bx, by, s = cx + r * 0.38, cy, r
    draw.polygon([(bx + s * 0.10, by - s * 0.62), (bx - s * 0.34, by + s * 0.10),
                  (bx - s * 0.02, by + s * 0.10), (bx - s * 0.14, by + s * 0.62),
                  (bx + s * 0.36, by - s * 0.14), (bx + s * 0.02, by - s * 0.14)],
                 fill=(250, 204, 21), outline=(13, 27, 62))


def _brand_scene(heading, chunks, section, visual_type="mystery_reveal",
                 diagram_type="text", statement="", se_type="pop",
                 action="point", pose="idea", motif="brain", **extra):
    scene = {
        "heading": heading, "visual_type": visual_type,
        "diagram_type": diagram_type, "statement": statement,
        "se_type": se_type, "action": action, "pose": pose,
        "prop": "bulb" if pose == "idea" else "none", "motif": motif,
        "section": section, "brand": True,
        "speaker": "hack", "emotion": "idea" if pose == "idea" else "happy",
        "chunks": [{"display_text": d, "tts_text": t} for d, t in chunks],
    }
    scene.update(extra)
    scene["display_text"] = "".join(d for d, _ in chunks)
    scene["tts_text"] = "".join(t for _, t in chunks)
    return scene


def insert_brand_scenes(data):
    """決めフレーズ2箇所と処方箋コーナーを制作時に自動挿入する。

    承認済みstockの内容自体は書き換えず、制作用シーン列のコピーに
    挿入する。既に含まれていれば重複挿入しない。
    """
    scenes = [dict(s) for s in (data.get("scenes") or [])]
    if not scenes:
        return scenes
    all_text = "".join(str(s.get("display_text") or "") for s in scenes)
    motif = data.get("motif") or "brain"
    last_section = max(int(s.get("section", 0) or 0) for s in scenes)

    # 1) 導入フックの後（第1部の直後）に合図フレーズ
    if BRAND_INTRO_PHRASE not in all_text:
        intro_idx = [i for i, s in enumerate(scenes)
                     if int(s.get("section", 0) or 0) == 0]
        pos = (intro_idx[-1] + 1) if intro_idx else min(4, len(scenes))
        scenes.insert(pos, _brand_scene(
            "脳のバグを書き換える",
            [("さあ、あなたの脳のバグを", "さあ、あなたののうのバグを"),
             ("仕組みで書き換えましょう。", "しくみでかきかえましょう。")],
            section=0, statement="脳のバグを仕組みで書き換える",
            se_type="idea", action="point", pose="idea", motif="brain"))

    # 2) 終盤（最終シーンの直前）に処方箋コーナー
    has_corner = any(s.get("visual_type") == "prescription"
                     or "脳内ハック処方箋" in str(s.get("heading") or "")
                     for s in scenes)
    if not has_corner:
        symptom = str(data.get("symptom") or data.get("theme")
                      or data.get("sub_topic") or "集中できない悩み")
        prescription = str(data.get("prescription") or "")
        if not prescription:
            tail = [s for s in scenes
                    if int(s.get("section", 0) or 0) == last_section]
            steps = []
            for s in tail:
                for it in (s.get("items") or []):
                    if str(it).strip():
                        steps.append(str(it).strip())
            if steps:
                prescription = "・".join(steps[:3])
            else:
                heads = [str(s.get("heading") or "") for s in tail
                         if str(s.get("heading") or "")]
                prescription = "・".join(heads[-4:-1]) if len(heads) >= 4 \
                    else (heads[-1] if heads else "5分だけ環境を変える")
        scenes.insert(max(len(scenes) - 1, 0), _brand_scene(
            "脳内ハック処方箋",
            [("今日の脳内ハック処方箋です。",
              "きょうののうないハックしょほうせんです。"),
             ("症状と、5分でできる", "しょうじょうと、ごふんでできる"),
             ("処方薬はこちらです。", "しょほうやくはこちらです。")],
            section=last_section, visual_type="prescription",
            diagram_type="prescription", se_type="prescription",
            action="celebrate", pose="happy", motif=motif,
            symptom=symptom, prescription=prescription))

    # 3) エンディング締めフレーズ（最後）
    if BRAND_ENDING_PHRASE not in all_text:
        scenes.append(_brand_scene(
            "気合や根性は不要",
            [("気合や根性は不要。", "きあいやこんじょうはふよう。"),
             ("脳の仕組みを味方につけて", "のうのしくみをみかたにつけて"),
             ("勝ちましょう。", "かちましょう。")],
            section=last_section,
            statement="脳の仕組みを味方につけて勝つ",
            se_type="idea", action="celebrate", pose="happy", motif="brain"))
    return scenes


# ---------------------------------------------------------------- 2人掛け合い・感情・ダミー文字防御
EMOTIONS = ["sad", "shock", "happy", "idea", "angry", "neutral"]
# emotion -> (face, action, prop, se_type)。セリフ感情と表情・ポーズ・
# エフェクトを一致させるための唯一の対応表。
EMOTION_VISUAL = {
    "sad":     ("tired", "tired", "sweat", "question"),
    "shock":   ("surprise", "surprise", "exclamation", "shock"),
    "happy":   ("happy", "celebrate", "heart", "idea"),
    "idea":    ("happy", "point", "bulb", "idea"),
    "angry":   ("troubled", "question", "sweat", "shock"),
    "neutral": ("normal", "idle", "none", "pop"),
}
_EMOTION_KEYWORDS = [
    ("shock", ["えっ", "うわ", "まさか", "衝撃", "びっくり", "驚", "！？",
               "本当ですか", "マジ", "うそ", "嘘"]),
    ("sad", ["やってられない", "つらい", "辛い", "しんど", "疲れ", "眠い",
             "だる", "落ち込", "最悪", "ダメだ", "できない", "続かない",
             "やる気が出ない", "ぐったり", "…"]),
    ("angry", ["ふざけ", "なんでだよ", "腹立", "ムカ", "許せ", "ひどい"]),
    ("happy", ["やった", "嬉し", "楽しい", "すごい", "最高", "勝ち",
               "できた", "気持ちいい", "スッキリ"]),
    ("idea", ["なるほど", "分かった", "わかった", "閃", "ひらめ", "つまり",
              "ポイント", "コツ", "仕組み", "理由は", "実は"]),
]
_DARAKE_KEYWORDS = ["えっ", "うわ", "俺", "私も", "やりがち", "心の声",
                    "本音", "疑問", "なぜ", "どうして", "ですか", "ますか",
                    "やってられない", "つらい", "しんど", "疲れ", "眠い",
                    "あるある", "失敗", "悩み", "困", "ダメ", "できない"]
_HACK_KEYWORDS = ["実は", "仕組み", "理由", "データ", "実験", "研究",
                  "ポイント", "対策", "方法", "結論", "つまり", "大切",
                  "大事", "コツ", "処方", "書き換え", "味方", "不要"]


# セリフ文面が明確にネガティブな場合は、台本側の emotion タグが
# happy/idea でも文面を優先する（紙吹雪・喜びアニメ誤発動防止）。
_STRONG_NEGATIVE = ["絶望", "寝落ち", "アンインストール", "自己嫌悪",
                    "台無し", "もうダメ", "やめちゃ", "挫折して",
                    "責めて", "ゴミみたい", "自暴自棄", "嫌になっ",
                    "全部ゼロ", "水の泡", "メンタル持ちません",
                    "必ず失敗", "構造的に必ず", "根性で失敗"]
_STRONG_POSITIVE = ["やった", "嬉しい", "心が軽く", "肩の荷が下り",
                    "今すぐ試したい", "楽しんでみます"]
# 画面上のNG表現（比較の左側・要点等）。セリフが前向きでも、
# NG側キャラが紙吹雪 celebrate になる誤演出を防ぐために使う。
_NEGATIVE_CONTEXT = ["失敗", "挫折", "意志力頼み", "根性で", "気合いで耐える",
                     "必ず失敗", "消耗", "枯渇", "フリーズ", "逆効果",
                     "後回し", "能力オーバー", "我慢して実行", "絶望"]


def _negative_context(scene):
    parts = [str(scene.get(k) or "") for k in
             ("display_text", "heading", "emphasis", "a_label")]
    parts += [str(v) for v in (scene.get("points") or [])]
    parts += [str(v) for v in (scene.get("items") or [])]
    for pt in scene.get("compare_points") or []:
        if isinstance(pt, dict):
            parts.append(str(pt.get("a") or ""))
    text = " ".join(parts)
    return any(w in text for w in _NEGATIVE_CONTEXT)


def infer_emotion(scene):
    """シーンの emotion を決める（文面の強い感情 > 指定タグ > 推定）。"""
    _txt = " ".join([str(scene.get("display_text") or ""),
                     str(scene.get("heading") or "")])
    if any(w in _txt for w in _STRONG_NEGATIVE):
        return "sad"
    e = str(scene.get("emotion") or "").lower()
    if e in EMOTIONS:
        if e in ("sad", "angry") and any(w in _txt
                                        for w in _STRONG_POSITIVE):
            return "happy"
        return e
    text = " ".join([str(scene.get("heading") or ""),
                     str(scene.get("display_text") or ""),
                     str(scene.get("inner_text") or ""),
                     str(scene.get("emphasis") or "")])
    for emo, words in _EMOTION_KEYWORDS:
        if any(w in text for w in words):
            return emo
    pose = str(scene.get("pose") or "")
    return {"troubled": "sad", "headache": "sad", "surprise": "shock",
            "shock": "shock", "happy": "happy", "idea": "idea",
            "shout": "angry"}.get(pose, "neutral")


def infer_speaker(scene, index=0, prev_speaker=None):
    """シーンの話者を決める（darake / hack）。

    新形式は speaker 指定を尊重。旧形式（speaker無し）は文面ヒューリ
    スティックで推定する: 心の声・悩み・疑問・リアクションはダラけ君、
    解説・データ・結論・対策はハック博士。同点なら前シーンと交代させて
    掛け合いのテンポを作る。
    """
    sp = str(scene.get("speaker") or "").lower()
    if sp in DIALOGUE_SPEAKERS:
        return sp
    if scene.get("brand") or scene.get("visual_type") == "prescription":
        return "hack"
    text = " ".join([str(scene.get("heading") or ""),
                     str(scene.get("display_text") or ""),
                     str(scene.get("inner_text") or ""),
                     str(scene.get("surface_text") or "")])
    d = sum(1 for w in _DARAKE_KEYWORDS if w in text)
    h = sum(1 for w in _HACK_KEYWORDS if w in text)
    if scene.get("inner_text"):
        d += 2
    vtype = str(scene.get("visual_type") or "").lower()
    if vtype in ("animated_chart", "isometric_3d", "cross_section",
                 "ab_comparison", "timeline_ba"):
        h += 2
    if d > h:
        return "darake"
    if h > d:
        return "hack"
    if prev_speaker in DIALOGUE_SPEAKERS:
        return "hack" if prev_speaker == "darake" else "darake"
    return "darake" if index % 2 == 0 else "hack"


def normalize_scene_dialogue(scene, index=0, prev_speaker=None):
    """speaker/emotion を確定し、感情と矛盾するポーズ・演出を直す。"""
    scene = dict(scene)
    scene["speaker"] = infer_speaker(scene, index, prev_speaker)
    scene["emotion"] = infer_emotion(scene)
    face, action, prop, se = EMOTION_VISUAL[scene["emotion"]]
    pose = str(scene.get("pose") or "")
    cur_action = str(scene.get("action") or "")
    # 感情と真逆の演出を矯正する（ネガティブで万歳/紙吹雪を絶対に出さない）
    if scene["emotion"] in ("sad", "angry", "shock"):
        if cur_action in ("celebrate", "walk", "run") or pose in (
                "happy", "smug", "sly", "idea"):
            scene["action"] = action
            scene["pose"] = {"sad": "troubled", "angry": "shout",
                             "shock": "surprise"}[scene["emotion"]]
            scene["prop"] = prop
        if scene.get("a_action") == "celebrate":
            scene["a_action"] = "tired"
        if scene.get("b_action") == "celebrate" and \
                scene["speaker"] == "hack":
            scene["b_action"] = "point"
    elif scene["emotion"] in ("happy", "idea"):
        if cur_action == "celebrate" and _negative_context(scene) and \
                str(scene.get("visual_type") or "").lower() == "ab_comparison":
            # NG比較（意志力頼み・根性で失敗等）の場面で紙吹雪を出さない
            scene["action"] = "tired"
            scene["pose"] = "troubled"
            scene["prop"] = "sweat"
        elif cur_action == "tired" or pose in ("troubled", "headache"):
            scene["action"] = action
            scene["pose"] = "happy" if scene["emotion"] == "happy" else "idea"
            scene["prop"] = prop
    if not scene.get("se_type"):
        scene["se_type"] = se
    elif scene["emotion"] == "shock" and scene.get("se_type") == "pop":
        scene["se_type"] = "shock"
    return scene


# --- ダミー文字（プレースホルダー）防御 ---
_PLACEHOLDER_WORDS = ["要素1", "要素2", "要素3", "要素4", "要素5",
                      "データなし", "ラベル1", "ラベル2", "項目1", "項目2",
                      "テキスト", "サンプル", "ダミー", "未定", "TBD",
                      "placeholder", "Lorem", "――", "○○", "××",
                      "仕組みを知る"]  # 仮テキスト残存の完全削除（2026-12-12）


def _is_placeholder(value):
    v = str(value or "").strip()
    if not v:
        return True
    return any(w in v for w in _PLACEHOLDER_WORDS)


def scene_placeholder_problems(scene):
    """画面に出る文字列にダミー/空データがあれば問題リストを返す。"""
    problems = []
    vtype = str(scene.get("visual_type") or "").lower()
    dtype = str(scene.get("diagram_type") or "").lower()
    for key in ("heading", "statement", "visual_title", "emphasis",
                "inner_text", "surface_text", "a_label", "b_label"):
        v = scene.get(key)
        if v and _is_placeholder(v) and str(v).strip() not in ("A", "B"):
            problems.append(f"{key}={v!r}")
    for key in ("points", "items", "chart_labels", "map_points"):
        for v in scene.get(key) or []:
            if _is_placeholder(v):
                problems.append(f"{key}={v!r}")
    for pt in scene.get("compare_points") or []:
        for key in ("label", "a", "b"):
            if _is_placeholder(pt.get(key)):
                problems.append(f"compare_points.{key}={pt.get(key)!r}")
    for layer in scene.get("layers") or []:
        if _is_placeholder(layer.get("label")):
            problems.append(f"layers.label={layer.get('label')!r}")
    for ms in scene.get("milestones") or []:
        if _is_placeholder(ms.get("year")) or _is_placeholder(ms.get("label")):
            problems.append(f"milestones={ms!r}")
    for num in scene.get("numbers") or []:
        if _is_placeholder(num.get("value")):
            problems.append(f"numbers.value={num.get('value')!r}")
    # 図解種別に対して必須データが空なら問題（描画側ダミーの元）
    if dtype in ("flow", "steps") and not (scene.get("items") or []):
        problems.append("items が空（flow/steps）")
    if (vtype in ("animated_chart", "isometric_3d") or dtype in ("chart", "iso")) \
            and not (scene.get("chart_labels") or []):
        problems.append("chart_labels が空")
    if (vtype == "cross_section" or dtype == "section") \
            and not (scene.get("layers") or []):
        problems.append("layers が空")
    if (vtype == "timeline_ba" or dtype == "timeline") \
            and not (scene.get("milestones") or []):
        problems.append("milestones が空")
    if dtype == "number" and not (scene.get("numbers") or []):
        problems.append("numbers が空")
    if vtype == "ab_comparison" and not (scene.get("compare_points") or []):
        problems.append("compare_points が空")
    return problems


def _concrete_fallbacks(scene, data=None):
    """テーマ・見出し・要点から具体テキストの代替候補を作る。"""
    data = data or {}
    cands = []
    for v in (scene.get("points") or []):
        if not _is_placeholder(v):
            cands.append(str(v))
    for v in (scene.get("heading"), data.get("core_message"),
              data.get("theme"), data.get("prescription"),
              scene.get("emphasis")):
        if v and not _is_placeholder(v):
            cands.append(str(v))
    cands += ["視界から消す", "5分だけ試す",
              "我慢しない工夫", "環境を先に変える"]
    # 重複除去（順序維持）
    seen, out = set(), []
    for c in cands:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def sanitize_scene_placeholders(scene, data=None):
    """ダミー文字・空データを具体テキストへ置換する（最終防御）。

    台本生成リトライでも残った場合や旧stock制作時に、画面へ
    「要素1」「データなし」等を絶対に出さないための置換。
    """
    scene = dict(scene)
    fb = _concrete_fallbacks(scene, data)
    fi = [0]

    def nxt():
        v = fb[min(fi[0], len(fb) - 1)]
        fi[0] += 1
        return v

    for key in ("heading", "statement", "visual_title", "emphasis",
                "inner_text", "surface_text"):
        if str(scene.get(key) or "").strip() == "仕組みを知る":
            scene[key] = ""
        elif scene.get(key) and _is_placeholder(scene[key]):
            scene[key] = nxt()
    for key in ("a_label", "b_label"):
        if _is_placeholder(scene.get(key)):
            scene[key] = "我慢する対策" if key == "a_label" else "仕組みの対策"
    for key in ("points", "items", "map_points"):
        vals = scene.get(key) or []
        if vals:
            # 「仕組みを知る」等の仮テキストは置換せず除去する
            # （置換すると見出し等の重複表示になるため）
            scene[key] = [str(v) for v in vals
                          if str(v).strip() != "仕組みを知る"]
            scene[key] = [v if not _is_placeholder(v) else nxt()
                          for v in scene[key]]
    if scene.get("compare_points"):
        fixed = []
        for pt in scene["compare_points"]:
            pt = dict(pt)
            if _is_placeholder(pt.get("label")):
                pt["label"] = "続けやすさ"
            if _is_placeholder(pt.get("a")):
                pt["a"] = "意志で耐える"
            if _is_placeholder(pt.get("b")):
                pt["b"] = "環境を変える"
            fixed.append(pt)
        scene["compare_points"] = fixed
    elif str(scene.get("visual_type") or "").lower() == "ab_comparison":
        scene["compare_points"] = [
            {"label": "続けやすさ", "a": "意志で耐える", "b": "環境を変える"},
            {"label": "疲れ方", "a": "我慢で消耗", "b": "戦わずに済む"}]
    dtype = str(scene.get("diagram_type") or "").lower()
    vtype = str(scene.get("visual_type") or "").lower()
    if dtype in ("flow", "steps") and not (scene.get("items") or []):
        scene["items"] = fb[:3]
    if (vtype in ("animated_chart", "isometric_3d", "dynamic_chart")
            or dtype in ("chart", "iso")):
        labels = [str(v) for v in (scene.get("chart_labels") or [])
                  if not _is_placeholder(v)]
        values = []
        for v in scene.get("chart_values") or []:
            try:
                values.append(float(v))
            except (TypeError, ValueError):
                pass
        if not labels or not values:
            # 数値データが無い図解は、捏造グラフにせず要点テキスト図解へ切替
            scene["visual_type"] = "mystery_reveal"
            scene["diagram_type"] = "text"
            if _is_placeholder(scene.get("statement")):
                scene["statement"] = fb[0]
            scene.pop("chart_labels", None)
            scene.pop("chart_values", None)
        else:
            n = min(len(labels), len(values))
            scene["chart_labels"] = labels[:n]
            scene["chart_values"] = values[:n]
    if (vtype == "cross_section" or dtype == "section") \
            and not (scene.get("layers") or []):
        scene["layers"] = [
            {"label": "見えている行動", "note": "表面のクセ"},
            {"label": "脳の仕組み", "note": "本当の原因"},
            {"label": "変える場所", "note": "環境の設計"}]
    if scene.get("layers"):
        scene["layers"] = [
            {"label": (str(l.get("label")) if not _is_placeholder(l.get("label"))
                       else nxt()),
             "note": (str(l.get("note") or "")
                      if not _is_placeholder(l.get("note")) else "")}
            for l in scene["layers"]]
    if (vtype == "timeline_ba" or dtype == "timeline") \
            and not (scene.get("milestones") or []):
        scene["milestones"] = [
            {"year": "今まで", "label": "我慢で耐える"},
            {"year": "今日から", "label": "仕組みで変える"}]
    if scene.get("milestones"):
        scene["milestones"] = [
            {"year": (str(m.get("year")) if not _is_placeholder(m.get("year"))
                      else "今日"),
             "label": (str(m.get("label")) if not _is_placeholder(m.get("label"))
                       else nxt())}
            for m in scene["milestones"]]
    if dtype == "number" and not (scene.get("numbers") or []):
        scene["numbers"] = [{"value": "5分", "label": "今日できる対策"}]
    if scene.get("numbers"):
        scene["numbers"] = [
            {"value": (str(n.get("value"))
                       if not _is_placeholder(n.get("value")) else "5分"),
             "label": (str(n.get("label") or "")
                       if not _is_placeholder(n.get("label")) else "")}
            for n in scene["numbers"]]
    return scene


def prepare_scenes_for_production(scenes, data=None):
    """制作直前に全シーンへ話者/感情確定＋ダミー置換＋見た目の変化付け。

    直前シーンと同じ (motif, prop) の連続使い回しを避け、脳モチーフの
    連投も抑える。元のstockデータは書き換えない（コピーに適用）。
    """
    scenes = run_tts_qa([dict(s) for s in scenes], label="制作前")
    out = []
    prev_speaker = None
    prev_combo = None
    brain_streak = 0
    alt_props = ["bulb", "question_mark", "exclamation", "heart",
                 "magnifier", "sweat", "scale", "brain"]
    alt_motifs = ["timer", "book", "clock", "mirror", "scale", "coffee"]
    for i, raw in enumerate(scenes):
        scene = sanitize_scene_placeholders(raw, data)
        scene = normalize_scene_dialogue(scene, i, prev_speaker)
        prev_speaker = scene["speaker"]
        motif = scene.get("motif") or infer_motif(scene)
        if motif == "brain":
            brain_streak += 1
            if brain_streak > 2 and not scene.get("brand"):
                motif = alt_motifs[i % len(alt_motifs)]
                brain_streak = 0
        else:
            brain_streak = 0
        scene["motif"] = motif
        combo = (motif, str(scene.get("prop") or "none"),
                 str(scene.get("bg") or ""))
        if combo == prev_combo and not scene.get("brand"):
            scene["prop"] = alt_props[i % len(alt_props)]
            combo = (motif, scene["prop"], combo[2])
        prev_combo = combo
        scene["heading"] = str(scene.get("heading") or "")[:10]
        out.append(scene)
    return assign_visual_blocks(out)

# 話題ブロック（15〜25秒）で画面キャンバスを維持するためのフィールド。
# ブロック内では代表シーンの図解・背景・モチーフを使い続け、
# ハイライト・グラフの伸び・群衆移動など意味のある動きだけを進める。
_BLOCK_CANVAS_FIELDS = (
    "visual_type", "diagram_type", "chart_kind", "chart_labels",
    "chart_values", "chart_unit", "chart_metric", "chart_source",
    "crowd_percent", "crowd_label", "layers", "items",
    "numbers", "milestones", "compare_points", "a_label", "b_label",
    "a_pose", "b_pose", "a_action", "b_action", "statement",
    "visual_title", "motif", "bg", "points", "map_points", "panels",
)
_BLOCK_MAIN_VISUALS = ("crowd_sim", "dynamic_chart", "animated_chart",
                       "ab_comparison", "camera_pan")


def assign_visual_blocks(scenes, block_size=4):
    """連続シーンを話題ブロックに束ね、同一キャンバスを割り当てる。

    - 同じ部（section）の中で最大 block_size シーン（約15〜25秒）を1ブロック
    - 台本側に block_id があればその境界を尊重する
    - ブランド/処方箋シーンは単独ブロック
    - 代表キャンバスは群衆/グラフ等のメイン図解を優先し、無ければ先頭シーン
    既存台本（block情報なし）でも描画側でグルーピングできる。
    """
    blocks = []
    cur = []
    for pos, scene in enumerate(scenes):
        # 冒頭15秒（導入の先頭3シーン）は話題ブロックに束ねず、
        # 1シーンごとに画面・構図を切り替える（視覚的リズム）。
        # 本編は話題ブロック画面維持（昨日の改善）を続ける。
        intro_cut = (int(scene.get("section", 0) or 0) == 0 and pos < 3
                     and not scene.get("brand"))
        scene["_intro_cut"] = intro_cut
        single = intro_cut or bool(scene.get("brand")) or \
            str(scene.get("visual_type") or "").lower() == "prescription"
        if cur and (single or len(cur) >= block_size
                    or int(scene.get("section", 0) or 0)
                    != int(cur[0].get("section", 0) or 0)
                    or (scene.get("block_id") is not None
                        and cur[0].get("block_id") is not None
                        and scene.get("block_id") != cur[0].get("block_id"))):
            blocks.append(cur)
            cur = []
        cur.append(scene)
        if single:
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    # 同じ背景・レイアウト・モチーフのブロックを連続させない
    _alt_motifs = ["calendar", "battery", "rocket", "plant", "magnet",
                   "trophy", "timer", "book", "mirror", "scale", "coffee",
                   "smartphone", "bed", "game", "money", "cake"]
    _generic_motifs = {"brain", "clock", "timer", "scale", ""}
    _prev_key = None
    _recent_motifs = []
    for bid0, block in enumerate(blocks):
        rep0 = block[0]
        key = (str(rep0.get("visual_type") or ""),
               str(rep0.get("motif") or ""), str(rep0.get("bg") or ""))
        # 同じ絵の繰り返し防止: 汎用モチーフ（脳・時計等）が前ブロックと
        # 同じなら、ブロック番号で回した別モチーフに差し替える。
        # テーマ固有モチーフ（スマホ等）の連続は内容一致を優先して残す。
        if (not rep0.get("brand") and key[1] in _generic_motifs
                and key[1] in _recent_motifs[-2:]):
            new_motif = _alt_motifs[(bid0 + VIDEO_VISUAL_SEED)
                                    % len(_alt_motifs)]
            if new_motif == key[1]:
                new_motif = _alt_motifs[(bid0 + VIDEO_VISUAL_SEED + 1)
                                        % len(_alt_motifs)]
            for sc in block:
                sc["motif"] = new_motif
            key = (key[0], new_motif, key[2])
        _prev_key = key
        _recent_motifs.append(key[1])
    _assign_block_compositions(blocks)
    for bid, block in enumerate(blocks):
        rep_scene = next(
            (sc for sc in block
             if str(sc.get("visual_type") or "").lower()
             in _BLOCK_MAIN_VISUALS), block[0])
        canvas = {k: rep_scene[k] for k in _BLOCK_CANVAS_FIELDS
                  if rep_scene.get(k) not in (None, "", [])}
        heading = str(block[0].get("heading") or "")[:10]
        for j, sc in enumerate(block):
            sc["_block_id"] = bid
            sc["_block_index"] = j
            sc["_block_size"] = len(block)
            sc["_block_mirror"] = (bid % 2 == 1)
            sc["_block_heading"] = heading
            if len(block) > 1:
                sc["_block_canvas"] = canvas
    _assign_animation_state(scenes)
    return scenes


def _anim_state_key(scene):
    """カウントアップ/ゲージ系図解の同一性キー（値まで含む）。"""
    canvas = scene.get("_block_canvas") or {}
    def _get(k):
        return scene.get(k) if scene.get(k) not in (None, "", []) \
            else canvas.get(k)
    vtype = str(_get("visual_type") or "").lower()
    dtype = str(_get("diagram_type") or "").lower()
    if vtype == "crowd_sim" or _get("crowd_percent") is not None:
        return ("crowd", _get("crowd_percent"),
                tuple(_get("chart_values") or []))
    if vtype in ("dynamic_chart", "animated_chart") or dtype == "chart":
        return ("chart", tuple(_get("chart_labels") or []),
                tuple(_get("chart_values") or []))
    if dtype == "section" or vtype == "cross_section":
        layers = _get("layers") or []
        text = " ".join(str(l.get("label", "")) + str(l.get("note", ""))
                        for l in layers if isinstance(l, dict))
        if any(w in text for w in ("充電", "電池", "バッテリー",
                                   "枯渇", "満充電")):
            return ("battery", text)
    return None


def _assign_animation_state(scenes):
    """同じ図解が連続するカットで数値が0等に逆戻りしないよう、
    前カットの到達状態を引き継ぐ（2026-12-12恒久対策）。

    - crowd/chart: 直前シーンと同一キーなら _countup_from=1.0
      （到達済みから開始し、再カウントアップしない）
    - battery: 直前が同じバッテリー図なら開始%を前カット終了値にし、
      単調減少を保証する
    """
    prev_key = None
    prev_battery_end = None
    for sc in scenes:
        key = _anim_state_key(sc)
        if key is not None and key == prev_key:
            if key[0] in ("crowd", "chart"):
                sc["_countup_from"] = 1.0
            elif key[0] == "battery" and prev_battery_end is not None:
                sc["_battery_from_pct"] = prev_battery_end
        if key is not None and key[0] == "battery":
            # このシーン終了時点の%をブロック内位置から近似する
            size = max(1, int(sc.get("_block_size", 1) or 1))
            idx = int(sc.get("_block_index", 0) or 0)
            start = float(sc.get("_battery_from_pct", 100.0))
            frac = (idx + 1) / size
            prev_battery_end = start + (20.0 - start) * frac
        else:
            prev_battery_end = None
        prev_key = key


def _comp_prescription(img, draw, scene, index, t):
    """名物コーナー『今日の脳内ハック処方箋』のカルテ風ビジュアル。"""
    from PIL import Image, ImageDraw
    # 両キャラ（左右固定: ダラけ君=左 / ハック博士=右。全構図共通）
    draw_stick_anim(draw, 185, 838, 330, "nod", t, flip=1,
                    character="dara", face="happy")
    draw_stick_anim(draw, WIDTH - 185, 838, 330, "point", t, flip=-1,
                    character="hack", face="normal", speaking=True)
    # 処方箋カード
    x0, y0, x1, y1 = 380, 215, WIDTH - 380, 838
    _record_figure((x0, y0, x1, y1), "prescription_card")
    draw.rounded_rectangle([x0 + 10, y0 + 12, x1 + 10, y1 + 12], radius=36,
                           fill=(148, 163, 184))
    draw.rounded_rectangle([x0, y0, x1, y1], radius=36,
                           fill=(255, 255, 255), outline=(30, 41, 59),
                           width=9)
    # ヘッダー帯＋十字マーク
    draw.rounded_rectangle([x0, y0, x1, y0 + 118], radius=36,
                           fill=(15, 23, 42))
    draw.rectangle([x0, y0 + 70, x1, y0 + 118], fill=(15, 23, 42))
    cxm, cym = x0 + 78, y0 + 59
    draw.rectangle([cxm - 14, cym - 36, cxm + 14, cym + 36],
                   fill=(255, 255, 255))
    draw.rectangle([cxm - 36, cym - 14, cxm + 36, cym + 14],
                   fill=(255, 255, 255))
    draw_text_safe(draw, "今日の脳内ハック処方箋",
                   (x0 + 140, y0 + 14, x1 - 50, y0 + 104),
                   (255, 255, 255), 72, align="left", weight="heading",
                   min_size=HEADING_MIN_SIZE, kind="heading")
    # カルテの罫線
    for ly in range(y0 + 210, y1 - 40, 92):
        draw.line([x0 + 56, ly, x1 - 56, ly], fill=(203, 213, 225),
                  width=3)
    # 症状 → 処方薬 → スタンプ の順に出す（文字を一気に出さない）
    sym_alpha = _elem_alpha(scene, 0, 3)
    if sym_alpha > 0:
        sym_dy = _elem_slide(scene, 0, 3)
        draw_text_safe(draw, "症状",
                       (x0 + 56, y0 + 138 + sym_dy, x0 + 260, y0 + 206 + sym_dy),
                       _fade_color((239, 68, 68), sym_alpha), 60, align="left",
                       min_size=POINT_MIN_SIZE, kind="point")
        draw_text_safe(draw, str(scene.get("symptom") or ""),
                       (x0 + 56, y0 + 210 + sym_dy, x1 - 56, y0 + 330 + sym_dy),
                       _fade_color((17, 24, 39), sym_alpha), 62, align="left",
                       max_lines=2, min_size=POINT_MIN_SIZE, kind="point")
    # 処方薬（スタンプと重ならないよう右側を空ける）
    pre_alpha = _elem_alpha(scene, 1, 3)
    if pre_alpha > 0:
        pre_dy = _elem_slide(scene, 1, 3)
        draw_text_safe(draw, "処方薬（5分）",
                       (x0 + 56, y0 + 348 + pre_dy, x0 + 560, y0 + 416 + pre_dy),
                       _fade_color((37, 99, 235), pre_alpha), 60, align="left",
                       min_size=POINT_MIN_SIZE, kind="point")
        draw_text_safe(draw, str(scene.get("prescription") or ""),
                       (x0 + 56, y0 + 420 + pre_dy, x1 - 430, y1 - 36 + pre_dy),
                       _fade_color((17, 24, 39), pre_alpha), 62, align="left",
                       max_lines=3, min_size=POINT_MIN_SIZE, kind="point")
    # 赤い丸スタンプ「ハック完了！」（傾き付き、右下、最後に出る）
    pop = _elem_raw_alpha(scene, 2, 3)
    if pop > 0.3:
        sr = int(150 * pop)
        layer = Image.new("RGBA", (sr * 2 + 40, sr * 2 + 40), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer, "RGBA")
        c = sr + 20
        ld.ellipse([c - sr, c - sr, c + sr, c + sr],
                   outline=(220, 38, 38, 235), width=max(8, sr // 11))
        ld.ellipse([c - sr * 0.84, c - sr * 0.84, c + sr * 0.84,
                    c + sr * 0.84], outline=(220, 38, 38, 200),
                   width=max(3, sr // 30))
        f = get_font(max(28, int(sr * 0.42)), "black")
        for j, line in enumerate(("ハック", "完了！")):
            bbox = ld.textbbox((0, 0), line, font=f)
            ld.text((c - (bbox[2] - bbox[0]) / 2 - bbox[0],
                     c + (j - 0.5) * sr * 0.52 - (bbox[3] - bbox[1]) / 2
                     - bbox[1]), line, font=f, fill=(220, 38, 38, 235))
        layer = layer.rotate(12, resample=Image.BICUBIC, expand=False)
        img.alpha_composite(layer, (int(x1 - sr * 2 - 30),
                                    int(y1 - sr * 2 - 24)))

def draw_stick(draw, cx, top, h, pose="explain", prop="none", flip=False,
               ink=None, head=None, character=None):
    """棒人間を描く。cx=中心x, top=頭のてっぺん, h=全高。"""
    if pose not in POSES:
        pose = "explain"
    m = -1 if flip else 1
    ink = ink or INK
    head_fill = head or HEAD
    if character in ("dara", "hack") and globals().get("_UNIFIED_VIDEO", True):
        ink = _char_ink(character)  # 色・役割は完全固定（逆転禁止）
        head_fill = ink  # 単色塗りつぶし丸頭（シルエット）
    r = h * 0.19
    lw = max(15, int(h * 0.06))  # 極太マジック風ライン（従来の約2.5倍）
    _record_figure((cx - h * 0.45, top - h * 0.20, cx + h * 0.45, top + h),
                   "stick", character=character, ink=ink)
    head_cy = top + r
    body_top = top + 2 * r
    body_len = h * 0.30
    hip_y = body_top + body_len
    feet_y = top + h
    sh_y = body_top + h * 0.05
    arm = h * 0.30

    # 脚
    draw.line([cx, hip_y, cx - h * 0.13, feet_y], fill=ink, width=lw)
    draw.line([cx, hip_y, cx + h * 0.13, feet_y], fill=ink, width=lw)
    # 体
    draw.line([cx, body_top, cx, hip_y], fill=ink, width=lw)

    def hand(side, dx, dy):
        return (cx + m * side * dx, sh_y + dy)

    # 腕（ポーズ別）
    if pose in ("surprise", "shock"):
        draw.line([cx, sh_y, *hand(-1, arm * 0.62, -arm * 0.72)], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(1, arm * 0.62, -arm * 0.72)], fill=ink, width=lw)
    elif pose == "happy":
        draw.line([cx, sh_y, *hand(-1, arm * 0.5, -arm * 0.85)], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(1, arm * 0.5, -arm * 0.85)], fill=ink, width=lw)
    elif pose == "idea":
        draw.line([cx, sh_y, *hand(1, arm * 0.28, -arm * 0.95)], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(-1, arm * 0.55, arm * 0.55)], fill=ink, width=lw)
    elif pose == "point":
        draw.line([cx, sh_y, *hand(1, arm * 1.0, 0)], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(-1, arm * 0.55, arm * 0.55)], fill=ink, width=lw)
    elif pose == "question":
        ex, ey = hand(1, arm * 0.62, -arm * 0.45)
        draw.line([cx, sh_y, ex, ey], fill=ink, width=lw)
        draw.line([ex, ey, cx + m * r * 0.4, head_cy - r * 0.3], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(-1, arm * 0.55, arm * 0.55)], fill=ink, width=lw)
    elif pose == "think":
        ex, ey = hand(1, arm * 0.58, arm * 0.42)
        draw.line([cx, sh_y, ex, ey], fill=ink, width=lw)
        draw.line([ex, ey, cx + m * r * 0.38, head_cy + r * 0.72], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(-1, arm * 0.55, arm * 0.55)], fill=ink, width=lw)
    elif pose == "smug":
        draw.line([cx, sh_y + body_len * 0.25, cx + m * arm * 0.42,
                   sh_y + body_len * 0.62], fill=ink, width=lw)
        draw.line([cx, sh_y + body_len * 0.25, cx - m * arm * 0.42,
                   sh_y + body_len * 0.62], fill=ink, width=lw)
    elif pose == "troubled":
        draw.line([cx, sh_y, *hand(-1, arm * 0.42, arm * 0.78)], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(1, arm * 0.42, arm * 0.78)], fill=ink, width=lw)
    elif pose == "peek":  # 覗き込む: 片手を頬へ、体を乗り出す腕
        ex, ey = hand(1, arm * 0.52, -arm * 0.38)
        draw.line([cx, sh_y, ex, ey], fill=ink, width=lw)
        draw.line([ex, ey, cx + m * r * 0.95, head_cy + r * 0.25], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(-1, arm * 0.72, arm * 0.28)], fill=ink, width=lw)
    elif pose == "headache":  # 頭を抱える: 両手を頭の横へ
        draw.line([cx, sh_y, cx - m * r * 1.25, head_cy - r * 0.15], fill=ink, width=lw)
        draw.line([cx, sh_y, cx + m * r * 1.25, head_cy - r * 0.15], fill=ink, width=lw)
    elif pose == "shout":  # 指さして叫ぶ: 片腕を斜め前へ大きく
        draw.line([cx, sh_y, *hand(1, arm * 1.08, -arm * 0.38)], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(-1, arm * 0.5, arm * 0.62)], fill=ink, width=lw)
    else:  # explain / normal
        draw.line([cx, sh_y, *hand(-1, arm * 0.62, arm * 0.38)], fill=ink, width=lw)
        draw.line([cx, sh_y, *hand(1, arm * 0.62, arm * 0.38)], fill=ink, width=lw)

    # 頭
    draw.ellipse([cx - r, top, cx + r, top + 2 * r], fill=head_fill, outline=ink, width=lw)

    # 顔はシルエット＋小さい白丸の目のみ。感情はポーズ（腕・脚・首の
    # 角度）と記号で表す。白目・点瞳・Oの口・眉は廃止。
    _lum = 0.299 * head_fill[0] + 0.587 * head_fill[1] + 0.114 * head_fill[2]
    eye_col = (15, 23, 42) if _lum > 140 else (248, 250, 252)
    ex = r * 0.36
    ey = head_cy - r * 0.08
    er = max(3.0, r * 0.11)
    if pose == "happy":
        for sgn in (-1, 1):
            bx = cx + sgn * ex
            draw.arc([bx - er * 1.6, ey - er * 1.2, bx + er * 1.6,
                      ey + er * 1.6], start=180, end=360, fill=eye_col,
                     width=max(3, int(lw * 0.55)))
    elif pose in ("troubled", "headache", "smug", "sly"):
        for sgn in (-1, 1):  # 目を伏せた短い線
            bx = cx + sgn * ex
            draw.line([bx - er * 1.4, ey + er * 0.4, bx + er * 1.4,
                       ey + er * 0.4], fill=eye_col,
                      width=max(3, int(lw * 0.55)))
    else:
        rr = er * (1.5 if pose in ("surprise", "shock", "shout") else 1.0)
        for sgn in (-1, 1):
            bx = cx + sgn * ex + m * er * 0.5
            draw.ellipse([bx - rr, ey - rr, bx + rr, ey + rr], fill=eye_col)
    draw_character_marks(draw, cx, head_cy, r, character, eye_col,
                         face="happy" if pose == "happy" else None,
                         head_fill=head_fill)
    # 小道具
    if prop == "magnifier":
        gx, gy = cx + m * arm * 0.95, sh_y + arm * 0.30
        gr = h * 0.115
        draw.ellipse([gx - gr, gy - gr, gx + gr, gy + gr],
                     fill=(219, 234, 254), outline=ink, width=lw + 2)
        draw.line([gx + gr * 0.7, gy + gr * 0.7, gx + gr * 1.45, gy + gr * 1.45],
                  fill=ink, width=lw + 3)
    elif prop == "bulb":
        bx, by = cx, top - h * 0.115
        br = h * 0.072
        draw.ellipse([bx - br, by - br, bx + br, by + br], fill=GOLD, outline=ink,
                     width=max(4, lw - 1))
        for k in range(8):
            ang = 2 * math.pi * k / 8
            x1 = bx + (br + 6) * math.cos(ang)
            y1 = by + (br + 6) * math.sin(ang)
            x2 = bx + (br + h * 0.035) * math.cos(ang)
            y2 = by + (br + h * 0.035) * math.sin(ang)
            draw.line([x1, y1, x2, y2], fill=GOLD, width=max(4, lw - 1))
        draw.rectangle([bx - br * 0.45, by + br * 0.95, bx + br * 0.45,
                        by + br * 1.45], fill=SUBINK)
    elif prop in ("question_mark", "exclamation"):
        txt = "?" if prop == "question_mark" else "!"
        col = GOLD if prop == "question_mark" else RED
        f = get_font(int(h * 0.36), "black")
        draw.text((cx + r + h * 0.03, top - h * 0.06), txt, font=f, fill=col,
                  stroke_width=max(2, int(h * 0.008)), stroke_fill=WHITE)
    elif prop == "sweat":
        sx, sy = cx + r * 0.95, top + r * 0.25
        sr = h * 0.045
        draw.polygon([(sx, sy - sr * 1.5), (sx - sr * 0.8, sy + sr * 0.4),
                      (sx + sr * 0.8, sy + sr * 0.4)], fill=(96, 165, 250))
        draw.ellipse([sx - sr * 0.8, sy, sx + sr * 0.8, sy + sr * 1.4],
                     fill=(96, 165, 250))
    elif prop == "heart":
        hx, hy = cx + r * 1.15, top + r * 0.1
        hr = h * 0.075
        draw.ellipse([hx - hr, hy - hr * 0.4, hx, hy + hr * 0.6], fill=(239, 68, 68))
        draw.ellipse([hx, hy - hr * 0.4, hx + hr, hy + hr * 0.6], fill=(239, 68, 68))
        draw.polygon([(hx - hr * 0.92, hy + hr * 0.3), (hx + hr * 0.92, hy + hr * 0.3),
                      (hx, hy + hr * 1.5)], fill=(239, 68, 68))
    elif prop == "scale":  # 心の天秤
        sx, sy = cx + m * arm * 0.95, sh_y + arm * 0.30
        sw = h * 0.16
        draw.line([sx, sy - sw * 0.7, sx, sy + sw * 0.7], fill=ink, width=lw)
        draw.line([sx - sw, sy - sw * 0.7, sx + sw, sy - sw * 0.55], fill=ink, width=lw)
        for sgn, dy in ((-1, 0), (1, sw * 0.15)):
            px = sx + sgn * sw
            py = sy - sw * 0.7 + (dy if sgn > 0 else 0)
            draw.line([px, py, px - sw * 0.32, py + sw * 0.5], fill=ink, width=max(3, lw - 2))
            draw.line([px, py, px + sw * 0.32, py + sw * 0.5], fill=ink, width=max(3, lw - 2))
            draw.arc([px - sw * 0.34, py + sw * 0.28, px + sw * 0.34,
                      py + sw * 0.72], start=0, end=180, fill=GOLD,
                     width=max(3, lw - 1))
    elif prop == "brain":
        draw_brain_icon(draw, cx + r * 1.25, top + r * 0.35, h * 0.085)


def _reveal(scene, total, default=None):
    try:
        r = int(scene.get("reveal") or (default if default is not None else total))
    except (TypeError, ValueError):
        r = total
    return max(1, min(r, total)) if total > 0 else 0


# ---------------------------------------------------------------- 文字の順番表示
# 図解内の文字要素を一気に全部出さず、話題ブロック（15〜25秒）の進行に
# 連動して読み順（上→下・左→右・ステップ順）に1つずつ出す。
# render_scene_frame が scene に _reveal_t（ブロック開始からの秒数）と
# _reveal_dur（ブロック全体の秒数）を入れる。静止画（render_slide）では
# _reveal_progress=1.0 が入り全要素表示になる。
def _reveal_progress(scene):
    """話題ブロック内の進行割合 0〜1。情報がなければ全表示（1.0）。"""
    p = scene.get("_reveal_progress")
    if p is not None:
        return max(0.0, min(1.0, float(p)))
    t = scene.get("_reveal_t")
    dur = scene.get("_reveal_dur")
    if t is None or not dur:
        return 1.0
    return max(0.0, min(1.0, float(t) / float(dur)))


def _elem_raw_alpha(scene, index, total):
    """要素 index（全 total 個）の出現フェード 0〜1。

    出現開始はブロック進行の 0.85*index/total 地点に等間隔で置く。
    ブロック4シーン・要素4個なら各シーンの頭で1個ずつ増え、
    最後の要素もブロック終盤までには出そろって読み切れる。
    """
    if total <= 1:
        start = 0.0
    else:
        start = 0.85 * index / total
    dur = float(scene.get("_reveal_dur") or 5.0)
    fade = max(0.35 / max(dur, 0.1), 0.02)  # 約0.35秒でフェードイン
    p = (_reveal_progress(scene) - start) / fade
    return _ease_out(p) if "_ease_out" in globals() else max(0.0, min(1.0, p))


def _elem_alpha(scene, index, total):
    """描画用アルファ。次の要素が出てきたら既出要素は少し落とす
    （視線が最新の要素へ誘導される。消えはしない）。"""
    raw = _elem_raw_alpha(scene, index, total)
    if raw <= 0:
        return 0.0
    if index + 1 < total:
        nxt = _elem_raw_alpha(scene, index + 1, total)
        return raw * (1.0 - 0.42 * nxt)
    return raw


def _elem_shown(scene, total):
    """今出ている要素数（台本側 reveal 指定があれば上限として尊重）。"""
    cap = _reveal(scene, total)
    shown = sum(1 for i in range(total)
                if _elem_raw_alpha(scene, i, total) > 0)
    return max(0, min(shown, cap))


def _elem_latest(scene, total):
    """最後に出た要素の index（ハイライト対象）。無ければ -1。"""
    return _elem_shown(scene, total) - 1


def _fade_color(color, alpha):
    """色にアルファを掛けた RGBA を返す（RGBAモード描画でブレンド）。"""
    if color is None:
        return None
    a = max(0.0, min(1.0, float(alpha)))
    if len(color) == 4:
        return (color[0], color[1], color[2], int(color[3] * a))
    return (color[0], color[1], color[2], int(255 * a))


def _elem_slide(scene, index, total, dist=18):
    """出現時のわずかなスライド量（px）。出そろうと0になる。"""
    raw = _elem_raw_alpha(scene, index, total)
    return int((1.0 - raw) * dist)


# ---------------------------------------------------------------- アニメーション
# 関節のある棒人間をフレーム単位で動かすエンジン＋背景装飾＋1行字幕。
ACTIONS = ["walk", "run", "sit_think", "phone", "point", "celebrate",
           "tired", "write", "read", "question", "surprise", "idle", "nod"]

_ACTION_KEYWORDS = [
    ("phone", ["スマホ", "通知", "SNS", "画面を見", "スクロール", "LINE"]),
    ("run", ["走る", "走っ", "急い", "駆け", "全力疾走"]),
    ("walk", ["歩く", "歩い", "進む", "向かう", "通勤", "通学", "帰り道", "行き"]),
    ("write", ["書く", "書い", "メモ", "記録", "書き殴", "ノートに", "手帳"]),
    ("read", ["読む", "読ん", "勉強", "参考書", "本を", "暗記"]),
    ("tired", ["疲れ", "眠い", "眠く", "だる", "しんど", "消耗", "やる気が出ない",
               "動けない", "寝不足", "ぐったり"]),
    ("celebrate", ["嬉し", "成功", "達成", "やった", "ご褒美", "ケーキ",
                   "勝ち", "合格", "喜び", "夢中"]),
    ("surprise", ["驚き", "衝撃", "まさか", "実は", "逆効果", "倍増", "半分以下"]),
    ("question", ["なぜ", "どうして", "疑問", "不思議", "？", "わからない"]),
    ("sit_think", ["考え", "悩", "迷", "思い込", "錯覚", "脳", "心理", "実験"]),
    ("point", ["注目", "ここ", "ポイント", "重要", "核心", "対策", "方法"]),
]
_POSE_TO_ACTION = {
    "question": "question", "surprise": "surprise", "shock": "surprise",
    "idea": "point", "happy": "celebrate", "troubled": "tired",
    "headache": "tired", "think": "sit_think", "point": "point",
    "shout": "point", "peek": "question", "smug": "point", "sly": "point",
    "explain": "idle",
}
_POSE_TO_FACE = {
    "question": "question", "surprise": "surprise", "shock": "surprise",
    "idea": "happy", "happy": "happy", "troubled": "troubled",
    "headache": "troubled", "think": "think", "point": "normal",
    "shout": "surprise", "peek": "question", "smug": "smug",
    "sly": "smug", "explain": "normal",
}


def infer_action(scene):
    """シーンの action を決める。action 指定がなければキーワード→pose→種別。"""
    a = str(scene.get("action") or "").lower()
    _neg = any(w in str(scene.get("display_text") or "")
               for w in _STRONG_NEGATIVE)
    if a in ACTIONS and not (_neg and a == "celebrate"):
        return a
    if _neg:
        return "tired"
    text = " ".join([str(scene.get("heading") or ""),
                     str(scene.get("display_text") or ""),
                     str(scene.get("emphasis") or ""),
                     str(scene.get("visual_title") or ""),
                     " ".join(str(p) for p in (scene.get("points") or []))])
    for act, words in _ACTION_KEYWORDS:
        if any(w in text for w in words):
            return act
    pose = str(scene.get("pose") or "")
    if pose in _POSE_TO_ACTION:
        return _POSE_TO_ACTION[pose]
    vtype = str(scene.get("visual_type") or "").lower()
    if vtype in ("ab_comparison", "animated_chart", "isometric_3d",
                 "crowd_sim", "dynamic_chart"):
        return "point"
    if vtype in ("timeline_ba", "camera_pan"):
        return "walk"
    return "idle"


def _ease_out(p):
    p = max(0.0, min(1.0, p))
    return 1 - (1 - p) ** 3


def _seg(draw, p1, p2, p3, fill, width):
    draw.line([p1, p2], fill=fill, width=width)
    draw.line([p2, p3], fill=fill, width=width)
    r = width / 2
    for p in (p1, p2, p3):
        draw.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=fill)


def _draw_face(draw, cx, cy, r, face, ink, t, look_dx=0, look_dy=0,
               speaking=True):
    """シルエット頭の顔: 小さい白丸の目のみ（ink=白系を受け取る）。

    白目・点瞳・口・眉・怒りマーク・放射線は廃止。感情はポーズと
    記号（汗・電球・！）で表現する。話者判別は微拡大＋吹き出し＋
    ジェスチャーで行う（口パクは使わない）。
    """
    ex, ey, er = r * 0.36, cy - r * 0.08 + look_dy, max(3.5, r * 0.11)
    blink = (t % 3.4) < 0.12 and face in ("normal", "think", "question")
    for sgn in (-1, 1):
        bx = cx + sgn * ex + look_dx
        if blink or face in ("smug", "troubled", "tired"):
            draw.line([bx - er * 1.4, ey + er * 0.3, bx + er * 1.4,
                       ey + er * 0.3], fill=ink,
                      width=max(3, int(r * 0.09)))
        elif face == "happy":
            draw.arc([bx - er * 1.6, ey - er * 1.2, bx + er * 1.6,
                      ey + er * 1.6], start=180, end=360, fill=ink,
                     width=max(3, int(r * 0.09)))
        else:
            rr = er * (1.5 if face == "surprise" else 1.0)
            draw.ellipse([bx - rr, ey - rr, bx + rr, ey + rr], fill=ink)


def draw_stick_anim(draw, cx, ground, h, action, t, flip=1, ink=None,
                    head=None, face=None, character=None, speaking=False,
                    zzz_top_limit=None, listener_marks=True,
                    sweat_scale=1.0):
    """関節のある棒人間を action に合わせてアニメーション描画する。

    cx=中心x, ground=地面y, h=全高, t=シーン開始からの秒数。
    """
    ink = ink or INK
    head_fill = head or HEAD
    if character in ("dara", "hack") and globals().get("_UNIFIED_VIDEO", True):
        ink = _char_ink(character)  # 色・役割は完全固定（逆転禁止）
        head_fill = ink  # 単色塗りつぶし丸頭（シルエット）
    if speaking:
        h = h * 1.045  # 話者だけ微拡大（地面固定）して発話者を判別しやすく
    m = 1 if flip >= 0 else -1
    if action not in ACTIONS:
        action = "idle"
    lw = max(9, int(h * 0.042))  # スマートなベクター風ライン
    r = h * 0.185
    sitting = action in ("sit_think", "write")
    jump = 0.0
    bob = 0.0
    lean = 0.0
    head_tilt = 0.0
    look_dx = look_dy = 0.0
    if face is None:
        face = {"walk": "normal", "run": "normal", "sit_think": "think",
                "phone": "normal", "point": "normal", "celebrate": "happy",
                "tired": "tired", "write": "think", "read": "normal",
                "question": "question", "surprise": "surprise",
                "idle": "normal", "nod": "normal"}[action]

    # --- 体の上下・傾き ---
    if action == "walk":
        bob = -abs(math.sin(t * math.pi * 2 * 1.05)) * h * 0.018
        lean = h * 0.02
    elif action == "run":
        bob = -abs(math.sin(t * math.pi * 2 * 1.7)) * h * 0.035
        lean = h * 0.07
        face = "normal"
    elif action == "celebrate":
        jump = abs(math.sin(t * math.pi * 1.5)) * h * 0.11
    elif action == "surprise":
        jump = math.exp(-t * 3.2) * abs(math.sin(min(t, 0.5) * math.pi * 2)) * h * 0.09
        cx += math.sin(t * 40) * h * 0.004 * math.exp(-t * 1.2)
    elif action == "tired":
        bob = math.sin(t * 1.6) * h * 0.012
        lean = h * 0.055
        head_tilt = h * 0.03
        look_dy = r * 0.25
    elif action in ("phone", "read", "write"):
        bob = math.sin(t * 2.0) * h * 0.006
        head_tilt = h * 0.035
        look_dy = r * 0.3
    elif action == "question":
        head_tilt = math.sin(t * 2.2) * h * 0.02
    elif action == "point":
        bob = -abs(math.sin(t * math.pi * 2 * 0.9)) * h * 0.014
        lean = h * 0.025
    elif action == "nod":  # 聞き役のうなずき
        bob = abs(math.sin(t * math.pi * 1.6)) * h * 0.016
        head_tilt = abs(math.sin(t * math.pi * 1.6)) * h * 0.018
    else:  # idle / sit_think
        bob = math.sin(t * 2.4) * h * 0.008

    if character == "dara" and face != "happy":
        lean += h * 0.045  # 猫背
        head_tilt += h * 0.025
    # 占有範囲を記録（テキストゾーンとの重なり検証用）。
    # 本体＋腕は概ね cx±0.42h / ground-1.20h〜ground に収まる。
    fx0, fx1 = cx - h * 0.42, cx + h * 0.42
    fy0 = ground - h * (1.34 if character == "hack" else 1.20)
    if action == "write":  # 机が前方へ伸びる
        if m > 0:
            fx1 = cx + h * 0.62
        else:
            fx0 = cx - h * 0.62
    elif action in ("sit_think", "question", "surprise"):
        # 思考バブル / ？！ グリフが頭の前方上へ伸びる
        fy0 = ground - h * 1.34
        if m > 0:
            fx1 = cx + h * 0.60
        else:
            fx0 = cx - h * 0.60
    _record_figure((fx0, fy0, fx1, ground + 8), "stick",
                   character=character, ink=ink)

    hip_y = ground - (h * 0.30 if sitting else h * 0.42) + bob - jump
    sh_y = hip_y - h * 0.26
    sh_x = cx + m * lean
    head_cx = sh_x + m * head_tilt
    head_cy = sh_y - r * 1.02
    hip = (cx, hip_y)
    shoulder = (sh_x, sh_y)
    # 話者判別は微拡大＋口パク＋吹き出しで行う（黄色ハロー・集中線は廃止）

    if listener_marks and not speaking and character in ("dara", "hack"):
        # 聞き手リアクション: ダラけ君=汗、ハック博士=うなずき線
        if character == "dara":
            sy = head_cy - r * 0.55 + ((t * 0.7) % 1.0) * h * 0.14
            sx = head_cx - m * r * 1.18
            sr = h * 0.038 * sweat_scale
            draw.polygon([(sx, sy - sr * 1.6), (sx - sr * 0.8, sy + sr * 0.4),
                          (sx + sr * 0.8, sy + sr * 0.4)],
                         fill=(96, 165, 250, 220))
            draw.ellipse([sx - sr * 0.8, sy, sx + sr * 0.8, sy + sr * 1.4],
                         fill=(96, 165, 250, 220))
        else:
            for k in range(3):
                ang = math.radians(-50 + k * 28)
                rr2 = r * (1.28 + 0.05 * math.sin(t * 5.0 + k))
                draw.arc([head_cx + m * r * 0.55 - rr2 * 0.5,
                          head_cy - r * 0.75 - rr2 * 0.5,
                          head_cx + m * r * 0.55 + rr2 * 0.5,
                          head_cy - r * 0.75 + rr2 * 0.5],
                         start=math.degrees(ang) - 14,
                         end=math.degrees(ang) + 14,
                         fill=(100, 116, 139, 200),
                         width=max(3, int(h * 0.010)))

    # --- 地面・影・速度線などの背景要素 ---
    ground_col = tuple(int(c + (255 - c) * 0.45) for c in SUBINK)
    draw.line([cx - h * 0.62, ground + 4, cx + h * 0.62, ground + 4],
              fill=ground_col, width=max(3, lw - 3))
    shadow_w = h * 0.21 * (1 - jump / max(h, 1) * 1.6)
    draw.ellipse([cx - shadow_w, ground - h * 0.009, cx + shadow_w,
                  ground + h * 0.009], fill=ground_col)
    if action in ("walk", "run"):
        speed = h * (0.55 if action == "walk" else 1.15)
        spacing = h * 0.34
        off = (t * speed) % spacing
        for k in range(-2, 3):
            gx = cx - h * 0.62 + k * spacing - off + spacing
            if cx - h * 0.62 < gx < cx + h * 0.62:
                draw.line([gx, ground + h * 0.035, gx + h * 0.13, ground + h * 0.035],
                          fill=ground_col, width=max(3, lw - 3))
    if action == "run":
        for k in range(4):
            yy = ground - h * (0.25 + k * 0.17)
            xx = cx - m * h * (0.34 + 0.1 * math.sin(t * 9 + k * 1.7))
            draw.line([xx, yy, xx - m * h * 0.22, yy], fill=SUBINK,
                      width=max(3, lw - 2))

    # --- 脚 ---
    def leg(foot, knee_fwd):
        knee = ((hip[0] + foot[0]) / 2 + m * knee_fwd,
                (hip[1] + foot[1]) / 2)
        _seg(draw, hip, knee, foot, ink, lw)

    if sitting:
        for s, dz in ((1, 0), (-1, -h * 0.015)):
            knee = (cx + m * h * 0.24, hip_y + dz)
            foot = (cx + m * h * 0.24, ground)
            _seg(draw, hip, knee, foot, ink, lw)
        # 椅子
        seat_y = hip_y + h * 0.02
        draw.line([cx - m * h * 0.20, seat_y, cx + m * h * 0.26, seat_y],
                  fill=SUBINK, width=lw)
        draw.line([cx - m * h * 0.18, seat_y, cx - m * h * 0.18, ground],
                  fill=SUBINK, width=lw - 1)
        draw.line([cx - m * h * 0.18, seat_y, cx - m * h * 0.18, seat_y - h * 0.34],
                  fill=SUBINK, width=lw - 1)
    elif action in ("walk", "run"):
        freq = 1.05 if action == "walk" else 1.7
        amp = h * (0.17 if action == "walk" else 0.26)
        lift = h * (0.055 if action == "walk" else 0.13)
        for phase in (0, math.pi):
            ph = t * math.pi * 2 * freq + phase
            foot = (cx + m * math.sin(ph) * amp,
                    ground - jump - max(0.0, math.cos(ph)) * lift)
            leg(foot, h * 0.05)
    elif action == "celebrate":
        spread = h * (0.13 + 0.05 * math.sin(t * math.pi * 3))
        leg((cx - spread, ground - jump), h * 0.03)
        leg((cx + spread, ground - jump), h * 0.03)
    elif action == "tired":
        leg((cx - h * 0.10, ground), h * 0.02)
        leg((cx + h * 0.15, ground), h * 0.04)
    else:
        sway = math.sin(t * 2.0) * h * 0.008
        leg((cx - h * 0.13 + sway, ground - jump), h * 0.025)
        leg((cx + h * 0.13 - sway, ground - jump), h * 0.025)

    # --- 胴体 ---
    draw.line([hip, shoulder], fill=ink, width=lw)
    for p in (hip, shoulder):
        draw.ellipse([p[0] - lw / 2, p[1] - lw / 2, p[0] + lw / 2, p[1] + lw / 2],
                     fill=ink)

    # --- 腕（アクション別）。hand/elbow を決めて描く ---
    arm = h * 0.30

    def arm_to(side, hand, elbow_bend=h * 0.05):
        elbow = ((shoulder[0] + hand[0]) / 2 + side * elbow_bend,
                 (shoulder[1] + hand[1]) / 2 + h * 0.03)
        _seg(draw, shoulder, elbow, hand, ink, lw)
        return hand

    extra = None  # 小道具の描画を頭の後に回すための情報
    if action in ("walk", "run"):
        freq = 1.05 if action == "walk" else 1.7
        amp = h * (0.15 if action == "walk" else 0.22)
        for side, phase in ((1, math.pi), (-1, 0)):
            ph = t * math.pi * 2 * freq + phase
            hand = (sh_x + m * math.sin(ph) * amp,
                    sh_y + arm * (0.78 if action == "walk" else 0.55)
                    + math.cos(ph) * h * 0.03)
            arm_to(side, hand, h * 0.04)
    elif action == "celebrate":
        wave = math.sin(t * math.pi * 3) * h * 0.05
        arm_to(1, (sh_x + m * arm * 0.98, sh_y - arm * 0.88 + wave), h * 0.02)
        arm_to(-1, (sh_x - m * arm * 0.98, sh_y - arm * 0.88 - wave), h * 0.02)
        extra = "confetti"
    elif action == "surprise":
        shake = math.sin(t * 30) * h * 0.01 * math.exp(-t * 0.8)
        arm_to(1, (sh_x + m * arm * 0.78 + shake, sh_y - arm * 0.8), h * 0.02)
        arm_to(-1, (sh_x - m * arm * 0.78 - shake, sh_y - arm * 0.8), h * 0.02)
    elif action == "point":
        bounce = math.sin(t * math.pi * 2 * 0.9) * h * 0.02
        hand = arm_to(1, (sh_x + m * arm * 1.02, sh_y - arm * 0.18 + bounce),
                      h * 0.01)
        arm_to(-1, (cx - m * h * 0.16, hip_y - h * 0.02), -h * 0.09)
    elif action == "phone":
        tap = abs(math.sin(t * 6.0)) * h * 0.012
        hx, hy = sh_x + m * h * 0.17, sh_y + h * 0.20
        arm_to(1, (hx + m * h * 0.045, hy + h * 0.05 - tap), h * 0.07)
        arm_to(-1, (hx - m * h * 0.045, hy + h * 0.05), -h * 0.07)
        extra = ("phone", (hx, hy))
    elif action == "read":
        hx, hy = sh_x + m * h * 0.10, sh_y + h * 0.20
        arm_to(1, (hx + m * h * 0.16, hy + h * 0.07), h * 0.06)
        arm_to(-1, (hx - m * h * 0.16, hy + h * 0.07), -h * 0.06)
        extra = ("book", (hx, hy))
    elif action == "write":
        scribble = (math.sin(t * 11) * h * 0.016, math.cos(t * 13) * h * 0.008)
        hx = cx + m * h * 0.34 + scribble[0]
        hy = hip_y - h * 0.045 + scribble[1]
        arm_to(1, (hx, hy), h * 0.05)
        arm_to(-1, (cx + m * h * 0.22, hip_y - h * 0.04), -h * 0.05)
        extra = ("desk", (hx, hy))
    elif action == "sit_think":
        arm_to(1, (head_cx + m * r * 0.35, head_cy + r * 0.85), h * 0.10)
        arm_to(-1, (cx + m * h * 0.10, hip_y - h * 0.03), -h * 0.06)
        extra = "thought"
    elif action == "question":
        scratch = math.sin(t * 9.0) * h * 0.018
        arm_to(1, (head_cx + m * r * 0.75 + scratch, head_cy - r * 0.55), h * 0.09)
        arm_to(-1, (cx - m * h * 0.05, hip_y - h * 0.06), -h * 0.10)
        extra = "question_mark"
    elif action == "tired":
        if face == "troubled":  # 頭を抱えるポーズで感情を表す
            arm_to(1, (head_cx + r * 1.05, head_cy - r * 0.25), h * 0.06)
            arm_to(-1, (head_cx - r * 1.05, head_cy - r * 0.25), -h * 0.06)
        else:  # うなだれて腕を下ろす
            sway = math.sin(t * 1.6) * h * 0.02
            arm_to(1, (sh_x + m * arm * 0.50 + sway, sh_y + arm * 0.95),
                   h * 0.02)
            arm_to(-1, (sh_x - m * arm * 0.50 + sway, sh_y + arm * 0.95),
                   h * 0.02)
        extra = "zzz"
    elif action == "nod":  # 聞き役は腕を下げてうなずく
        arm_to(1, (sh_x + m * arm * 0.42, sh_y + arm * 0.82), h * 0.04)
        arm_to(-1, (sh_x - m * arm * 0.42, sh_y + arm * 0.82), h * 0.04)
    else:  # idle: 説明ジェスチャー（腕が交互に動く）
        g = math.sin(t * 3.4)
        arm_to(1, (sh_x + m * arm * 0.66, sh_y + arm * (0.30 - 0.28 * max(g, 0))),
               h * 0.05)
        arm_to(-1, (sh_x - m * arm * 0.66, sh_y + arm * (0.30 - 0.28 * max(-g, 0))),
               h * 0.05)

    # --- 頭（単色塗りつぶしシルエット＋小さい白丸の目） ---
    draw.ellipse([head_cx - r, head_cy - r, head_cx + r, head_cy + r],
                 fill=head_fill)
    _lum = 0.299 * head_fill[0] + 0.587 * head_fill[1] + 0.114 * head_fill[2]
    face_ink = (15, 23, 42) if _lum > 140 else (248, 250, 252)
    _draw_face(draw, head_cx, head_cy, r, face, face_ink, t,
               look_dx=m * r * 0.08, look_dy=look_dy, speaking=speaking)
    draw_character_marks(draw, head_cx, head_cy, r, character, face_ink,
                         t=t, face=face, head_fill=head_fill,
                         sweat_scale=sweat_scale)
    # 話者判別: 微拡大（speaking時にh×1.045）＋吹き出し＋ジェスチャー。
    # 口は描かない。

    # --- 小道具・エフェクト ---
    if extra == "confetti":
        cols = [BLUE, (148, 163, 184), RED, (96, 165, 250)]
        for k in range(26):
            seed = k * 137.5
            px = cx + math.sin(seed) * h * 0.62
            py = ground - h * 1.12 + ((t * h * 0.34 + seed * 7) % (h * 1.05))
            ang = t * 3 + seed
            dx, dy = math.cos(ang) * h * 0.022, math.sin(ang) * h * 0.022
            draw.line([px - dx, py - dy, px + dx, py + dy],
                      fill=cols[k % len(cols)], width=max(3, lw - 2))
    elif extra == "exclaim":
        pop = _ease_out(min(t / 0.35, 1.0))
        f = get_font(max(12, int(h * 0.34 * pop)), "num")
        draw.text((head_cx + r + h * 0.04, head_cy - r - h * 0.16), "!",
                  font=f, fill=RED)
    elif extra == "question_mark":
        f = get_font(int(h * 0.40), "black")
        bob_q = math.sin(t * 3.0) * h * 0.02
        draw.text((head_cx + r + h * 0.05, head_cy - r - h * 0.14 + bob_q), "?",
                  font=f, fill=GOLD, stroke_width=max(2, int(h * 0.008)),
                  stroke_fill=(255, 255, 255))
    elif extra == "thought":
        for k in range(3):
            p = ((t * 0.45 + k / 3) % 1.0)
            bx = head_cx + m * (r + h * 0.10 + p * h * 0.16)
            by = head_cy - r - p * h * 0.20
            br = h * (0.025 + p * 0.055)
            draw.ellipse([bx - br, by - br, bx + br, by + br],
                         fill=(255, 255, 255), outline=SUBINK, width=3)
        bx = head_cx + m * (r + h * 0.26)
        by = head_cy - r - h * 0.24
        draw.ellipse([bx - h * 0.13, by - h * 0.10, bx + h * 0.13, by + h * 0.10],
                     fill=(255, 255, 255), outline=SUBINK, width=4)
        draw_brain_icon(draw, bx, by, h * 0.09)
    elif extra == "zzz":
        for k in range(3):
            p = ((t * 0.35 + k / 3) % 1.0)
            f = get_font(int(h * (0.09 + p * 0.08)), "black")
            _zy = head_cy - r - p * h * 0.24
            if zzz_top_limit is not None:
                # 見出し帯（VS画面 y208〜300）と被らないよう下限で止める
                _zy = max(_zy, zzz_top_limit)
            draw.text((head_cx + r + p * h * 0.16, _zy),
                      "Z", font=f, fill=SUBINK)
        # 汗
        sy = head_cy - r * 0.4 + ((t * 0.8) % 1.0) * h * 0.16
        sx = head_cx - r * 1.05
        sr = h * 0.05 * sweat_scale
        draw.polygon([(sx, sy - sr * 1.5), (sx - sr * 0.8, sy + sr * 0.4),
                      (sx + sr * 0.8, sy + sr * 0.4)], fill=(96, 165, 250))
        draw.ellipse([sx - sr * 0.8, sy, sx + sr * 0.8, sy + sr * 1.4],
                     fill=(96, 165, 250))
    elif isinstance(extra, tuple) and extra[0] == "sparkle":
        hx, hy = extra[1]
        for k in range(4):
            ang = t * 2.4 + k * math.pi / 2
            px, py = hx + m * h * 0.07 + math.cos(ang) * h * 0.045, \
                hy + math.sin(ang) * h * 0.045
            s = h * 0.015
            draw.line([px - s, py, px + s, py], fill=BLUE, width=max(3, lw // 3))
            draw.line([px, py - s, px, py + s], fill=BLUE, width=max(3, lw // 3))
    elif isinstance(extra, tuple) and extra[0] == "phone":
        hx, hy = extra[1]
        pw, ph = h * 0.165, h * 0.31
        draw.rounded_rectangle([hx - pw / 2, hy - ph / 2, hx + pw / 2, hy + ph / 2],
                               radius=int(h * 0.02), fill=(15, 23, 42),
                               outline=ink, width=max(3, lw - 2))
        draw.rounded_rectangle([hx - pw / 2 + 5, hy - ph / 2 + 8,
                                hx + pw / 2 - 5, hy + ph / 2 - 8],
                               radius=int(h * 0.014), fill=(219, 234, 254))
        for k in range(3):
            ly = hy - ph * 0.30 + k * ph * 0.24
            draw.line([hx - pw * 0.32, ly, hx + pw * 0.32, ly],
                      fill=(147, 197, 253), width=max(3, lw - 3))
        if (t % 2.2) < 1.4:  # 通知ドット
            dr = h * 0.028 * (1 + 0.25 * math.sin(t * 10))
            draw.ellipse([hx + pw / 2 - dr, hy - ph / 2 - dr,
                          hx + pw / 2 + dr, hy - ph / 2 + dr], fill=RED)
    elif isinstance(extra, tuple) and extra[0] == "book":
        hx, hy = extra[1]
        bw, bh = h * 0.27, h * 0.20
        draw.polygon([(hx, hy - bh * 0.7), (hx - bw, hy - bh), (hx - bw, hy + bh * 0.6),
                      (hx, hy + bh * 0.9)], fill=(255, 255, 255), outline=ink)
        draw.polygon([(hx, hy - bh * 0.7), (hx + bw, hy - bh), (hx + bw, hy + bh * 0.6),
                      (hx, hy + bh * 0.9)], fill=(241, 245, 249), outline=ink)
        draw.line([hx, hy - bh * 0.7, hx, hy + bh * 0.9], fill=ink, width=max(3, lw - 2))
        for k in range(3):
            ly = hy - bh * 0.45 + k * bh * 0.42
            draw.line([hx - bw * 0.82, ly, hx - bw * 0.16, ly + bh * 0.12],
                      fill=SUBINK, width=max(2, lw - 4))
            draw.line([hx + bw * 0.16, ly + bh * 0.12, hx + bw * 0.82, ly],
                      fill=SUBINK, width=max(2, lw - 4))
        flip_p = (t % 2.6) / 2.6  # ページめくり
        if flip_p > 0.82:
            a = (flip_p - 0.82) / 0.18 * math.pi
            px = hx + math.cos(a) * bw
            draw.polygon([(hx, hy - bh * 0.7), (px, hy - bh * 0.95),
                          (px, hy + bh * 0.65), (hx, hy + bh * 0.9)],
                         fill=(254, 249, 195), outline=ink)
    elif isinstance(extra, tuple) and extra[0] == "desk":
        desk_y = hip_y - h * 0.015
        dx0, dx1 = cx + m * h * 0.06, cx + m * h * 0.58
        if dx0 > dx1:
            dx0, dx1 = dx1, dx0
        draw.rectangle([dx0, desk_y, dx1, desk_y + h * 0.035], fill=SUBINK)
        draw.line([dx1 - m * h * 0.03, desk_y, dx1 - m * h * 0.03, ground],
                  fill=SUBINK, width=lw - 1)
        # 紙と書き進む行
        px0, py0 = cx + m * h * 0.20, desk_y - h * 0.012
        pw = h * 0.26
        draw.rectangle([min(px0, px0 + m * pw), py0 - h * 0.008,
                        max(px0, px0 + m * pw), py0 + h * 0.01],
                       fill=(255, 255, 255), outline=SUBINK, width=2)
        prog = (t % 4.0) / 4.0
        draw.line([px0, py0, px0 + m * pw * prog, py0], fill=BLUE,
                  width=max(3, lw - 3))
        hx, hy = extra[1]  # 鉛筆
        draw.line([hx, hy, hx + m * h * 0.045, hy - h * 0.075], fill=GOLD,
                  width=max(4, lw - 1))


# ---------------------------------------------------------------- 背景装飾
def _decor_shapes(seed):
    rnd = random.Random(seed * 7919 + 13)
    shapes = []
    for _ in range(14):
        shapes.append((rnd.random(), rnd.random(), rnd.choice(
            ["circle", "plus", "dot", "ring", "tri"]),
            rnd.uniform(9, 30), rnd.uniform(6, 18), rnd.random() * 6.28))
    return shapes


def draw_bg_decorations(draw, t, seed):
    """装飾図形は廃止（統一パレット）。互換のため何も描かない。"""
    return


BG_PATTERNS = ["grid"]


def draw_bg_pattern(draw, block_id, intro_phase=0):
    """ごく薄いグレー方眼グリッド #E2E8F0（不透明度0.5程度）のみ。

    三角スポット・斜めストライプ・水玉等の派手な幾何学背景は廃止。
    ダーク反転時は淡色グリッドに切り替える。
    """
    dark = sum(BG_TOP) < 330
    col = (248, 250, 252, 26) if dark else (226, 232, 240, 128)
    step = 80
    for x in range(0, WIDTH + 1, step):
        draw.line([x, 0, x, HEIGHT], fill=col, width=2)
    for y in range(0, HEIGHT + 1, step):
        draw.line([0, y, WIDTH, y], fill=col, width=2)


# ---------------------------------------------------------------- 1行字幕
def fit_one_line(draw, text, max_w, base_size=SUBTITLE_BASE_SIZE, min_size=20):
    """1行に収まる最大フォントを返す（折り返しなし・はみ出しなし保証）。"""
    text = str(text or "").replace("\n", "").strip()
    size = base_size
    while size > min_size:
        font = get_font(size, "round")
        if text_w(draw, text, font) + max(8, size // 4) <= max_w:
            return font, size
        size -= 2
    font = get_font(min_size, "round")
    while text_w(draw, text, font) > max_w and min_size > 10:
        min_size -= 2
        font = get_font(min_size, "round")
    return font, min_size


def draw_subtitle(draw, text):
    """角丸半透明ダークネイビー座布団＋縁取りなし白文字の1行字幕。

    Zen Maru Gothic Bold。白背景・ダーク背景のどちらでも視認できる。
    下部セーフゾーン内に収め、1行・自動縮小は維持する。
    """
    text = str(text or "").replace("\n", "").strip()
    if not text:
        return
    pad_x, pad_y = 38, 15
    font, size = fit_one_line(draw, text, SUBTITLE_MAX_W - pad_x * 2)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    bar_w, bar_h = tw + pad_x * 2, th + pad_y * 2
    bar_x0 = (WIDTH - bar_w) / 2
    bar_y1 = HEIGHT - 52
    bar_y0 = bar_y1 - bar_h
    draw.rounded_rectangle([bar_x0, bar_y0, bar_x0 + bar_w, bar_y1],
                           radius=bar_h // 2, fill=(15, 23, 42, 217))
    x = (WIDTH - tw) / 2 - bbox[0]
    y = bar_y0 + pad_y - bbox[1]
    draw.text((x, y), text, font=font, fill=(255, 255, 255))
    # 字幕は下限検証の対象外（kind=subtitle）だが重なり検証には含める。
    # _record_text_ink は後方で定義されるため直接記録する。
    FRAME_TEXT_BOXES.append((bar_x0, bar_y0, bar_x0 + bar_w, bar_y1))
    FRAME_TEXT_META.append({"box": (bar_x0, bar_y0,
                                    bar_x0 + bar_w, bar_y1),
                            "size": int(size), "kind": "subtitle",
                            "text": text[:40]})


# ---------------------------------------------------------------- パターンA: 4コマ
PANEL_BGS = ["none", "elevator", "mirror", "clock", "graph", "door",
             "car", "train", "water", "arrow", "building", "chart",
             "office", "school", "chat"]


def draw_panel_bg(draw, box, kind):
    """コマ内の背景・小道具の簡易イラスト（棒人間の後ろに薄く描く）。"""
    if kind not in PANEL_BGS:
        kind = "none"
    if kind == "none":
        return
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    light = (226, 232, 240)
    mid = (148, 163, 184)
    if kind == "elevator":
        dx0, dx1 = x0 + w * 0.18, x1 - w * 0.18
        draw.rectangle([dx0, y0 + 6, dx1, y1 - 4], outline=mid, width=6)
        draw.line([(dx0 + dx1) / 2, y0 + 6, (dx0 + dx1) / 2, y1 - 4], fill=mid, width=5)
        draw.rectangle([dx1 + 14, y0 + h * 0.4, dx1 + 40, y0 + h * 0.62],
                       outline=mid, width=4)
        draw.ellipse([dx1 + 21, y0 + h * 0.45, dx1 + 33, y0 + h * 0.45 + 12], fill=GOLD)
    elif kind == "mirror":
        draw.rounded_rectangle([x0 + w * 0.22, y0 + 4, x1 - w * 0.22, y1 - 4],
                               radius=26, outline=mid, width=6)
        draw.line([x0 + w * 0.36, y1 - h * 0.25, x0 + w * 0.52, y0 + h * 0.2],
                  fill=light, width=9)
        draw.line([x0 + w * 0.48, y1 - h * 0.22, x0 + w * 0.58, y0 + h * 0.3],
                  fill=light, width=6)
    elif kind == "clock":
        cx, cy, r = (x0 + x1) / 2, (y0 + y1) / 2, min(w, h) * 0.34
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=mid, width=6)
        draw.line([cx, cy, cx, cy - r * 0.62], fill=mid, width=6)
        draw.line([cx, cy, cx + r * 0.45, cy + r * 0.2], fill=mid, width=6)
    elif kind in ("graph", "chart"):
        draw.line([x0 + 16, y0 + 10, x0 + 16, y1 - 16], fill=mid, width=5)
        draw.line([x0 + 16, y1 - 16, x1 - 12, y1 - 16], fill=mid, width=5)
        if kind == "graph":
            pts = [(x0 + 26 + i * (w - 50) / 4,
                    y1 - 30 - (h - 60) * v) for i, v in
                   enumerate([0.12, 0.3, 0.26, 0.58, 0.88])]
            draw.line(pts, fill=GOLD, width=7)
        else:
            for i, v in enumerate([0.35, 0.6, 0.45, 0.9]):
                bx = x0 + 40 + i * (w - 70) / 4
                draw.rectangle([bx, y1 - 16 - (h - 50) * v, bx + (w - 90) / 5,
                                y1 - 16], fill=(191, 219, 254))
    elif kind == "door":
        draw.rectangle([x0 + w * 0.3, y0 + 4, x1 - w * 0.3, y1 - 4],
                       outline=mid, width=6)
        draw.ellipse([x1 - w * 0.38, (y0 + y1) / 2 - 8, x1 - w * 0.38 + 16,
                      (y0 + y1) / 2 + 8], fill=GOLD)
    elif kind == "car":
        by = y1 - h * 0.22
        draw.rounded_rectangle([x0 + w * 0.12, by - h * 0.3, x1 - w * 0.12, by],
                               radius=18, outline=mid, width=6)
        draw.rectangle([x0 + w * 0.3, by - h * 0.52, x1 - w * 0.34, by - h * 0.28],
                       outline=mid, width=6)
        for wx in (x0 + w * 0.28, x1 - w * 0.28):
            draw.ellipse([wx - 20, by - 20, wx + 20, by + 20], outline=mid, width=6)
    elif kind == "train":
        draw.rounded_rectangle([x0 + w * 0.14, y0 + h * 0.14, x1 - w * 0.14,
                                y1 - h * 0.2], radius=20, outline=mid, width=6)
        draw.rectangle([x0 + w * 0.24, y0 + h * 0.26, x0 + w * 0.42, y0 + h * 0.48],
                       outline=mid, width=4)
        draw.rectangle([x0 + w * 0.56, y0 + h * 0.26, x0 + w * 0.74, y0 + h * 0.48],
                       outline=mid, width=4)
        draw.line([x0 + 6, y1 - h * 0.14, x1 - 6, y1 - h * 0.14], fill=mid, width=5)
    elif kind == "water":
        for row in range(3):
            yy = y0 + h * (0.3 + row * 0.24)
            pts = [(x0 + 10 + t * (w - 20) / 24,
                    yy + 10 * math.sin(t / 2.2 + row)) for t in range(25)]
            draw.line(pts, fill=(147, 197, 253), width=6)
    elif kind == "arrow":
        ay = (y0 + y1) / 2
        draw.rectangle([x0 + w * 0.16, ay - 16, x0 + w * 0.62, ay + 16], fill=GOLD)
        draw.polygon([(x0 + w * 0.62, ay - 42), (x0 + w * 0.62, ay + 42),
                      (x0 + w * 0.88, ay)], fill=GOLD)
    elif kind == "office":
        draw.rectangle([x0 + w * 0.1, y1 - h * 0.3, x1 - w * 0.1, y1 - h * 0.22],
                       fill=mid)
        draw.rectangle([x0 + w * 0.34, y0 + h * 0.16, x0 + w * 0.62, y0 + h * 0.52],
                       outline=mid, width=6)
        draw.line([x0 + w * 0.48, y0 + h * 0.52, x0 + w * 0.48, y1 - h * 0.3],
                  fill=mid, width=5)
        draw.rectangle([x0 + w * 0.7, y0 + h * 0.1, x1 - w * 0.08, y0 + h * 0.4],
                       outline=mid, width=4)
    elif kind == "school":
        draw.rectangle([x0 + w * 0.08, y0 + h * 0.06, x1 - w * 0.08, y0 + h * 0.5],
                       outline=mid, width=6)
        draw.line([x0 + w * 0.16, y0 + h * 0.2, x1 - w * 0.3, y0 + h * 0.2],
                  fill=light, width=5)
        draw.line([x0 + w * 0.16, y0 + h * 0.34, x1 - w * 0.42, y0 + h * 0.34],
                  fill=light, width=5)
        draw.rectangle([x0 + w * 0.2, y1 - h * 0.26, x1 - w * 0.2, y1 - h * 0.18],
                       fill=mid)
    elif kind == "chat":
        draw.rounded_rectangle([x0 + w * 0.1, y0 + h * 0.1, x0 + w * 0.52,
                                y0 + h * 0.38], radius=18, outline=mid, width=5)
        draw.rounded_rectangle([x0 + w * 0.48, y0 + h * 0.48, x0 + w * 0.9,
                                y0 + h * 0.76], radius=18, outline=mid, width=5)
    elif kind == "building":
        for i, bh in enumerate([0.55, 0.8, 0.65]):
            bx = x0 + w * (0.14 + i * 0.27)
            draw.rectangle([bx, y1 - 6 - h * bh, bx + w * 0.2, y1 - 6],
                           outline=mid, width=5)
            for wy in range(3):
                draw.rectangle([bx + 12, y1 - h * bh + 16 + wy * 30,
                                bx + 30, y1 - h * bh + 32 + wy * 30], fill=light)


def draw_comic(draw, scene):
    panels = scene.get("panels") or []
    while len(panels) < 4:
        panels.append({"bubble": "", "pose": "explain", "prop": "none"})
    shown = _elem_shown(scene, 4)
    latest_panel = _elem_latest(scene, 4)
    gx, gy = SAFE_MARGIN, 205
    gw, gh = WIDTH - 2 * SAFE_MARGIN, 675
    gap = 28
    pw, ph = (gw - gap) // 2, (gh - gap) // 2
    for i, panel in enumerate(panels[:4]):
        x = gx + (i % 2) * (pw + gap)
        y = gy + (i // 2) * (ph + gap)
        if i >= shown:
            draw.rounded_rectangle([x, y, x + pw, y + ph], radius=18,
                                   fill=SOFT, outline=(203, 213, 225), width=5)
            f = get_font(90, "black")
            num = str(i + 1)
            w = text_w(draw, num, f)
            draw.text((x + (pw - w) / 2, y + ph / 2 - 60), num, font=f,
                      fill=(203, 213, 225))
            continue
        draw.rounded_rectangle([x, y, x + pw, y + ph], radius=18,
                               fill=WHITE, outline=INK, width=7)
        # 吹き出し
        bubble = str(panel.get("bubble") or "")
        if bubble:
            font, lines, size = fit_text(draw, bubble, pw - 90, 2, 54,
                                         POINT_MIN_SIZE, "round")
            bh = len(lines) * int(size * 1.3) + 26
            draw.rounded_rectangle([x + 26, y + 22, x + pw - 26, y + 22 + bh],
                                   radius=16, fill=CREAM, outline=INK, width=4)
            ty = y + 34
            for line in lines:
                w = text_w(draw, line, font)
                draw_label(draw, (x + (pw - w) / 2, ty), line, size, INK,
                           weight="round", kind="point")
                ty += int(size * 1.3)
            tail_x = x + pw // 2
            draw.polygon([(tail_x - 16, y + 22 + bh), (tail_x + 16, y + 22 + bh),
                          (tail_x, y + 22 + bh + 22)], fill=CREAM, outline=INK)
            fig_top = y + 22 + bh + 26
        else:
            fig_top = y + 30
        fig_h = (y + ph - 18) - fig_top
        if fig_h > 90:
            draw_panel_bg(draw, (x + 16, fig_top, x + pw - 16, y + ph - 16),
                          panel.get("bg", "none"))
            draw_stick(draw, x + pw // 2, fig_top, fig_h,
                       panel.get("pose", "explain"), panel.get("prop", "none"))
        # 最新コマをハイライトし、既出コマは少し落とす（視線誘導）
        if i == latest_panel:
            draw.rounded_rectangle([x, y, x + pw, y + ph], radius=18,
                                   outline=GOLD, width=9)
            raw = _elem_raw_alpha(scene, i, 4)
            if raw < 1.0:
                draw.rounded_rectangle(
                    [x, y, x + pw, y + ph], radius=18,
                    fill=(255, 255, 255, int(255 * (1.0 - raw))))
        elif i < latest_panel:
            draw.rounded_rectangle([x, y, x + pw, y + ph], radius=18,
                                   fill=(255, 255, 255, 96))


# ---------------------------------------------------------------- パターンB: A vs B
def draw_ab(draw, scene, anim_base=False):
    y0, y1 = 215, 955
    sides = [
        (MARGIN, str(scene.get("a_label") or "A"), BLUE, WHITE,
         scene.get("a_pose", "think"), "a"),
        (1002, str(scene.get("b_label") or "B"), GOLD, INK,
         scene.get("b_pose", "idea"), "b"),
    ]
    points = (scene.get("compare_points") or [])[:2]
    total_elems = 2 + 2 * len(points)
    for side_i, (x0, label, band, band_text, pose, key) in enumerate(sides):
        lab_alpha = _elem_alpha(scene, side_i, total_elems)
        lab_dy = _elem_slide(scene, side_i, total_elems, dist=14)
        x1 = x0 + 818
        draw.rounded_rectangle([x0, y0, x1, y1], radius=22, fill=WHITE,
                               outline=INK, width=6)
        draw.rounded_rectangle([x0, y0, x1, y0 + 86], radius=22, fill=band)
        draw.rectangle([x0, y0 + 60, x1, y0 + 86], fill=band)
        f = get_font(46, "xbold")
        font, lines, _sz = fit_text(draw, label, 760, 1, 68,
                                     HEADING_MIN_SIZE, "xbold")
        w = text_w(draw, lines[0], font)
        if lab_alpha > 0:
            draw_label(draw, (x0 + (818 - w) / 2, y0 + 10 + lab_dy),
                       lines[0], _sz, _fade_color(band_text, lab_alpha),
                       weight="xbold", kind="heading")
        if not anim_base:
            draw_stick(draw, x0 + 409, y0 + 108, 185, pose, "none")
        py = y0 + 330
        for j, pt in enumerate([] if anim_base else points):
            ei = 2 + j * 2 + side_i
            alpha = _elem_alpha(scene, ei, total_elems)
            dy = _elem_slide(scene, ei, total_elems)
            lab = str(pt.get("label", ""))
            val = str(pt.get(key, ""))
            vfont, vlines, vsize = fit_text(draw, val, 730, 1, 54,
                                            POINT_MIN_SIZE, "xbold")
            if alpha > 0:
                draw.line([x0 + 44, py - 12 + dy, x1 - 44, py - 12 + dy],
                          fill=_fade_color((226, 232, 240), alpha), width=3)
                draw_label(draw, (x0 + 44, py + dy), lab, LABEL_MIN_SIZE,
                           _fade_color(SUBINK, alpha),
                           weight="bold", kind="label")
                vy = py + 52 + dy
                for line in vlines:
                    draw_label(draw, (x0 + 44, vy), line, vsize,
                               _fade_color(INK, alpha),
                               weight="xbold", kind="point")
                    vy += int(vsize * 1.25)
            py += 52 + len(vlines) * int(vsize * 1.25) + 16
    if anim_base:
        return
    # VS バッジ
    cx, cy = WIDTH // 2, 560
    draw.ellipse([cx - 56, cy - 56, cx + 56, cy + 56], fill=RED, outline=WHITE, width=6)
    f_vs = get_font(52, "black")
    w = text_w(draw, "VS", f_vs)
    draw.text((cx - w / 2, cy - 38), "VS", font=f_vs, fill=WHITE)


# ---------------------------------------------------------------- パターンC: 謎解き図解
def draw_flow_light(draw, scene, box, steps_mode=False):
    x0, y0, x1, y1 = box
    if steps_mode:
        x0 += 170  # 隅キャラと番号円が重ならないよう右へ寄せる
    items = [str(v) for v in (scene.get("items") or [])
             if not _is_placeholder(v)][:5]
    if not items:
        items = _concrete_fallbacks(scene)[:3]
    n = len(items)
    if n == 1:
        # 1項目だけの時は丸番号①を消し、単語1つがポツンと浮く
        # スカスカ画面を禁止する: 左に具体モチーフ、右に大きく項目
        # （2026-12-12恒久対策）
        _motif = infer_motif(scene)
        _mcx, _mcy = x0 + (x1 - x0) * 0.30, (y0 + y1) // 2
        draw.ellipse([_mcx - 300, _mcy - 300, _mcx + 300, _mcy + 300],
                     fill=_blend(BG_TOP, (219, 234, 254), 0.55))
        draw_motif(draw, _motif, _mcx, _mcy, 460,
                   t=float(scene.get("_scene_t") or 0))
        _tx0 = x0 + (x1 - x0) * 0.52
        _font, _lines, _size = fit_text(
            draw, items[0], x1 - _tx0 - 40, 3, 110,
            HEADING_MIN_SIZE, "heading")
        _ty = (y0 + y1) // 2 - len(_lines) * int(_size * 1.28) // 2
        for _li, _ln in enumerate(_lines):
            if _li == len(_lines) - 1:
                draw_marker(draw, _tx0, _ty, text_w(draw, _ln, _font),
                            _size, kind="blue")
            draw_label(draw, (_tx0, _ty), _ln, _size, INK,
                       weight="heading", kind="heading")
            _ty += int(_size * 1.28)
        return
    shown = _elem_shown(scene, n)
    latest_i = _elem_latest(scene, n)
    gap = 28 if n >= 4 else 52
    bh = min(124, (y1 - y0 - gap * (n - 1)) // n)
    total_h = bh * n + gap * (n - 1)
    y = y0 + (y1 - y0 - total_h) // 2
    f_num = get_font(42, "num")
    for i, label in enumerate(items):
        if i < shown:
            latest = (i == latest_i)
            alpha = _elem_alpha(scene, i, n)
            dy = _elem_slide(scene, i, n)
            outline = GOLD if latest else BLUE
            fill = CREAM if latest else WHITE
            tx0 = x0
            if steps_mode:
                cx, cy = x0 + 42, y + bh // 2 + dy
                draw.ellipse([cx - 38, cy - 38, cx + 38, cy + 38],
                             fill=_fade_color(GOLD if latest else BLUE, alpha))
                num = str(i + 1)
                w = text_w(draw, num, f_num)
                draw_label(draw, (cx - w / 2, cy - 29), num, 42,
                           _fade_color(WHITE, alpha),
                           weight="num", kind="label")
                tx0 = x0 + 104
            font, lines, size = fit_text(draw, label, (x1 - tx0) - 56, 1, 64,
                                         POINT_MIN_SIZE, "black")
            # steps は番号のすぐ右に左寄せ（番号と文字が離れない）
            def _line_x(w):
                return tx0 + 36 if steps_mode else tx0 + ((x1 - tx0) - w) / 2
            if latest:
                tw0 = max((text_w(draw, ln, font) for ln in lines),
                          default=0)
                mx = _line_x(tw0)
                text_top = y + dy + (bh - len(lines) * int(size * 1.28)) // 2
                draw_marker(draw, mx, text_top, tw0, size, kind="blue",
                            alpha=alpha)
            ty = y + dy + (bh - len(lines) * int(size * 1.28)) // 2
            for line in lines:
                w = text_w(draw, line, font)
                draw_label(draw, (_line_x(w), ty), line, size,
                           _fade_color(INK, alpha), weight="black", kind="point")
                ty += int(size * 1.28)
            # 項目が1つだけ／次項目がまだ出ていない時は下矢印を出さない
            if n > 1 and i + 1 < shown:
                a_alpha = _elem_alpha(scene, i + 1, n)
                if a_alpha > 0:
                    ax = tx0 + 80 if steps_mode else (tx0 + x1) // 2
                    ay = y + bh + 6
                    draw.line([ax, ay, ax, ay + gap - 12],
                              fill=_fade_color(GOLD, a_alpha), width=7)
                    draw.polygon([(ax - 13, ay + gap - 12),
                                  (ax + 13, ay + gap - 12),
                                  (ax, ay + gap + 2)],
                                 fill=_fade_color(GOLD, a_alpha))
        y += bh + gap


def draw_number_light(draw, scene, box):
    x0, y0, x1, y1 = box
    nums = (scene.get("numbers") or [])[:3]
    if not nums:
        nums = [{"value": "5分", "label": "今日できる対策"}]
    shown = _elem_shown(scene, len(nums))
    block_h = (y1 - y0) // len(nums)
    for i, item in enumerate(nums[:shown]):
        alpha = _elem_alpha(scene, i, len(nums))
        dy = _elem_slide(scene, i, len(nums))
        by = y0 + i * block_h + dy
        value = str(item.get("value", ""))
        font, lines, size = fit_text(draw, value, x1 - x0 - 40, 1, 260,
                                     HEADING_MIN_SIZE, "num")
        w = text_w(draw, lines[0], font)
        draw_label(draw, (x0 + ((x1 - x0) - w) / 2, by + 10), lines[0],
                   size, _fade_color(RED, alpha), weight="num",
                   kind="heading")
        label = str(item.get("label", ""))
        if label:
            f_lab, llines, _lsz = fit_text(draw, label, x1 - x0 - 40, 1, 50,
                                           POINT_MIN_SIZE, "bold")
            lab = llines[0] if llines else label
            w = text_w(draw, lab, f_lab)
            draw_label(draw, (x0 + ((x1 - x0) - w) / 2, by + size + 30),
                       lab, _lsz, _fade_color(INK, alpha), weight="bold",
                       kind="point")
        if i < shown - 1:
            draw.line([x0 + 60, by + block_h - 6, x1 - 60, by + block_h - 6],
                      fill=(226, 232, 240), width=3)


def draw_map_light(draw, scene, box, theme_seed=""):
    x0, y0, x1, y1 = box
    rng = random.Random(hash(theme_seed) & 0xFFFFFFFF)
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    rx, ry = (x1 - x0) // 2 - 26, (y1 - y0) // 2 - 26
    pts = []
    for k in range(14):
        ang = 2 * math.pi * k / 14
        jitter = rng.uniform(0.78, 1.0)
        pts.append((cx + rx * jitter * math.cos(ang),
                    cy + ry * jitter * math.sin(ang)))
    draw.polygon(pts, fill=SOFT, outline=BLUE, width=4)
    river = [(x0 + 36 + (x1 - x0 - 72) * t / 24,
              cy + int(110 * math.sin(t / 3.4))) for t in range(25)]
    draw.line(river, fill=BLUE, width=5)
    points = [str(p) for p in (scene.get("map_points") or [])][:5]
    shown = _elem_shown(scene, len(points))
    latest_i = _elem_latest(scene, len(points))
    f_pin = get_font(LABEL_MIN_SIZE, "bold")
    for i, name in enumerate(points[:shown]):
        alpha = _elem_alpha(scene, i, len(points))
        ang = rng.uniform(0, 2 * math.pi)
        rad = rng.uniform(0.15, 0.62)
        px_ = cx + int(rx * rad * math.cos(ang))
        py_ = cy + int(ry * rad * math.sin(ang))
        pr = 22 if i == latest_i else 16
        draw.ellipse([px_ - pr, py_ - pr, px_ + pr, py_ + pr],
                     fill=_fade_color(RED, alpha),
                     outline=_fade_color(WHITE, alpha), width=4)
        name_w = text_w(draw, name, f_pin)
        tx = min(px_ + 24, x1 - name_w)
        tx = max(x0, tx)
        draw_label(draw, (tx, max(y0, min(py_ - 24, y1 - 52))), name,
                   LABEL_MIN_SIZE, _fade_color(INK, alpha), weight="bold",
                   stroke=4, stroke_fill=_fade_color(BG_TOP, alpha),
                   kind="label")


def draw_chart_light(img, scene, box, workdir):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    font_path = _FONT_FILES.get("bold") or _FALLBACK_FONT
    if font_path and not font_path.endswith(".ttc"):
        try:
            font_manager.fontManager.addfont(font_path)
            plt.rcParams["font.family"] = font_manager.FontProperties(
                fname=font_path).get_name()
        except Exception as e:  # noqa: BLE001
            log(f"警告: Matplotlib へのフォント登録に失敗: {e}")
    labels = [str(v) for v in (scene.get("chart_labels") or [])][:8]
    values = []
    for v in (scene.get("chart_values") or [])[:8]:
        try:
            values.append(float(v))
        except (TypeError, ValueError):
            values.append(0.0)
    if not labels or not values:
        labels, values = ["我慢する対策", "仕組みの対策"], [21.0, 78.0]
    n = min(len(labels), len(values))
    labels, values = labels[:n], values[:n]
    fig, ax = plt.subplots(figsize=(8.8, 5.4), dpi=100)
    fig.patch.set_alpha(0)
    ax.set_facecolor("none")
    colors = ["#f59e0b" if v == max(values) else "#2563eb" for v in values]
    bars = ax.bar(labels, values, color=colors, edgecolor="none")
    for bar, v in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(),
                f"{v:g}", ha="center", va="bottom", color="#1e293b", fontsize=30)
    ax.tick_params(colors="#1e293b", labelsize=26)
    for spine in ax.spines.values():
        spine.set_color("#64748b")
    ax.yaxis.grid(True, color="#e2e8f0", linewidth=0.8)
    ax.set_axisbelow(True)
    fig.tight_layout()
    tmp = os.path.join(workdir, f"_chart_{abs(hash(tuple(labels))) % 99999}.png")
    fig.savefig(tmp, transparent=True)
    plt.close(fig)
    from PIL import Image
    chart = Image.open(tmp).convert("RGBA")
    x0, y0, x1, y1 = box
    chart.thumbnail((x1 - x0, y1 - y0))
    img.paste(chart, (x0 + (x1 - x0 - chart.width) // 2,
                      y0 + (y1 - y0 - chart.height) // 2), chart)


def draw_statement_light(draw, scene, box):
    """セリフ・強調は中央に極太文字を大きく、マーカー線で強調する。

    見出しと同一文の場合は二重表示を避けて描かない（見出し側で表示）。
    """
    x0, y0, x1, y1 = box
    text = str(scene.get("statement") or scene.get("heading") or "")
    if text.strip() == str(scene.get("heading") or "").strip():
        text = str(scene.get("emphasis") or "")
        if not text or text.strip() == str(scene.get("heading") or "").strip():
            return
    font, lines, size = fit_text(draw, text, x1 - x0 - 40, 3, 150,
                                 HEADING_MIN_SIZE, "heading")
    total_h = len(lines) * int(size * 1.28)
    ty = y0 + (y1 - y0 - total_h) // 2
    for i, line in enumerate(lines):
        alpha = _elem_alpha(scene, i, len(lines))
        if alpha > 0:
            dy = _elem_slide(scene, i, len(lines))
            w = tracked_text_w(draw, line, font, size)
            lx = x0 + (x1 - x0 - w) / 2
            if i == len(lines) - 1:
                draw_marker(draw, lx, ty + dy, w, size, kind="coral",
                            alpha=alpha)
            draw_label(draw, (lx, ty + dy), line, size,
                       _fade_color(INK, alpha), weight="heading",
                       kind="heading")
        ty += int(size * 1.28)


# ---------------------------------------------------------------- 新図解（立体・断面・年表）
def _shade(rgb, f):
    return tuple(max(0, min(255, int(c * f))) for c in rgb)


def draw_iso(draw, scene, box):
    """アイソメトリック風の立体棒グラフ。"""
    x0, y0, x1, y1 = box
    labels = [str(v) for v in (scene.get("chart_labels") or [])][:6]
    values = []
    for v in (scene.get("chart_values") or [])[:6]:
        try:
            values.append(float(v))
        except (TypeError, ValueError):
            values.append(0.0)
    if not labels or not values:
        draw_statement_light(draw, scene, box)
        return
    n = min(len(labels), len(values))
    labels, values = labels[:n], values[:n]
    _unit, _metric = _chart_unit_metric(scene)
    _draw_chart_metric(draw, scene, box)
    if _metric or _unit:
        y0 += 62
    shown = _elem_shown(scene, n)
    vmax = max(values) or 1.0
    base_y = y1 - 130  # 下に40pxラベル2行分の帯を確保
    max_h = (base_y - y0) - 70
    slot = (x1 - x0) / n
    bw = slot * 0.52
    depth = 30
    f_val = get_font(46, "num")
    f_lab = get_font(LABEL_MIN_SIZE, "bold")
    base_cols = [BLUE, (148, 163, 184), (203, 213, 225), (96, 165, 250)]
    for i in range(shown):
        v = values[i]
        alpha = _elem_alpha(scene, i, n)
        bh = max(14, max_h * v / vmax * _elem_raw_alpha(scene, i, n))
        bx = x0 + slot * i + (slot - bw) / 2
        by = base_y - bh
        col = _bar_color(v, vmax, labels[i])
        # 側面（右）
        draw.polygon([(bx + bw, by + depth * 0.6), (bx + bw + depth, by),
                      (bx + bw + depth, base_y - depth * 0.4),
                      (bx + bw, base_y)],
                     fill=_fade_color(_shade(col, 0.62), alpha))
        # 上面
        draw.polygon([(bx, by + depth * 0.6), (bx + depth, by),
                      (bx + bw + depth, by), (bx + bw, by + depth * 0.6)],
                     fill=_fade_color(_shade(col, 1.3), alpha))
        # 正面
        shade_top = by + depth * 0.6
        if shade_top < base_y:
            draw.rectangle([bx, shade_top, bx + bw, base_y],
                           fill=_fade_color(col, alpha))
        txt = f"{v:g}{_unit}"
        w = text_w(draw, txt, f_val)
        tx = max(x0, min(bx + (bw - w) / 2 + depth / 2, x1 - w))
        draw_label(draw, (tx, max(y0, by - 60)), txt, 46,
                   _fade_color(INK, alpha), weight="num", kind="label")
        lfont, llines, _lsz = fit_text(draw, labels[i],
                                       max(140, slot - 16), 2, 44,
                                       LABEL_MIN_SIZE, "bold")
        ly = base_y + 14
        for lab in llines:
            w = text_w(draw, lab, lfont)
            tx = max(x0, min(bx + (bw - w) / 2, x1 - w))
            draw_label(draw, (tx, ly), lab, _lsz, _fade_color(INK, alpha),
                       weight="bold", kind="label")
            ly += int(_lsz * 1.25)
    draw.line([x0 + 10, base_y, x1 - 10, base_y], fill=INK, width=4)


def draw_section(draw, scene, box):
    """断面図・レイヤー図解。

    白い3段箱の使い回しを廃止し、内容で描き分ける
    （2026-12-12 ユーザー指摘: 同じ箱を2回出さない）:
    - 電池・充電系レイヤー → バッテリーゲージ減少図
      （100%→20%、低下時は赤点滅）
    - それ以外 → 脳アイコン発光図＋レイヤーラベルの引き出し線
    """
    x0, y0, x1, y1 = box
    layers = (scene.get("layers") or [])[:5]
    if not layers:
        layers = [{"label": "見えている行動", "note": "表面のクセ"},
                  {"label": "脳の仕組み", "note": "本当の原因"}]
    shown = _elem_shown(scene, len(layers))
    text_all = " ".join(str(l.get("label", "")) + str(l.get("note", ""))
                         for l in layers)
    battery = any(w in text_all for w in
                  ("充電", "電池", "バッテリー", "枯渇", "満充電"))
    # 同じ断面図が連続ブロックで出る場合はブロック偶奇で交互にする
    if battery and int(scene.get("_block_id", 0)) % 2 == 1 and \
            "満充電" not in text_all:
        battery = False
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    if battery:
        # ゲージはブロック進行で100%→20%へ減り、20%付近で赤点滅
        prog = _reveal_progress(scene)
        _b_from = float(scene.get("_battery_from_pct", 100.0) or 100.0)
        # 前カット終了値から単調減少させる（100%への逆戻り禁止）
        pct = int(round(_b_from + (20.0 - _b_from) * _ease_out(prog)))
        pct = max(0, min(int(round(_b_from)), pct))
        bw, bh = min(980, x1 - x0 - 320), 300
        bx0, by0 = cx - bw // 2, cy - bh // 2 - 40
        navy = (15, 23, 42)
        draw.rounded_rectangle([bx0, by0, bx0 + bw, by0 + bh], radius=42,
                               outline=navy, width=14,
                               fill=(255, 255, 255))
        draw.rounded_rectangle([bx0 + bw + 18, cy - 40 - 80,
                                bx0 + bw + 78, cy - 40 + 80],
                               radius=18, fill=navy)
        fill_w = (bw - 36) * pct / 100.0
        low = pct <= 30
        blink = low and (int(float(scene.get("_scene_t") or 0) * 2) % 2 == 0)
        col = (239, 68, 68) if low else (37, 99, 235)
        if fill_w > 8 and not blink:
            draw.rounded_rectangle([bx0 + 18, by0 + 18,
                                    bx0 + 18 + fill_w, by0 + bh - 18],
                                   radius=30, fill=col)
        draw_text_safe(draw, f"{pct}%", (bx0, by0, bx0 + bw, by0 + bh),
                       (239, 68, 68) if low else navy, 170,
                       weight="num", min_size=HEADING_MIN_SIZE,
                       kind="heading")
        # レイヤーラベルを下に順番表示（100%→低下→枯渇の段階）
        lx = x0 + 150
        slot = (x1 - x0 - 300) / max(len(layers), 1)
        for i, layer in enumerate(layers[:shown]):
            alpha = _elem_alpha(scene, i, len(layers))
            if alpha <= 0:
                continue
            lab = str(layer.get("label", ""))
            note = str(layer.get("note", ""))
            draw_text_safe(draw, lab,
                           (lx + i * slot, y1 - 150, lx + (i + 1) * slot,
                            y1 - 82),
                           _fade_color((239, 68, 68) if i == shown - 1
                                       and low else INK, alpha),
                           56, weight="heading",
                           min_size=POINT_MIN_SIZE, kind="point")
            if note:
                draw_text_safe(draw, note,
                               (lx + i * slot, y1 - 84, lx + (i + 1) * slot,
                                y1 - 24),
                               _fade_color(SUBINK, alpha), 44,
                               weight="bold", min_size=LABEL_MIN_SIZE,
                               kind="label")
            if i + 1 < shown:
                ax = lx + (i + 1) * slot
                draw.polygon([(ax - 14, y1 - 128), (ax - 14, y1 - 96),
                              (ax + 16, y1 - 112)],
                             fill=_fade_color(SUBINK, alpha))
        return
    # 脳アイコン発光図: 中央に大きな脳、周囲へレイヤーを引き出す
    r = min(300, (y1 - y0) * 0.34)
    glow = 0.5 + 0.5 * math.sin(float(scene.get("_scene_t") or 0) * 2.4)
    for k in range(3, 0, -1):
        gr = r * (1.12 + 0.13 * k)
        draw.ellipse([cx - gr, cy - gr * 0.88, cx + gr, cy + gr * 0.88],
                     fill=(219, 234, 254, int(38 + 30 * glow)))
    draw_brain_icon(draw, cx, cy, r)
    # 放射状の光線（発光表現）
    for k in range(12):
        ang = 2 * math.pi * k / 12 + float(scene.get("_scene_t") or 0) * 0.15
        x_a = cx + math.cos(ang) * r * 1.18
        y_a = cy + math.sin(ang) * r * 1.02
        x_b = cx + math.cos(ang) * r * (1.34 + 0.05 * glow)
        y_b = cy + math.sin(ang) * r * (1.16 + 0.05 * glow)
        draw.line([x_a, y_a, x_b, y_b], fill=(96, 165, 250), width=8)
    positions = [(-1, -0.72), (1, -0.72), (-1, 0.62), (1, 0.62), (0, 1.0)]
    for i, layer in enumerate(layers[:shown]):
        alpha = _elem_alpha(scene, i, len(layers))
        if alpha <= 0:
            continue
        sx, sy = positions[i % len(positions)]
        tx = cx + sx * (r + 300)
        ty = cy + sy * r
        # 引き出し線
        draw.line([cx + sx * r * 0.92, cy + sy * r * 0.8, tx, ty],
                  fill=_fade_color((239, 68, 68), alpha), width=5)
        lab = str(layer.get("label", ""))
        note = str(layer.get("note", ""))
        box_w = 430
        bx0 = tx - box_w // 2 if sx == 0 else (tx - box_w if sx < 0 else tx)
        bx0 = max(x0 + 8, min(bx0, x1 - box_w - 8))
        draw_text_safe(draw, lab, (bx0, ty - 62, bx0 + box_w, ty + 6),
                       _fade_color(INK, alpha), 58, weight="heading",
                       min_size=POINT_MIN_SIZE, kind="point")
        if note:
            draw_text_safe(draw, note, (bx0, ty + 8, bx0 + box_w, ty + 66),
                           _fade_color(SUBINK, alpha), 44, weight="bold",
                           min_size=LABEL_MIN_SIZE, kind="label")

def draw_timeline(draw, scene, box):
    """タイムライン年表・ビフォーアフター。"""
    x0, y0, x1, y1 = box
    miles = (scene.get("milestones") or [])[:6]
    if not miles:
        miles = [{"year": "今まで", "label": "我慢で耐える"},
                 {"year": "今日から", "label": "仕組みで変える"}]
    shown = _elem_shown(scene, len(miles))
    latest_i = _elem_latest(scene, len(miles))
    cy = (y0 + y1) // 2
    draw.line([x0 + 10, cy, x1 - 40, cy], fill=INK, width=6)
    draw.polygon([(x1 - 40, cy - 16), (x1 - 40, cy + 16), (x1 - 6, cy)], fill=INK)
    f_year = get_font(46, "black")
    f_lab = get_font(LABEL_MIN_SIZE, "bold")
    span = (x1 - x0 - 120) / max(len(miles) - 1, 1)
    for i, ms in enumerate(miles[:shown]):
        alpha = _elem_alpha(scene, i, len(miles))
        mx = x0 + 60 + i * span
        latest = (i == latest_i)
        r = 20 if latest else 15
        draw.ellipse([mx - r, cy - r, mx + r, cy + r],
                     fill=_fade_color(GOLD if latest else BLUE, alpha),
                     outline=_fade_color(INK, alpha), width=3)
        year = str(ms.get("year", ""))
        lab_max_w = max(150, int(span) - 24) if len(miles) > 1 else 320
        yfont, ylines, _ysz = fit_text(draw, year, lab_max_w, 1, 48,
                                       LABEL_MIN_SIZE, "heading")
        year = ylines[0] if ylines else year
        w = tracked_text_w(draw, year, yfont, _ysz)
        above = (i % 2 == 0)
        yy = cy - 176 if above else cy + 62
        draw.line([mx, cy - r if above else cy + r, mx,
                   yy + 44 if above else yy - 6],
                  fill=_fade_color(SUBINK, alpha), width=3)
        draw_label(draw, (max(SAFE_MARGIN, min(mx - w / 2,
                                               WIDTH - SAFE_MARGIN - w)), yy), year,
                   _ysz, _fade_color(RED if latest else INK, alpha),
                   weight="heading", kind="label")
        lab = str(ms.get("label", ""))
        font, lines, size = fit_text(draw, lab, lab_max_w, 2, 46,
                                     LABEL_MIN_SIZE, "bold")
        ly = yy + 60
        for line in lines:
            w2 = text_w(draw, line, font)
            tx = max(SAFE_MARGIN, min(mx - w2 / 2, WIDTH - SAFE_MARGIN - w2))
            draw_label(draw, (tx, ly), line, size, _fade_color(INK, alpha),
                       weight="bold", kind="label")
            ly += 54


# ---------------------------------------------------------------- 動くグラフ
def _bounce_ease(p):
    """勢いよく伸びてバウンドして止まるイージング（0→1、少し overshoot）。"""
    p = max(0.0, min(1.0, p))
    if p < 0.55:
        return 1.12 * (1 - (1 - p / 0.55) ** 3)
    q = (p - 0.55) / 0.45
    return 1.12 - 0.12 * (1 - (1 - q) ** 2) \
        + 0.03 * math.sin(q * math.pi * 2) * (1 - q)


def _mini_stick(draw, cx, ground, h, color, bounce=0.0):
    """群衆用のミニ棒人間（頭＋胴＋腕＋脚の簡易版）。"""
    cy = ground - h + bounce
    r = h * 0.16
    lw = max(4, int(h * 0.07))
    draw.ellipse([cx - r, cy, cx + r, cy + 2 * r], fill=color)
    sh_y = cy + 2 * r + h * 0.04
    hip_y = ground - h * 0.34 + bounce
    draw.line([cx, sh_y, cx, hip_y], fill=color, width=lw)
    draw.line([cx - h * 0.20, sh_y + h * 0.16, cx + h * 0.20,
               sh_y + h * 0.16], fill=color, width=lw)
    draw.line([cx, hip_y, cx - h * 0.16, ground + bounce], fill=color,
              width=lw)
    draw.line([cx, hip_y, cx + h * 0.16, ground + bounce], fill=color,
              width=lw)


def draw_crowd_sim(draw, scene, box, t, duration):
    """群衆可視化（フルブリード）: 左半分に50人（該当=コーラルレッド、
    残り=薄グレー）、右半分に画面高さ約40%の巨大％＋太字結論を直接置く。
    カード枠には閉じ込めない。"""
    x0, y0, x1, y1 = box
    percent = scene.get("crowd_percent")
    if percent is None:
        vals = scene.get("chart_values") or []
        percent = vals[0] if vals else 68
    try:
        percent = max(0.0, min(100.0, float(percent)))
    except (TypeError, ValueError):
        percent = 68.0
    total_n = 50
    hit_n = int(round(total_n * percent / 100.0))
    # カウントアップはセリフ開始に同期し約1.1秒で到達する。
    # ブロック全体の進行で割ると数値の言及より大幅に遅れるため、
    # シーン内時刻を使う（2026-12-12: 30%表示の前倒し）。
    _st = scene.get("_scene_t")
    _st = t if _st is None else float(_st)
    prog = max(float(scene.get("_countup_from", 0.0) or 0.0),
               _ease_out(min(max(_st, 0) / 1.1, 1.0)))
    shown_hit = int(round(hit_n * prog))
    wide = (x1 - x0) > 1100
    if wide:
        gx0, gx1 = x0, x0 + (x1 - x0) * 0.52
        gy0, gy1 = y0 + 10, y1 - 10
    else:
        gx0, gx1 = x0, x1
        gy0, gy1 = y0, y0 + (y1 - y0) * 0.62
    cols, rows = 10, 5
    cell_w = (gx1 - gx0) / cols
    cell_h = (gy1 - gy0) / rows
    for i in range(total_n):
        col, row = i % cols, i // cols
        cx = gx0 + cell_w * (col + 0.5)
        ground = gy0 + cell_h * (row + 0.94)
        is_hit = i < shown_hit
        bounce = -abs(math.sin(t * 5.0 + i * 0.7)) * 8 if is_hit else 0.0
        color = RED if is_hit else (203, 213, 225)
        _mini_stick(draw, cx, ground, cell_h * 0.82, color, bounce)
    # 右半分: 巨大％（Montserrat ExtraBold）＋結論
    count = int(round(percent * prog))
    label = str(scene.get("crowd_label") or "当てはまる人")
    if wide:
        tx0, tx1 = x0 + (x1 - x0) * 0.55, x1
        ty0, ty1 = y0, y1
    else:
        tx0, tx1 = x0, x1
        ty0, ty1 = gy1, y1
    pct_text = f"{count}%"
    size = int(HEIGHT * 0.40)
    font = get_font(size, "num")
    while text_w(draw, pct_text, font) > (tx1 - tx0) and size > 120:
        size -= 12
        font = get_font(size, "num")
    tw = text_w(draw, pct_text, font)
    px = tx0 + ((tx1 - tx0) - tw) / 2
    py = ty0 + ((ty1 - ty0) - size * 1.55) / 2
    bbox = draw.textbbox((px, py), pct_text, font=font)
    draw.text((px, py), pct_text, font=font, fill=RED)
    _record_text_ink(bbox, size, "heading", pct_text)
    draw_text_safe(draw, label, (tx0, py + size * 1.12, tx1,
                                 py + size * 1.12 + 110),
                   INK, 84, weight="heading",
                   min_size=HEADING_MIN_SIZE, kind="heading")


def _bar_color(value, vmax, label=""):
    if any(w in str(label) for w in ("NG", "我慢", "気合", "根性", "失敗")):
        return (203, 213, 225)
    if value >= vmax:
        return BLUE
    return (148, 163, 184)


def draw_dynamic_chart(draw, scene, box, t, duration):
    """物理イージング付きデータグラフ: 棒がバウンドして止まり、
    数値がカウントアップする。"""
    x0, y0, x1, y1 = box
    labels = [str(v) for v in (scene.get("chart_labels") or [])][:4]
    values = []
    for v in (scene.get("chart_values") or [])[:4]:
        try:
            values.append(float(v))
        except (TypeError, ValueError):
            values.append(0.0)
    if not labels or not values:
        draw_statement_light(draw, scene, box)
        return
    _unit, _metric = _chart_unit_metric(scene)
    _draw_chart_metric(draw, scene, box)
    if _metric or _unit:
        y0 += 62
    n = min(len(labels), len(values))
    labels, values = labels[:n], values[:n]
    gx0, gy1 = x0 + 40, y1 - 130
    vmax = max(values) or 1.0
    slot = (x1 - x0 - 80) / n
    _st = scene.get("_scene_t")
    for i, v in enumerate(values):
        # 棒・数値のカウントアップはセリフ開始に同期する
        # （ブロック進行で割ると言及タイミングより遅れるため）
        if _st is None:
            pi = _elem_raw_alpha(scene, i, n)
        else:
            pi = _ease_out((float(_st) - i * 0.25) / 0.9)
        pi = max(float(scene.get("_countup_from", 0.0) or 0.0), pi)
        if pi <= 0:
            continue
        alpha = min(1.0, pi * 3)
        bh = max(0.0, (gy1 - y0 - 300) * (v / vmax) * _bounce_ease(pi))
        bx = gx0 + slot * i + slot * 0.16
        bw = slot * 0.68
        if bh > 4:
            draw.rounded_rectangle(
                [bx, gy1 - bh, bx + bw, gy1],
                radius=int(min(36, bw * 0.16)),
                fill=_fade_color(_bar_color(v, vmax, labels[i]), alpha))
            draw.rectangle([bx, gy1 - min(bh, 36), bx + bw, gy1],
                           fill=_fade_color(_bar_color(v, vmax, labels[i]),
                                            alpha))
        count = v * _ease_out(pi)
        txt = (f"{count:.0f}" if abs(v - round(v)) < 0.01
               else f"{count:.1f}") + _unit
        draw_text_safe(draw, txt,
                       (bx - 40, max(y0, gy1 - bh - 140),
                        bx + bw + 40, max(y0, gy1 - bh - 10)),
                       _fade_color(INK, alpha), 120, weight="num",
                       min_size=HEADING_MIN_SIZE, kind="heading")
        draw_text_safe(draw, labels[i],
                       (bx - slot * 0.1, gy1 + 14, bx + slot * 0.8, gy1 + 118),
                       _fade_color(INK, alpha), 48, weight="xbold", max_lines=2,
                       min_size=POINT_MIN_SIZE, kind="point")
    draw.line([gx0 - 10, gy1, x1 - 30, gy1], fill=INK, width=6)
    # 2本の差が小さい時は手書き風矢印＋注釈で「差はわずか」を強調
    if n == 2 and _elem_raw_alpha(scene, 1, n) > 0.6:
        diff = abs(values[0] - values[1])
        if diff <= max(vmax * 0.08, 2):
            # 棒の間の空間に注釈＋両向き矢印（数値に被せない）
            mid_x = gx0 + slot
            ay = y0 + 96
            draw.line([mid_x - 90, ay, mid_x + 90, ay], fill=RED, width=9)
            draw.polygon([(mid_x - 90, ay), (mid_x - 56, ay - 18),
                          (mid_x - 56, ay + 18)], fill=RED)
            draw.polygon([(mid_x + 90, ay), (mid_x + 56, ay - 18),
                          (mid_x + 56, ay + 18)], fill=RED)
            draw_text_safe(draw, f"差はわずか{diff:g}{_unit}！",
                           (mid_x - 260, ay - 104, mid_x + 260, ay - 8),
                           RED, 72, weight="heading",
                           min_size=HEADING_MIN_SIZE, kind="heading")


def draw_camera_pan(img, draw, scene, box, t, duration, index):
    """横スクロール・カメラ追従: 広い仮想ステージをカメラがパンし、
    ダラけ君が進みながら目印（items）を通過していく。

    看板はテーマ反転の影響を受けない固定色（白塗り＋濃紺枠線＋
    濃紺文字 #0F172A）。背景は薄グレーの縦ガイド線＋チェック
    ポイントのピン/旗（水色三角形は廃止。2026-12-12 バグ修正）。
    """
    x0, y0, x1, y1 = box
    items = [str(v) for v in (scene.get("items") or [])
             if not _is_placeholder(v)][:5] or _concrete_fallbacks(scene)[:3]
    prog = _ease_out(min(max(t - 0.1, 0) / max(duration * 0.85, 1.5), 1.0))
    stage_w = (x1 - x0) * 2.2
    cam_x = (stage_w - (x1 - x0)) * prog
    ground = y1 - 90
    navy = (15, 23, 42)
    guide = (203, 213, 225)
    # 地面（ダーク反転時も読めるよう固定の淡色帯＋濃紺ライン）
    draw.rectangle([x0, ground, x1, y1 - 8], fill=(241, 245, 249))
    draw.line([x0, ground, x1, ground], fill=navy, width=6)
    # 薄グレーの縦ガイド線（パララックスで半分の速度）
    for k in range(17):
        wx = x0 + k * stage_w / 16 - cam_x * 0.5
        if x0 - 40 < wx < x1 + 40:
            draw.line([wx, y0 + 24, wx, ground],
                      fill=guide + (110,), width=3)
    # 目印の看板（items）＋チェックポイントのピン/旗
    n = max(len(items), 1)
    for i, label in enumerate(items):
        wx = x0 + stage_w * (i + 0.7) / (n + 0.4) - cam_x
        if not (x0 - 40 < wx < x1 + 40):
            continue
        passed = wx < x0 + (x1 - x0) * 0.30
        s_alpha = max(0.0, min(1.0, (x1 - wx) / 260.0))
        if passed:
            s_alpha = min(max(s_alpha, 0.85), 0.92)
        if s_alpha <= 0:
            continue
        # ガイド線（チェックポイント位置）
        draw.line([wx, y0 + 24, wx, ground],
                  fill=_fade_color(guide, s_alpha), width=4)
        # 支柱＋旗（通過済み=ブルー / 未通過=グレー）
        flag_col = (37, 99, 235) if passed else (148, 163, 184)
        draw.line([wx, ground, wx, ground - 360],
                  fill=_fade_color(navy, s_alpha), width=10)
        draw.polygon([(wx, ground - 360), (wx + 74, ground - 330),
                      (wx, ground - 300)],
                     fill=_fade_color(flag_col, s_alpha))
        draw.ellipse([wx - 16, ground - 16, wx + 16, ground + 16],
                     fill=_fade_color(flag_col, s_alpha),
                     outline=_fade_color(navy, s_alpha), width=4)
        # 看板: 白背景＋濃紺枠線＋濃紺文字を明示固定（テーマ非依存）。
        # フェードで黒塗り・灰色に見えないよう不透明度の下限を設ける
        # （2026-12-12: 黒塗り看板バグ修正）。
        bw = 340
        bx0 = max(x0 + 8, min(wx - bw / 2, x1 - bw - 8))
        by0, by1 = ground - 500, ground - 372
        sign_alpha = max(s_alpha, 0.96)
        draw.rounded_rectangle([bx0, by0, bx0 + bw, by1], radius=20,
                               fill=_fade_color((255, 255, 255), sign_alpha),
                               outline=_fade_color(navy, sign_alpha), width=6)
        font, lines, size = fit_text(draw, label, bw - 36, 2, 52,
                                     POINT_MIN_SIZE, "black")
        total_h = len(lines) * int(size * 1.28)
        ty = by0 + ((by1 - by0) - total_h) / 2
        for line in lines:
            w = text_w(draw, line, font)
            draw_label(draw, (bx0 + (bw - w) / 2, ty), line, size,
                       _fade_color(navy, sign_alpha), weight="black",
                       kind="point")
            ty += int(size * 1.28)
    # 進むダラけ君（画面内では左寄り固定、脚は歩行アニメ）
    speaker = infer_speaker(scene, index)
    _emo = infer_emotion(scene)
    draw_stick_anim(draw, x0 + (x1 - x0) * 0.30, ground, 260,
                    "tired" if _emo in ("sad", "angry") else "walk", t,
                    face="troubled" if _emo in ("sad", "angry")
                    else "happy" if prog > 0.85 else "normal",
                    character="dara", speaking=(speaker == "darake"))
    # 進捗バー
    draw.rounded_rectangle([x0 + 20, y1 - 58, x1 - 20, y1 - 26],
                           radius=16, fill=(226, 232, 240))
    draw.rounded_rectangle([x0 + 20, y1 - 58,
                            x0 + 20 + (x1 - x0 - 40) * prog, y1 - 26],
                           radius=16, fill=(37, 99, 235))

def _chart_unit_metric(scene):
    """グラフの単位・指標名（台本指定がある場合のみ。推測表示しない）。"""
    unit = str(scene.get("chart_unit") or "").strip()
    metric = str(scene.get("chart_metric") or "").strip()
    return unit, metric


def _draw_chart_metric(draw, scene, box):
    """指標名（＋単位）をグラフ上部に明記する。未指定なら何も描かない。"""
    unit, metric = _chart_unit_metric(scene)
    if not metric and not unit:
        return
    x0, y0, x1, y1 = box
    text = metric + (f"（{unit}）" if unit and unit not in metric else "")
    draw_text_safe(draw, text, (x0 + 8, y0 + 2, x1 - 8, y0 + 58),
                   SUBINK, 48, align="left", weight="bold",
                   min_size=LABEL_MIN_SIZE, kind="label")


def draw_chart_pillow(draw, scene, box, progress=1.0):
    """Pillow製グラフ（bar/line/pie）。progress 0→1 でアニメーション。"""
    x0, y0, x1, y1 = box
    kind = (scene.get("chart_kind") or "bar").lower()
    labels = [str(v) for v in (scene.get("chart_labels") or [])][:7]
    values = []
    for v in (scene.get("chart_values") or [])[:7]:
        try:
            values.append(float(v))
        except (TypeError, ValueError):
            values.append(0.0)
    if not labels or not values:
        # 出典のない数字を捏造しない: 要点テキスト図解へ落とす
        draw_statement_light(draw, scene, box)
        return
    n = min(len(labels), len(values))
    labels, values = labels[:n], values[:n]
    _unit, _metric = _chart_unit_metric(scene)
    _draw_chart_metric(draw, scene, box)
    if _metric or _unit:
        y0 += 62
    p = max(0.0, min(1.0, progress))
    ease = 1 - (1 - p) ** 3

    def _calpha(i):
        # 要素 i の出現フェード（progress 連動、読み順に等間隔）
        start = 0.85 * i / max(n, 1)
        raw = _ease_out((p - start) / 0.08)
        if i + 1 < n:
            nxt = _ease_out((p - 0.85 * (i + 1) / max(n, 1)) / 0.08)
            return raw, raw * (1.0 - 0.42 * nxt)
        return raw, raw
    cols = [BLUE, (203, 213, 225), RED, (96, 165, 250),
            (148, 163, 184), (191, 219, 254), (100, 116, 139)]
    f_val = get_font(84, "num")
    f_lab = get_font(LABEL_MIN_SIZE, "bold")
    if kind == "pie":
        total = sum(values) or 1.0
        cx, cy = (x0 + x1) // 2 - 170, (y0 + y1) // 2
        r = min(x1 - x0, y1 - y0) // 2 - 30
        start = -90.0
        for i, v in enumerate(values):
            sweep = 360.0 * v / total
            raw, alpha = _calpha(i)
            draw_sweep = sweep * raw
            if draw_sweep > 0.5:
                draw.pieslice([cx - r, cy - r, cx + r, cy + r],
                              start=start, end=start + draw_sweep,
                              fill=_fade_color(cols[i % len(cols)], alpha),
                              outline=_fade_color(WHITE, alpha), width=3)
            start += sweep
        ly = y0 + 30
        for i, lab in enumerate(labels):
            raw, alpha = _calpha(i)
            pie_txt = f"{lab} {values[i]:g}{_unit}"
            pfont, plines, _psz = fit_text(draw, pie_txt, 246, 2, 44,
                                           LABEL_MIN_SIZE, "bold")
            if alpha > 0:
                draw.rectangle([x1 - 300, ly + 6, x1 - 268, ly + 38],
                               fill=_fade_color(cols[i % len(cols)], alpha))
                for _pl in plines:
                    draw_label(draw, (x1 - 254, ly), _pl, _psz,
                               _fade_color(INK, alpha),
                               weight="bold", kind="label")
                    ly += 52
            else:
                ly += 52 * len(plines)
            ly += 10
    elif kind == "line":
        gx0, gy0, gx1, gy1 = x0 + 30, y0 + 30, x1 - 30, y1 - 130
        vmax = max(values) or 1.0
        draw.line([gx0, gy0, gx0, gy1], fill=SUBINK, width=4)
        draw.line([gx0, gy1, gx1, gy1], fill=SUBINK, width=4)
        pts = []
        total_seg = max(n - 1, 1)
        upto = ease * total_seg
        for i, v in enumerate(values):
            px = gx0 + (gx1 - gx0) * i / total_seg
            py = gy1 - (gy1 - gy0) * v / vmax
            if i < upto:
                pts.append((px, py))
            elif i - 1 < upto:
                frac = upto - (i - 1)
                pv = values[i - 1]
                py_prev = gy1 - (gy1 - gy0) * pv / vmax
                px_prev = gx0 + (gx1 - gx0) * (i - 1) / total_seg
                pts.append((px_prev + (px - px_prev) * frac,
                            py_prev + (py - py_prev) * frac))
                break
            else:
                break
        if len(pts) >= 2:
            draw.line(pts, fill=BLUE, width=8)
        for (px, py) in pts:
            draw.ellipse([px - 11, py - 11, px + 11, py + 11],
                         fill=GOLD, outline=INK, width=3)
        for i, lab in enumerate(labels):
            raw, alpha = _calpha(i)
            if alpha <= 0:
                continue
            px = gx0 + (gx1 - gx0) * i / total_seg
            lfont, llines, _lsz = fit_text(draw, lab, 280, 2, 44,
                                           LABEL_MIN_SIZE, "bold")
            ly = gy1 + 14
            for lab2 in llines:
                w = text_w(draw, lab2, lfont)
                tx = max(x0, min(px - w / 2, x1 - w))
                draw_label(draw, (tx, ly), lab2, _lsz,
                           _fade_color(INK, alpha), weight="bold",
                           kind="label")
                ly += 52
    else:  # bar
        gx0, gy1 = x0 + 30, y1 - 130
        vmax = max(values) or 1.0
        slot = (x1 - x0 - 60) / n
        for i, v in enumerate(values):
            raw, alpha = _calpha(i)
            if raw <= 0:
                continue
            bh = (y1 - y0 - 260) * (v / vmax) * raw  # 値ラベル帯を上に確保
            bx = gx0 + slot * i + slot * 0.16
            bw = slot * 0.68
            if bh > 4:
                draw.rounded_rectangle(
                    [bx, gy1 - bh, bx + bw, gy1],
                    radius=int(min(36, bw * 0.16)),
                    fill=_fade_color(cols[i % len(cols)], alpha))
                draw.rectangle([bx, gy1 - min(bh, 36), bx + bw, gy1],
                               fill=_fade_color(cols[i % len(cols)], alpha))
            txt = f"{v:g}{_unit}"
            w = text_w(draw, txt, f_val)
            tx = max(x0, min(bx + (bw - w) / 2, x1 - w))
            draw_label(draw, (tx, max(y0, gy1 - bh - 104)), txt, 84,
                       _fade_color(INK, alpha), weight="num", kind="heading")
            lfont, llines, _lsz = fit_text(draw, labels[i],
                                           max(140, slot - 16), 2,
                                           44, LABEL_MIN_SIZE, "bold")
            ly = gy1 + 14
            for lab in llines:
                w = text_w(draw, lab, lfont)
                tx = max(x0, min(bx + (slot * 0.64 - w) / 2, x1 - w))
                draw_label(draw, (tx, ly), lab, _lsz,
                           _fade_color(INK, alpha), weight="bold",
                           kind="label")
                ly += 52
        draw.line([gx0 - 10, gy1, x1 - 20, gy1], fill=INK, width=4)


def draw_scene_reenact(draw, scene, box):
    """あるあるシーン再現図: 2人の棒人間＋対比吹き出し。

    「表面」「心の声」のラベルは描かない（2026-12-12 ユーザー指摘）。
    吹き出しはテキスト実測幅に合わせ、空の灰色枠を出さない。
    キャラは常にダラけ君1人・博士1人の計2人のみ（呼び出し側でも
    隅キャラを重ねない）。テキストは枠内に収まるよう自動調整する。
    """
    x0, y0, x1, y1 = box
    # 背景は薄い楕円スポットのみ（office等の空枠は出さない）
    draw.ellipse([x0 + (x1 - x0) * 0.08, y0 + 30,
                  x1 - (x1 - x0) * 0.08, y1 - 60],
                 fill=_blend(BG_TOP, (219, 234, 254), 0.45))
    fig_h = (y1 - y0) * 0.52
    fig_top = y0 + (y1 - y0) * 0.30
    _ground = fig_top + fig_h
    _emo = infer_emotion(scene)
    _d_act = "tired" if _emo in ("sad", "angry") else \
        "surprise" if _emo == "shock" else "question"
    _d_face = "troubled" if _emo in ("sad", "angry") else \
        "surprise" if _emo == "shock" else "question"
    draw_stick_anim(draw, x0 + (x1 - x0) * 0.28, _ground, fig_h * 0.82,
                    _d_act, 1.0, flip=1, character="dara", face=_d_face,
                    speaking=(infer_speaker(scene, 0) == "darake"))
    draw_stick_anim(draw, x0 + (x1 - x0) * 0.74, _ground, fig_h * 0.82,
                    "point", 1.0, flip=-1, character="hack",
                    face="normal" if _emo in ("sad", "angry", "shock")
                    else "happy",
                    speaking=(infer_speaker(scene, 0) == "hack"))

    def _bubble(text, alpha, dy, anchor_x, top_y, fill, outline, ink,
                align_right=False, tail_up=False):
        if not text or alpha <= 0:
            return
        max_w = (x1 - x0) * 0.58
        font, lines, size = fit_text(draw, text, max_w - 48, 2, 54,
                                     POINT_MIN_SIZE, "round")
        text_w_max = max((text_w(draw, ln, font) for ln in lines),
                         default=0)
        bw = min(max_w, text_w_max + 52)
        bh = len(lines) * int(size * 1.3) + 30
        bx0 = anchor_x - bw if align_right else anchor_x
        bx0 = max(x0 + 16, min(bx0, x1 - bw - 16))
        by0 = max(y0 + 8, min(top_y + dy, y1 - bh - 8))
        draw.rounded_rectangle([bx0, by0, bx0 + bw, by0 + bh], radius=22,
                               fill=_fade_color(fill, alpha),
                               outline=_fade_color(outline, alpha), width=4)
        # 尻尾（キャラ方向の三角）
        tail_x = bx0 + bw * (0.72 if align_right else 0.28)
        if tail_up:
            draw.polygon([(tail_x - 16, by0 + 4), (tail_x + 16, by0 + 4),
                          (tail_x, by0 - 20)],
                         fill=_fade_color(fill, alpha))
        else:
            draw.polygon([(tail_x - 16, by0 + bh - 4),
                          (tail_x + 16, by0 + bh - 4),
                          (tail_x, by0 + bh + 20)],
                         fill=_fade_color(fill, alpha))
        ty = by0 + 14
        for line in lines:
            w = text_w(draw, line, font)
            draw_label(draw, (bx0 + (bw - w) / 2, ty), line, size,
                       _fade_color(ink, alpha), weight="round",
                       kind="point")
            ty += int(size * 1.3)

    surface = str(scene.get("surface_text") or "").strip()
    if surface == "仕組みを知る":
        surface = ""
    _bubble(surface, _elem_alpha(scene, 0, 2), _elem_slide(scene, 0, 2),
            x0 + 26, y0 + 14, (255, 255, 255), (15, 23, 42), (15, 23, 42))
    inner = str(scene.get("inner_text") or "").strip()
    if inner == "仕組みを知る":
        inner = ""
    _bubble(inner, _elem_alpha(scene, 1, 2), _elem_slide(scene, 1, 2),
            x1 - 26, y1 - 150, (239, 246, 255), (239, 68, 68),
            (185, 28, 28), align_right=True, tail_up=True)

def draw_diagram(img, draw, scene, box, workdir, theme_seed=""):
    dtype = (scene.get("diagram_type") or "flow").lower()
    if dtype == "steps":
        draw_flow_light(draw, scene, box, steps_mode=True)
    elif dtype == "number":
        draw_number_light(draw, scene, box)
    elif dtype == "map":
        draw_map_light(draw, scene, box, theme_seed)
    elif dtype == "chart":
        draw_chart_pillow(draw, scene, box, _reveal_progress(scene))
    elif dtype == "iso":
        draw_iso(draw, scene, box)
    elif dtype == "section":
        draw_section(draw, scene, box)
    elif dtype == "timeline":
        draw_timeline(draw, scene, box)
    elif dtype == "scene":
        draw_scene_reenact(draw, scene, box)
    elif dtype == "text":
        draw_statement_light(draw, scene, box)
    else:
        draw_flow_light(draw, scene, box, steps_mode=False)


# ---------------------------------------------------------------- 安全テキスト
FRAME_TEXT_BOXES = []  # 検証用: 直近フレームの文字インク範囲
FRAME_TEXT_META = []   # 検証用: {box, size, kind, text}（字幕は kind=subtitle）
FRAME_FIGURE_BOXES = []  # 検証用: {box, kind} 棒人間/モチーフ/図解の占有範囲


def _record_text_ink(box, size, kind, text):
    FRAME_TEXT_BOXES.append(tuple(box))
    FRAME_TEXT_META.append({"box": tuple(box), "size": int(size),
                            "kind": kind, "text": str(text)[:40]})


def _record_figure(box, kind, character=None, ink=None):
    FRAME_FIGURE_BOXES.append({"box": tuple(box), "kind": kind,
                               "character": character, "ink": ink})


def draw_label(draw, xy, text, size, fill, weight="bold", stroke=0,
               stroke_fill=None, kind="label"):
    """図解内ラベル等を描き、インク範囲とフォントサイズを記録する。"""
    text = str(text or "")
    if not text:
        return 0
    size = max(int(size), LABEL_MIN_SIZE)
    font = get_font(size, weight)
    bbox = draw.textbbox(xy, text, font=font, stroke_width=stroke)
    if weight == "heading":
        w = draw_tracked_text(draw, xy, text, font, size, fill,
                              stroke=stroke, stroke_fill=stroke_fill)
        bbox = (xy[0], bbox[1], xy[0] + w, bbox[3])
    else:
        draw.text(xy, text, font=font, fill=fill, stroke_width=stroke,
                  stroke_fill=stroke_fill)
    _record_text_ink(bbox, size, kind, text)
    return size


def draw_text_safe(draw, text, box, fill, max_size, weight="black",
                   align="center", stroke=0, stroke_fill=None, max_lines=1,
                   min_size=LABEL_MIN_SIZE, kind="label"):
    """box を画面安全域（端から80px）にクランプし、実測で収まる文字を描く。

    フォントは min_size 未満に縮めず、折り返し・短縮で枠内に収める。
    インク範囲と実使用サイズを記録する（重なり・下限の検証用）。
    """
    text = str(text or "").strip()
    if not text:
        return 0
    x0, y0, x1, y1 = box
    x0 = max(SAFE_MARGIN, min(x0, WIDTH - SAFE_MARGIN - 40))
    x1 = min(WIDTH - SAFE_MARGIN, max(x1, x0 + 40))
    y0 = max(SAFE_MARGIN, min(y0, HEIGHT - SAFE_MARGIN - 30))
    y1 = min(HEIGHT - SAFE_MARGIN, max(y1, y0 + 30))
    font, lines, size = fit_text(draw, text, x1 - x0 - stroke * 2,
                                 max_lines, max_size, min_size, weight)
    # 高さ方向も収める（下限未満には縮めない）
    while size > min_size and int(size * 1.28) * len(lines) > (y1 - y0):
        size = max(min_size, size - 4)
        font, lines, size = fit_text(draw, text, x1 - x0 - stroke * 2,
                                     max_lines, size, min_size, weight)
    line_h = int(size * 1.28)
    total_h = line_h * len(lines)
    ty = y0 + max(0, (y1 - y0 - total_h) / 2)
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font, stroke_width=stroke)
        if weight == "heading":
            tw = tracked_text_w(draw, line, font, size)
        else:
            tw = bbox[2] - bbox[0]
        if align == "left":
            x = x0 - bbox[0]
        elif align == "right":
            x = x1 - tw - bbox[0]
        else:
            x = x0 + (x1 - x0 - tw) / 2 - bbox[0]
        y = ty - bbox[1]
        if weight == "heading":
            draw_tracked_text(draw, (x, y), line, font, size, fill,
                              stroke=stroke, stroke_fill=stroke_fill)
        else:
            draw.text((x, y), line, font=font, fill=fill,
                      stroke_width=stroke, stroke_fill=stroke_fill)
        _record_text_ink((x + bbox[0], y + bbox[1],
                          x + bbox[0] + tw, y + bbox[3]), size, kind, line)
        ty += line_h
    return size


# ---------------------------------------------------------------- モチーフ
# テーマ固有イラストを Pillow で大きくカラフルに描くライブラリ。
MOTIFS = ["cake", "smartphone", "clock", "brain", "money", "bed",
          "coffee", "game", "book", "timer", "mirror", "scale",
          "calendar", "battery", "rocket", "plant", "magnet", "trophy"]

_MOTIF_KEYWORDS = [
    ("cake", ["ケーキ", "スイーツ", "ご褒美", "甘い", "お菓子", "デザート"]),
    ("smartphone", ["スマホ", "スマートフォン", "通知", "SNS", "スクロール",
                    "動画アプリ", "ショート動画"]),
    ("clock", ["朝起き", "目覚まし", "寝坊", "遅刻", "時間管理", "早起き"]),
    ("timer", ["タイマー", "5分", "集中力", "ポモドーロ", "締切", "期限"]),
    ("money", ["お金", "給料", "貯金", "節約", "買い物", "浪費", "ボーナス",
               "報酬", "お札"]),
    ("bed", ["睡眠", "寝る", "眠い", "夜更かし", "ベッド", "布団", "疲労"]),
    ("coffee", ["コーヒー", "カフェイン", "カフェ"]),
    ("game", ["ゲーム", "プレイ", "レベル", "クエスト"]),
    ("book", ["勉強", "読書", "本", "暗記", "試験", "テスト", "資格"]),
    ("mirror", ["鏡", "見た目", "外見", "印象", "髪型", "服装"]),
    ("scale", ["決断", "選択", "比較", "天秤", "迷い", "優先順位"]),
    ("calendar", ["カレンダー", "予定", "計画表", "スケジュール", "三日坊主",
                  "毎日", "継続", "記録"]),
    ("battery", ["充電", "エネルギー", "消耗", "回復", "体力", "疲れ"]),
    ("rocket", ["スタート", "加速", "勢い", "一気に", "初速", "ロケット"]),
    ("plant", ["育てる", "成長", "芽", "積み重ね", "少しずつ", "植物"]),
    ("magnet", ["引き寄せ", "誘惑", "つい見てしまう", "磁石", "吸い寄せ"]),
    ("trophy", ["達成", "成功", "優勝", "目標達成", "ご褒美の先", "トロフィー"]),
    ("brain", ["脳", "心理", "やる気", "先延ばし", "習慣", "モチベーション",
               "完璧主義", "意志", "メンタル"]),
]


def infer_motif(obj):
    """data / scene からモチーフを決める。motif指定→キーワード→brain。"""
    if not isinstance(obj, dict):
        return "brain"
    m = str(obj.get("motif") or "").lower()
    if m in MOTIFS:
        return m
    text = " ".join(str(obj.get(k) or "") for k in
                    ("theme", "title", "sub_topic", "thumb_top",
                     "thumb_bottom", "heading", "display_text",
                     "emphasis", "visual_title"))
    text += " " + " ".join(str(p) for p in (obj.get("points") or []))
    for motif, words in _MOTIF_KEYWORDS:
        if any(w in text for w in words):
            return motif
    return "brain"


def _sparkles(draw, cx, cy, size, t, col=(245, 158, 11)):
    for k in range(6):
        ang = k * math.pi / 3 + t * 0.7
        px = cx + math.cos(ang) * size * 0.58
        py = cy + math.sin(ang) * size * 0.46
        s = size * (0.035 + 0.012 * math.sin(t * 4 + k * 1.7))
        draw.polygon([(px, py - s), (px + s * 0.35, py - s * 0.35),
                      (px + s, py), (px + s * 0.35, py + s * 0.35),
                      (px, py + s), (px - s * 0.35, py + s * 0.35),
                      (px - s, py), (px - s * 0.35, py - s * 0.35)], fill=col)


_UNIFIED_VIDEO = True  # サムネ描画中だけ False（サムネ配色は変更しない）


def _unify_motif_colors(layer):
    """モチーフの原色（緑/ピンク/黄色等）を統一パレットへ寄せる。

    赤系はコーラルレッド、青系はブルー、その他は明度に応じた
    ブルー/グレー階調にする。アルファは保持。
    """
    import numpy as np
    from PIL import Image
    arr = np.asarray(layer).astype(np.int16)
    if arr.ndim != 3 or arr.shape[2] < 4:
        return layer
    r, g, b, a = arr[..., 0], arr[..., 1], arr[..., 2], arr[..., 3]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    sat = mx - mn
    lum = (r * 3 + g * 6 + b) // 10
    out = arr.copy()
    mask = (a > 0) & (sat > 42)
    redish = mask & (r > g + 28) & (r > b + 28)
    blueish = mask & ~redish & (b >= g - 12) & (b >= r - 12)
    other = mask & ~redish & ~blueish
    # 赤系→コーラル階調
    for ch, base in enumerate((239, 68, 68)):
        out[..., ch] = np.where(redish,
                                np.clip(base * (lum + 90) // 220, 0, 255),
                                out[..., ch])
    # 青系→ブルー階調
    for ch, base in enumerate((37, 99, 235)):
        out[..., ch] = np.where(blueish,
                                np.clip(base * (lum + 110) // 240, 0, 255),
                                out[..., ch])
    # その他（緑/黄/ピンク/紫/橙）→ 明度でブルー/グレー
    gray = np.clip(lum, 30, 235)
    for ch, base in enumerate((100, 116, 139)):
        out[..., ch] = np.where(other,
                                np.clip((gray + base) // 2, 0, 255),
                                out[..., ch])
    return Image.fromarray(out.astype("uint8"), "RGBA")


def draw_motif(draw, motif, cx, cy, size, t=0.0, bulb=True):
    if _UNIFIED_VIDEO and getattr(draw, "_image", None) is not None \
            and draw._image.mode == "RGBA":
        from PIL import Image, ImageDraw
        layer = Image.new("RGBA", draw._image.size, (0, 0, 0, 0))
        _draw_motif_raw(ImageDraw.Draw(layer, "RGBA"), motif, cx, cy,
                        size, t, bulb=bulb)
        draw._image.alpha_composite(_unify_motif_colors(layer))
        return
    _draw_motif_raw(draw, motif, cx, cy, size, t, bulb=bulb)


def _draw_motif_raw(draw, motif, cx, cy, size, t=0.0, bulb=True):
    """モチーフイラストを中心(cx,cy)・幅sizeで大きく描く。tで微アニメ。"""
    if motif not in MOTIFS:
        motif = "brain"
    cy = cy + math.sin(t * 2.2) * size * 0.012  # ふわっと上下
    w = size
    ol = max(6, int(size * 0.022))  # 太い輪郭
    ink = (17, 24, 39)
    if not _UNIFIED_VIDEO:
        _sparkles(draw, cx, cy, size, t)
    # 占有範囲（本体＋きらめき）を記録。テキストゾーンと分離する前提。
    _record_figure((cx - size * 0.60, cy - size * 0.56,
                    cx + size * 0.60, cy + size * 0.56), "motif")

    if motif == "cake":  # イチゴのショートケーキ
        # 皿
        draw.ellipse([cx - w * 0.52, cy + w * 0.30, cx + w * 0.52,
                      cy + w * 0.46], fill=(219, 234, 254), outline=ink, width=ol)
        # スポンジ層
        draw.rounded_rectangle([cx - w * 0.42, cy - w * 0.02, cx + w * 0.42,
                                cy + w * 0.34], radius=int(w * 0.05),
                               fill=(253, 224, 171), outline=ink, width=ol)
        draw.rectangle([cx - w * 0.42, cy + w * 0.13, cx + w * 0.42,
                        cy + w * 0.20], fill=(252, 165, 165))
        # 生クリーム（上部＋垂れ）
        draw.rounded_rectangle([cx - w * 0.44, cy - w * 0.16, cx + w * 0.44,
                                cy + w * 0.04], radius=int(w * 0.07),
                               fill=(255, 255, 255), outline=ink, width=ol)
        for k in range(7):
            dx = cx - w * 0.36 + k * w * 0.12
            dl = w * (0.05 + 0.035 * ((k * 37) % 3) / 2)
            draw.ellipse([dx - w * 0.045, cy - w * 0.01, dx + w * 0.045,
                          cy - w * 0.01 + dl], fill=(255, 255, 255))
            draw.arc([dx - w * 0.045, cy - w * 0.01 + dl - w * 0.09,
                      dx + w * 0.045, cy - w * 0.01 + dl],
                     start=0, end=180, fill=ink, width=max(3, ol - 3))
        # イチゴ3個
        for dx, dy, sc in ((-0.26, -0.20, 1.0), (0.0, -0.26, 1.2),
                           (0.26, -0.20, 1.0)):
            sx, sy, sr = cx + dx * w, cy + dy * w, w * 0.085 * sc
            draw.polygon([(sx - sr * 0.92, sy - sr * 0.25),
                          (sx + sr * 0.92, sy - sr * 0.25),
                          (sx, sy + sr * 1.05)], fill=(239, 68, 68),
                         outline=ink, width=max(4, ol - 2))
            draw.ellipse([sx - sr, sy - sr * 0.95, sx + sr, sy + sr * 0.25],
                         fill=(239, 68, 68), outline=ink, width=max(4, ol - 2))
            for ox, oy in ((-0.4, -0.3), (0.35, -0.45), (0, 0.15),
                           (-0.3, 0.35), (0.3, 0.3)):
                draw.ellipse([sx + ox * sr - sr * 0.07, sy + oy * sr - sr * 0.07,
                              sx + ox * sr + sr * 0.07, sy + oy * sr + sr * 0.07],
                             fill=(254, 202, 202))
            for a in (-0.7, 0, 0.7):  # 葉
                draw.polygon([(sx, sy - sr * 0.85),
                              (sx + math.sin(a) * sr * 1.1,
                               sy - sr * 0.85 - math.cos(a) * sr * 0.55),
                              (sx + math.sin(a + 0.5) * sr * 0.7,
                               sy - sr * 0.7)], fill=(22, 163, 74))
            draw.ellipse([sx - sr * 0.45, sy - sr * 0.55, sx - sr * 0.1,
                          sy - sr * 0.15], fill=(254, 202, 202))
        # ろうそく＋炎（揺れる）
        candle_x = cx + w * 0.145
        fx = candle_x + math.sin(t * 6) * w * 0.012
        draw.rectangle([candle_x - w * 0.025, cy - w * 0.34,
                        candle_x + w * 0.025, cy - w * 0.22],
                       fill=(147, 197, 253), outline=ink,
                       width=max(3, ol - 3))
        draw.ellipse([fx - w * 0.035, cy - w * 0.47, fx + w * 0.035,
                      cy - w * 0.34], fill=(245, 158, 11), outline=ink,
                     width=max(3, ol - 3))
        draw.ellipse([fx - w * 0.016, cy - w * 0.42, fx + w * 0.016,
                      cy - w * 0.35], fill=(254, 240, 138))

    elif motif == "smartphone":
        pw, ph = w * 0.46, w * 0.88
        draw.rounded_rectangle([cx - pw / 2, cy - ph / 2, cx + pw / 2,
                                cy + ph / 2], radius=int(w * 0.07),
                               fill=(15, 23, 42), outline=ink, width=ol)
        draw.rounded_rectangle([cx - pw / 2 + w * 0.035, cy - ph / 2 + w * 0.05,
                                cx + pw / 2 - w * 0.035, cy + ph / 2 - w * 0.05],
                               radius=int(w * 0.05), fill=(219, 234, 254))
        draw.rounded_rectangle([cx - w * 0.07, cy - ph / 2 + w * 0.07,
                                cx + w * 0.07, cy - ph / 2 + w * 0.115],
                               radius=int(w * 0.02), fill=(15, 23, 42))
        cols = [(239, 68, 68), (245, 158, 11), (16, 185, 129),
                (59, 130, 246), (168, 85, 247), (244, 114, 182)]
        for i in range(6):  # アプリ風アイコン
            ax = cx - w * 0.115 + (i % 3) * w * 0.115
            ay = cy - w * 0.20 + (i // 3) * w * 0.17
            r = w * 0.042
            draw.rounded_rectangle([ax - r, ay - r, ax + r, ay + r],
                                   radius=int(r * 0.45), fill=cols[i])
        # 通知バナー（点滅）
        if (t % 2.0) < 1.5:
            by = cy + w * 0.10
            draw.rounded_rectangle([cx - pw / 2 + w * 0.05, by,
                                    cx + pw / 2 - w * 0.05, by + w * 0.13],
                                   radius=int(w * 0.035), fill=(255, 255, 255),
                                   outline=ink, width=max(3, ol - 3))
            draw.ellipse([cx - pw / 2 + w * 0.075, by + w * 0.03,
                          cx - pw / 2 + w * 0.145, by + w * 0.10],
                         fill=(239, 68, 68))
            draw.line([cx - pw / 2 + w * 0.17, by + w * 0.045,
                       cx + pw / 2 - w * 0.09, by + w * 0.045],
                      fill=(100, 116, 139), width=max(4, ol - 2))
            draw.line([cx - pw / 2 + w * 0.17, by + w * 0.085,
                       cx + pw / 2 - w * 0.15, by + w * 0.085],
                      fill=(203, 213, 225), width=max(4, ol - 2))
        dr = w * 0.075 * (1 + 0.12 * math.sin(t * 7))  # 通知バッジ
        draw.ellipse([cx + pw / 2 - dr, cy - ph / 2 - dr,
                      cx + pw / 2 + dr, cy - ph / 2 + dr],
                     fill=(239, 68, 68), outline=(255, 255, 255), width=ol)
        f = get_font(int(w * 0.085), "black")
        draw.text((cx + pw / 2 - text_w(draw, "9", f) / 2,
                   cy - ph / 2 - w * 0.052), "9", font=f, fill=(255, 255, 255))

    elif motif in ("clock", "timer"):
        r = w * 0.40
        if motif == "clock":  # 目覚ましベル＋脚
            for sgn in (-1, 1):
                bx, by = cx + sgn * r * 0.78, cy - r * 0.92
                draw.pieslice([bx - r * 0.42, by - r * 0.42, bx + r * 0.42,
                               by + r * 0.42],
                              start=180 if sgn < 0 else 270,
                              end=360 if sgn < 0 else 90,
                              fill=(250, 204, 21), outline=ink, width=ol)
                draw.line([cx + sgn * r * 0.62, cy + r * 0.82,
                           cx + sgn * r * 0.85, cy + r * 1.22],
                          fill=ink, width=ol + 2)
            ring = math.sin(t * 22) * w * 0.008 if (t % 3.0) < 0.8 else 0
            cx += ring
        else:  # ストップウォッチのボタン
            draw.rectangle([cx - w * 0.045, cy - r - w * 0.13,
                            cx + w * 0.045, cy - r - w * 0.03],
                           fill=(100, 116, 139), outline=ink, width=ol)
            draw.rounded_rectangle([cx - w * 0.11, cy - r - w * 0.19,
                                    cx + w * 0.11, cy - r - w * 0.11],
                                   radius=int(w * 0.03), fill=(239, 68, 68),
                                   outline=ink, width=ol)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255),
                     outline=(239, 68, 68) if motif == "clock" else ink,
                     width=ol + 5)
        for k in range(12):  # 目盛り
            ang = k * math.pi / 6
            big = k % 3 == 0
            r1 = r * (0.78 if big else 0.86)
            draw.line([cx + math.cos(ang) * r1, cy + math.sin(ang) * r1,
                       cx + math.cos(ang) * r * 0.93,
                       cy + math.sin(ang) * r * 0.93],
                      fill=ink, width=ol if big else max(3, ol - 3))
        if motif == "clock":
            ha = math.radians(305)   # 7時
            ma = math.radians(-90 + (t * 6) % 360 * 0.05)
        else:
            ha = math.radians(-90 + (t * 30) % 360)
            ma = math.radians(-90 + (t * 360) % 360)
        draw.line([cx, cy, cx + math.cos(ha) * r * 0.52,
                   cy + math.sin(ha) * r * 0.52], fill=ink, width=ol + 4)
        draw.line([cx, cy, cx + math.cos(ma) * r * 0.78,
                   cy + math.sin(ma) * r * 0.78], fill=RED,
                  width=ol)
        draw.ellipse([cx - r * 0.09, cy - r * 0.09, cx + r * 0.09,
                      cy + r * 0.09], fill=ink)

    elif motif == "brain":
        r = w * 0.42
        pts = []
        for k in range(48):  # 雲形ブロブ
            ang = 2 * math.pi * k / 48
            rr = r * (0.94 + 0.06 * math.sin(ang * 5 + 1.2)
                      + 0.03 * math.sin(ang * 9))
            pts.append((cx + math.cos(ang) * rr * 1.12,
                        cy + math.sin(ang) * rr * 0.88))
        draw.polygon(pts, fill=(249, 168, 212), outline=(190, 24, 93),
                     width=ol + 2)
        draw.line([cx, cy - r * 0.72, cx, cy + r * 0.72],
                  fill=(190, 24, 93), width=ol)
        for sgn in (-1, 1):  # 脳ミソ曲線
            for k in range(3):
                yy = cy - r * 0.42 + k * r * 0.42
                draw.arc([cx + sgn * r * 0.18 - r * 0.34, yy - r * 0.24,
                          cx + sgn * r * 0.18 + r * 0.34, yy + r * 0.24],
                         start=300 if sgn > 0 else 120,
                         end=120 if sgn > 0 else 300,
                         fill=(219, 39, 119), width=max(4, ol - 2))
        if bulb:  # ひらめき電球（サムネEでは輪っかに見えるため消せる）
            pulse = 1 + 0.05 * math.sin(t * 3.4)
            bx, by, br = cx + r * 0.98, cy - r * 1.02, w * 0.072 * pulse
            draw.ellipse([bx - br, by - br, bx + br, by + br],
                         fill=(250, 204, 21), outline=ink, width=ol)
            draw.rectangle([bx - br * 0.4, by + br * 0.9, bx + br * 0.4,
                            by + br * 1.35], fill=(100, 116, 139),
                           outline=ink, width=max(3, ol - 3))

    elif motif == "money":
        bw, bh = w * 0.86, w * 0.46
        for dy, col in ((w * 0.10, (134, 239, 172)), (0, (187, 247, 208))):
            draw.rounded_rectangle([cx - bw / 2, cy - bh / 2 + dy,
                                    cx + bw / 2, cy + bh / 2 + dy],
                                   radius=int(w * 0.04), fill=col,
                                   outline=(22, 101, 52), width=ol)
        draw.ellipse([cx - w * 0.15, cy - w * 0.15, cx + w * 0.15,
                      cy + w * 0.15], outline=(22, 101, 52), width=ol)
        f = get_font(int(w * 0.20), "black")
        draw.text((cx - text_w(draw, "¥", f) / 2, cy - w * 0.135), "¥",
                  font=f, fill=(22, 101, 52))
        for dx, dy, rr in ((-0.40, 0.30, 0.13), (0.38, 0.32, 0.15),
                           (0.30, -0.34, 0.10)):  # コイン
            px, py, pr = cx + dx * w, cy + dy * w, rr * w
            draw.ellipse([px - pr, py - pr, px + pr, py + pr],
                         fill=(250, 204, 21), outline=(180, 83, 9), width=ol)
            draw.ellipse([px - pr * 0.72, py - pr * 0.72, px + pr * 0.72,
                          py + pr * 0.72], outline=(180, 83, 9),
                         width=max(3, ol - 3))
            f2 = get_font(int(pr * 1.05), "black")
            draw.text((px - text_w(draw, "¥", f2) / 2, py - pr * 0.62), "¥",
                      font=f2, fill=(180, 83, 9))

    elif motif == "bed":
        draw.rounded_rectangle([cx - w * 0.48, cy - w * 0.28, cx - w * 0.34,
                                cy + w * 0.34], radius=int(w * 0.05),
                               fill=(146, 64, 14), outline=ink, width=ol)
        draw.rounded_rectangle([cx - w * 0.48, cy + w * 0.08, cx + w * 0.48,
                                cy + w * 0.34], radius=int(w * 0.05),
                               fill=(255, 255, 255), outline=ink, width=ol)
        draw.rounded_rectangle([cx - w * 0.30, cy - w * 0.06, cx + w * 0.48,
                                cy + w * 0.30], radius=int(w * 0.06),
                               fill=(96, 165, 250), outline=ink, width=ol)
        for k in range(3):  # 掛け布団の模様
            dx = cx - w * 0.12 + k * w * 0.20
            draw.ellipse([dx - w * 0.045, cy + w * 0.06, dx + w * 0.045,
                          cy + w * 0.15], fill=(219, 234, 254))
        draw.rounded_rectangle([cx - w * 0.44, cy - w * 0.12, cx - w * 0.16,
                                cy + w * 0.08], radius=int(w * 0.07),
                               fill=(254, 249, 195), outline=ink, width=ol)
        for k in range(3):  # Zzz
            p = ((t * 0.4 + k / 3) % 1.0)
            f = get_font(int(w * (0.10 + p * 0.09)), "black")
            draw.text((cx - w * 0.30 + p * w * 0.30,
                       cy - w * 0.20 - p * w * 0.30), "Z", font=f,
                      fill=(100, 116, 139))
        mx, my, mr = cx + w * 0.36, cy - w * 0.34, w * 0.11  # 月
        draw.ellipse([mx - mr, my - mr, mx + mr, my + mr],
                     fill=(250, 204, 21), outline=ink, width=max(4, ol - 2))
        draw.ellipse([mx - mr * 0.35, my - mr * 0.3, mx - mr * 0.05,
                      my], fill=BLUE)

    elif motif == "coffee":
        mw, mh = w * 0.58, w * 0.52
        draw.ellipse([cx - w * 0.42, cy + w * 0.28, cx + w * 0.42,
                      cy + w * 0.42], fill=(219, 234, 254), outline=ink, width=ol)
        draw.rounded_rectangle([cx - mw / 2, cy - mh / 2, cx + mw / 2,
                                cy + mh / 2], radius=int(w * 0.08),
                               fill=(255, 255, 255), outline=ink, width=ol + 2)
        draw.arc([cx + mw / 2 - w * 0.06, cy - mh * 0.28,
                  cx + mw / 2 + w * 0.24, cy + mh * 0.28],
                 start=300, end=60, fill=ink, width=ol + 3)
        draw.ellipse([cx - mw / 2 + w * 0.04, cy - mh / 2 + w * 0.02,
                      cx + mw / 2 - w * 0.04, cy - mh / 2 + w * 0.16],
                     fill=(120, 53, 15), outline=ink, width=max(4, ol - 2))
        hx, hy, hr = cx, cy + w * 0.05, w * 0.11  # ハートラテアート
        draw.ellipse([hx - hr, hy - hr * 0.5, hx, hy + hr * 0.5],
                     fill=(239, 68, 68))
        draw.ellipse([hx, hy - hr * 0.5, hx + hr, hy + hr * 0.5],
                     fill=(239, 68, 68))
        draw.polygon([(hx - hr * 0.9, hy + hr * 0.3), (hx + hr * 0.9, hy + hr * 0.3),
                      (hx, hy + hr * 1.6)], fill=(239, 68, 68))
        for k in range(3):  # 湯気
            sx = cx - w * 0.16 + k * w * 0.16
            pts = [(sx + math.sin(t * 3 + k + j * 0.9) * w * 0.02,
                    cy - mh / 2 - j * w * 0.055) for j in range(6)]
            draw.line(pts, fill=(148, 163, 184), width=max(5, ol - 1))

    elif motif == "game":
        gw, gh = w * 0.92, w * 0.52
        draw.rounded_rectangle([cx - gw / 2, cy - gh / 2, cx + gw / 2,
                                cy + gh / 2], radius=int(gh * 0.48),
                               fill=(30, 41, 59), outline=ink, width=ol + 2)
        for sgn in (-1, 1):  # グリップ
            draw.ellipse([cx + sgn * gw * 0.40 - w * 0.11, cy + gh * 0.05,
                          cx + sgn * gw * 0.40 + w * 0.11, cy + gh * 0.62],
                         fill=(30, 41, 59), outline=ink, width=ol)
        dx, dy, ds = cx - gw * 0.30, cy - gh * 0.05, w * 0.075  # 十字キー
        draw.rectangle([dx - ds * 0.38, dy - ds, dx + ds * 0.38, dy + ds],
                       fill=(226, 232, 240))
        draw.rectangle([dx - ds, dy - ds * 0.38, dx + ds, dy + ds * 0.38],
                       fill=(226, 232, 240))
        cols = [(239, 68, 68), (250, 204, 21), (16, 185, 129), (59, 130, 246)]
        for i, (ox, oy) in enumerate([(0, -1), (1, 0), (0, 1), (-1, 0)]):
            bx = cx + gw * 0.30 + ox * w * 0.085
            by = cy - gh * 0.05 + oy * w * 0.085
            press = 1 + 0.18 * max(0, math.sin(t * 5 + i * 1.6))
            r = w * 0.042 * press
            draw.ellipse([bx - r, by - r, bx + r, by + r], fill=cols[i],
                         outline=ink, width=max(3, ol - 3))
        for sgn in (-1, 1):  # スティック
            sx, sy = cx + sgn * gw * 0.13, cy + gh * 0.16
            draw.ellipse([sx - w * 0.055, sy - w * 0.055, sx + w * 0.055,
                          sy + w * 0.055], fill=(71, 85, 105),
                         outline=(226, 232, 240), width=max(3, ol - 3))
        draw.rounded_rectangle([cx - w * 0.10, cy - gh * 0.34,
                                cx + w * 0.10, cy - gh * 0.16],
                               radius=int(w * 0.03), fill=(96, 165, 250))

    elif motif == "book":
        bw, bh = w * 0.44, w * 0.62
        draw.polygon([(cx, cy - bh / 2), (cx - bw, cy - bh * 0.62),
                      (cx - bw, cy + bh * 0.42), (cx, cy + bh / 2)],
                     fill=RED, outline=ink, width=ol)
        draw.polygon([(cx, cy - bh / 2), (cx + bw, cy - bh * 0.62),
                      (cx + bw, cy + bh * 0.42), (cx, cy + bh / 2)],
                     fill=(185, 28, 28), outline=ink, width=ol)
        draw.polygon([(cx, cy - bh * 0.44), (cx - bw * 0.88, cy - bh * 0.55),
                      (cx - bw * 0.88, cy + bh * 0.36), (cx, cy + bh * 0.44)],
                     fill=(255, 255, 255), outline=ink, width=max(4, ol - 2))
        draw.polygon([(cx, cy - bh * 0.44), (cx + bw * 0.88, cy - bh * 0.55),
                      (cx + bw * 0.88, cy + bh * 0.36), (cx, cy + bh * 0.44)],
                     fill=(248, 250, 252), outline=ink, width=max(4, ol - 2))
        for k in range(4):
            ly = cy - bh * 0.30 + k * bh * 0.17
            draw.line([cx - bw * 0.74, ly, cx - bw * 0.14, ly + bh * 0.05],
                      fill=(148, 163, 184), width=max(4, ol - 2))
            draw.line([cx + bw * 0.14, ly + bh * 0.05, cx + bw * 0.74, ly],
                      fill=(148, 163, 184), width=max(4, ol - 2))
        flip_p = (t % 2.8) / 2.8  # ページめくり
        if flip_p > 0.8:
            a = (flip_p - 0.8) / 0.2 * math.pi
            px = cx + math.cos(a) * bw * 0.88
            draw.polygon([(cx, cy - bh * 0.44), (px, cy - bh * 0.58),
                          (px, cy + bh * 0.38), (cx, cy + bh * 0.44)],
                         fill=(254, 249, 195), outline=ink, width=max(3, ol - 3))
        draw.polygon([(cx + bw * 0.55, cy + bh * 0.40),
                      (cx + bw * 0.72, cy + bh * 0.40),
                      (cx + bw * 0.72, cy + bh * 0.72),
                      (cx + bw * 0.635, cy + bh * 0.60),
                      (cx + bw * 0.55, cy + bh * 0.72)], fill=(250, 204, 21),
                     outline=ink, width=max(3, ol - 3))

    elif motif == "mirror":
        mw, mh = w * 0.56, w * 0.80
        draw.rounded_rectangle([cx - mw / 2, cy - mh / 2, cx + mw / 2,
                                cy + mh / 2], radius=int(mw * 0.42),
                               fill=(219, 234, 254), outline=(180, 83, 9),
                               width=ol + 6)
        draw.line([cx - mw * 0.26, cy + mh * 0.30, cx + mw * 0.10,
                   cy - mh * 0.32], fill=(255, 255, 255), width=ol + 4)
        draw.line([cx - mw * 0.02, cy + mh * 0.34, cx + mw * 0.28,
                   cy - mh * 0.18], fill=(255, 255, 255), width=ol)
        draw.rectangle([cx - w * 0.05, cy + mh / 2, cx + w * 0.05,
                        cy + mh / 2 + w * 0.10], fill=(180, 83, 9),
                       outline=ink, width=max(3, ol - 3))
        draw.ellipse([cx - w * 0.20, cy + mh / 2 + w * 0.08,
                      cx + w * 0.20, cy + mh / 2 + w * 0.17],
                     fill=(180, 83, 9), outline=ink, width=max(3, ol - 3))

    elif motif == "scale":  # 天秤
        tilt = math.sin(t * 1.8) * 0.10
        top_y = cy - w * 0.34
        draw.line([cx, top_y, cx, cy + w * 0.36], fill=ink, width=ol + 3)
        draw.ellipse([cx - w * 0.07, top_y - w * 0.07, cx + w * 0.07,
                      top_y + w * 0.07], fill=(250, 204, 21), outline=ink,
                     width=ol)
        draw.polygon([(cx - w * 0.20, cy + w * 0.44), (cx + w * 0.20, cy + w * 0.44),
                      (cx + w * 0.10, cy + w * 0.34), (cx - w * 0.10, cy + w * 0.34)],
                     fill=ink)
        for sgn in (-1, 1):
            px = cx + sgn * w * 0.40
            py = top_y + sgn * math.sin(tilt) * w * 0.40
            draw.line([cx, top_y, px, py], fill=ink, width=ol + 2)
            pan_y = py + w * 0.24
            draw.line([px, py, px - w * 0.15, pan_y], fill=ink, width=max(4, ol - 1))
            draw.line([px, py, px + w * 0.15, pan_y], fill=ink, width=max(4, ol - 1))
            draw.arc([px - w * 0.17, pan_y - w * 0.10, px + w * 0.17,
                      pan_y + w * 0.12], start=0, end=180,
                     fill=(245, 158, 11), width=ol + 4)
            if sgn < 0:
                draw_motif(draw, "cake", px, pan_y - w * 0.10, w * 0.26, t)
            else:
                draw_motif(draw, "brain", px, pan_y - w * 0.10, w * 0.26, t)


    elif motif == "calendar":
        cw, ch = w * 0.78, w * 0.72
        draw.rounded_rectangle([cx - cw / 2, cy - ch / 2, cx + cw / 2,
                                cy + ch / 2], radius=int(w * 0.05),
                               fill=(255, 255, 255), outline=ink, width=ol)
        draw.rectangle([cx - cw / 2, cy - ch / 2, cx + cw / 2,
                        cy - ch / 2 + ch * 0.24], fill=(239, 68, 68))
        for dx in (-0.26, 0.26):
            draw.rounded_rectangle([cx + dx * w - w * 0.035, cy - ch / 2 - w * 0.09,
                                    cx + dx * w + w * 0.035, cy - ch / 2 + w * 0.05],
                                   radius=int(w * 0.03), fill=(148, 163, 184),
                                   outline=ink, width=max(4, ol - 2))
        for row in range(3):
            for col_i in range(5):
                gx = cx - cw / 2 + cw * (0.14 + col_i * 0.18)
                gy = cy - ch / 2 + ch * (0.40 + row * 0.20)
                done = (row * 5 + col_i) < 9
                draw.ellipse([gx - w * 0.045, gy - w * 0.045,
                              gx + w * 0.045, gy + w * 0.045],
                             fill=(34, 197, 94) if done else (226, 232, 240),
                             outline=ink, width=max(3, ol - 3))
                if done:
                    draw.line([gx - w * 0.025, gy, gx - w * 0.005, gy + w * 0.025],
                              fill=(255, 255, 255), width=max(4, ol - 2))
                    draw.line([gx - w * 0.005, gy + w * 0.025,
                               gx + w * 0.03, gy - w * 0.028],
                              fill=(255, 255, 255), width=max(4, ol - 2))

    elif motif == "battery":
        bw, bh = w * 0.82, w * 0.44
        draw.rounded_rectangle([cx - bw / 2, cy - bh / 2, cx + bw / 2,
                                cy + bh / 2], radius=int(w * 0.06),
                               fill=(255, 255, 255), outline=ink, width=ol)
        draw.rounded_rectangle([cx + bw / 2, cy - bh * 0.22,
                                cx + bw / 2 + w * 0.07, cy + bh * 0.22],
                               radius=int(w * 0.03), fill=(148, 163, 184),
                               outline=ink, width=max(4, ol - 2))
        level = 0.35 + 0.45 * (0.5 + 0.5 * math.sin(t * 1.6))
        draw.rounded_rectangle([cx - bw / 2 + w * 0.04, cy - bh / 2 + w * 0.04,
                                cx - bw / 2 + w * 0.04 + (bw - w * 0.08) * level,
                                cy + bh / 2 - w * 0.04],
                               radius=int(w * 0.04),
                               fill=(34, 197, 94) if level > 0.5
                               else (245, 158, 11))
        bolt = [(cx + w * 0.03, cy - bh * 0.34), (cx - w * 0.09, cy + bh * 0.05),
                (cx - w * 0.01, cy + bh * 0.05), (cx - w * 0.03, cy + bh * 0.34),
                (cx + w * 0.09, cy - bh * 0.05), (cx + w * 0.01, cy - bh * 0.05)]
        draw.polygon(bolt, fill=(250, 204, 21), outline=ink)

    elif motif == "rocket":
        bob = math.sin(t * 3.0) * w * 0.02
        cy = cy + bob
        draw.polygon([(cx, cy - w * 0.48), (cx - w * 0.20, cy - w * 0.05),
                      (cx - w * 0.16, cy + w * 0.28), (cx + w * 0.16, cy + w * 0.28),
                      (cx + w * 0.20, cy - w * 0.05)],
                     fill=(248, 250, 252), outline=ink)
        draw.polygon([(cx, cy - w * 0.48), (cx - w * 0.13, cy - w * 0.22),
                      (cx + w * 0.13, cy - w * 0.22)], fill=(239, 68, 68))
        draw.ellipse([cx - w * 0.09, cy - w * 0.14, cx + w * 0.09, cy + w * 0.04],
                     fill=(147, 197, 253), outline=ink, width=max(4, ol - 2))
        for sgn in (-1, 1):
            draw.polygon([(cx + sgn * w * 0.16, cy + w * 0.05),
                          (cx + sgn * w * 0.34, cy + w * 0.34),
                          (cx + sgn * w * 0.14, cy + w * 0.30)],
                         fill=(239, 68, 68), outline=ink)
        flame = 0.16 + 0.05 * math.sin(t * 11)
        draw.polygon([(cx - w * 0.11, cy + w * 0.30), (cx + w * 0.11, cy + w * 0.30),
                      (cx, cy + w * (0.30 + flame))], fill=BLUE)
        draw.polygon([(cx - w * 0.055, cy + w * 0.30), (cx + w * 0.055, cy + w * 0.30),
                      (cx, cy + w * (0.30 + flame * 0.6))],
                     fill=(254, 240, 138))

    elif motif == "plant":
        draw.polygon([(cx - w * 0.24, cy + w * 0.08), (cx + w * 0.24, cy + w * 0.08),
                      (cx + w * 0.17, cy + w * 0.44), (cx - w * 0.17, cy + w * 0.44)],
                     fill=(194, 120, 70), outline=ink)
        draw.rounded_rectangle([cx - w * 0.28, cy - w * 0.02, cx + w * 0.28,
                                cy + w * 0.10], radius=int(w * 0.03),
                               fill=(217, 119, 6), outline=ink,
                               width=max(4, ol - 2))
        sway = math.sin(t * 1.8) * w * 0.02
        draw.line([cx, cy, cx + sway, cy - w * 0.34], fill=(22, 163, 74),
                  width=max(6, ol))
        for sgn, ly, ls in ((-1, -0.16, 0.20), (1, -0.26, 0.24), (-1, -0.34, 0.17)):
            lx = cx + sway + sgn * w * ls * 0.8
            draw.ellipse([min(cx + sway, lx) - w * 0.02, cy + ly * w - w * 0.09,
                          max(cx + sway, lx) + w * 0.02, cy + ly * w + w * 0.05],
                         fill=(34, 197, 94), outline=ink, width=max(3, ol - 3))
        draw.ellipse([cx + sway - w * 0.07, cy - w * 0.47,
                      cx + sway + w * 0.07, cy - w * 0.33],
                     fill=(74, 222, 128), outline=ink, width=max(3, ol - 3))

    elif motif == "magnet":
        mw, mh = w * 0.52, w * 0.62
        draw.pieslice([cx - mw / 2, cy - mh / 2, cx + mw / 2, cy + mh / 2],
                      start=180, end=360, fill=(239, 68, 68), outline=ink,
                      width=ol)
        draw.rectangle([cx - mw / 2, cy - mh * 0.02, cx - mw * 0.14,
                        cy + mh * 0.42], fill=(239, 68, 68))
        draw.rectangle([cx + mw * 0.14, cy - mh * 0.02, cx + mw / 2,
                        cy + mh * 0.42], fill=(239, 68, 68))
        draw.pieslice([cx - mw * 0.14, cy - mh * 0.30, cx + mw * 0.14,
                       cy + mh * 0.24], start=180, end=360,
                      fill=BG_TOP if isinstance(BG_TOP, tuple) else (255, 255, 255))
        for sgn in (-1, 1):
            x0 = cx + sgn * mw * 0.14 if sgn > 0 else cx - mw / 2
            x1 = cx + mw / 2 if sgn > 0 else cx - mw * 0.14
            draw.rectangle([x0, cy + mh * 0.20, x1, cy + mh * 0.42],
                           fill=(226, 232, 240), outline=ink,
                           width=max(3, ol - 3))
        for k in range(3):
            yy = cy + mh * (0.52 + k * 0.10) + math.sin(t * 4 + k) * 3
            draw.arc([cx - mw * 0.42, yy - w * 0.10, cx + mw * 0.42, yy + w * 0.10],
                     start=15, end=165, fill=(59, 130, 246), width=max(4, ol - 2))

    elif motif == "trophy":
        tw = w * 0.52
        draw.polygon([(cx - tw / 2, cy - w * 0.38), (cx + tw / 2, cy - w * 0.38),
                      (cx + tw * 0.34, cy + w * 0.02), (cx - tw * 0.34, cy + w * 0.02)],
                     fill=(250, 204, 21), outline=ink)
        for sgn in (-1, 1):
            draw.arc([cx + sgn * tw * 0.30 - w * 0.16, cy - w * 0.36,
                      cx + sgn * tw * 0.30 + w * 0.16, cy - w * 0.02],
                     start=270 if sgn < 0 else 90, end=90 if sgn < 0 else 270,
                     fill=(245, 158, 11), width=max(7, ol))
        draw.rectangle([cx - w * 0.07, cy + w * 0.02, cx + w * 0.07,
                        cy + w * 0.24], fill=(245, 158, 11), outline=ink,
                       width=max(3, ol - 3))
        draw.rounded_rectangle([cx - w * 0.24, cy + w * 0.24, cx + w * 0.24,
                                cy + w * 0.38], radius=int(w * 0.03),
                               fill=(146, 64, 14), outline=ink,
                               width=max(4, ol - 2))
        star = []
        for k in range(10):
            ang = -math.pi / 2 + k * math.pi / 5
            r = w * 0.13 if k % 2 == 0 else w * 0.055
            star.append((cx + r * math.cos(ang), cy - w * 0.18 + r * math.sin(ang)))
        draw.polygon(star, fill=(255, 255, 255), outline=(217, 119, 6))


# ---------------------------------------------------------------- 構図A/B/C
# パワポ感を消す全画面構図。見出しは枠なし大文字、章バッジなし。
# 2分割比較は薄グレー（NG）vs 淡ブルー（正解）の固定配色
SPLIT_PALETTES = [((241, 245, 249), (239, 246, 255))]


def scene_composition(scene, index):
    """4レイアウトのどれか（話題ブロック割当を優先）。

    data_hero=データ主役・大数字 / crowd=群衆可視化 /
    closeup=ダラけ君クローズアップ / split=スッキリ2分割比較。
    処方箋コーナーのみ専用レイアウト。
    """
    assigned = scene.get("_composition")
    if assigned in COMPOSITIONS or assigned == "prescription":
        return assigned
    vtype = (scene.get("visual_type") or "mystery_reveal").lower()
    dtype = (scene.get("diagram_type") or "").lower()
    if vtype == "prescription":
        return "prescription"
    if vtype == "ab_comparison":
        return "split"
    if infer_prop_act(scene) and dtype in ("scene", "text", ""):
        return "prop_act"
    if vtype == "crowd_sim":
        return "crowd"
    if vtype in _DATA_VISUALS or dtype in _DATA_DIAGRAMS:
        return "data_hero"
    return "closeup"


_SECTION_TAGS = ["HOOK", "DATA", "SIMULATION", "MECHANISM", "NG DATA",
                 "5-MIN HACK", "Q&A", "PRESCRIPTION"]


def _draw_heading(draw, scene, fill=None, stroke_fill=None):
    """見出しは定型ヘッダー（タグ＋縦バー）を廃止し、極太の大文字だけを
    空間に直接置く。中央テキストとの二重表示は _layout_points 側で
    見出しと同一の文を除いて防ぐ。"""
    heading = str(scene.get("heading") or "")[:10]
    if not heading:
        return
    alpha = _elem_raw_alpha(scene, 0, 4)
    if alpha <= 0:
        return
    dy = _elem_slide(scene, 0, 4, dist=14)
    ink = fill or INK
    draw_text_safe(draw, heading,
                   (SAFE_MARGIN, 56 + dy, WIDTH - SAFE_MARGIN, 196 + dy),
                   _fade_color(ink, alpha), 104, align="left",
                   weight="heading",
                   stroke=6 if stroke_fill else 0,
                   stroke_fill=_fade_color(stroke_fill, alpha),
                   min_size=HEADING_MIN_SIZE, kind="heading")


def _emphasis_stamp(img, draw, scene, cx, cy, t):
    """強調語は赤ピルバッジを廃止。見出し・要点・statement と重複しない
    場合だけ、内容エリア下部にマーカー線付きの大きな文字で置く。"""
    text = str(scene.get("emphasis") or "").strip()
    if not text or text == "仕組みを知る":
        return
    # 箇条書き（要点リスト）が出る構図では強調太字を重ねない。
    # 結論強調カットでは statement 自体が大文字表示のため不要。
    if _closeup_variant(scene, 0) == "statement":
        return
    if _layout_points(scene):
        return
    others = [str(scene.get("heading") or ""),
              str(scene.get("statement") or "")]
    others += [str(v) for v in (scene.get("points") or [])]
    others += [str(v) for v in (scene.get("items") or [])]
    if any(text == o.strip() or text in o for o in others if o):
        return
    pop = _ease_out(min(t / 0.4, 1.0))
    if pop <= 0.5:
        return
    font, lines, size = fit_text(draw, text, 1200, 1, 72,
                                 POINT_MIN_SIZE, "heading")
    line = lines[0] if lines else text
    tw = tracked_text_w(draw, line, font, size)
    x = (WIDTH - tw) / 2
    y = 762
    draw_marker(draw, x, y, tw, size, kind="coral")
    draw_label(draw, (x, y), line, size, INK, weight="heading",
               kind="point")


def _comp_split(img, draw, scene, index, t):
    """スッキリ2分割比較: 左=薄グレー（NG・ダラけ君）/
    右=淡ブルー（正解・ハック博士）。左右固定・セーフゾーン遵守。

    キャラ・文字は従来の約1.45倍に拡大し、背景左右上部に薄い
    透かしアイコン（× / ✓）を置いて画面密度を上げる
    （2026-12-12 ユーザー指示: 余白スカスカの解消）。
    """
    draw.rectangle([0, 0, WIDTH // 2, HEIGHT], fill=(241, 245, 249))
    draw.rectangle([WIDTH // 2, 0, WIDTH, HEIGHT], fill=(239, 246, 255))
    draw.line([WIDTH // 2, 0, WIDTH // 2, HEIGHT],
              fill=(203, 213, 225), width=6)
    # 透かしアイコン（見出し・ラベルより先に描き、文字の下に敷く）
    wm_font = get_font(300, "black")
    for glyph, gx, col in (("×", 215, (224, 231, 238)),
                           ("✓", WIDTH - 215, (202, 219, 252))):
        gw = text_w(draw, glyph, wm_font)
        draw.text((gx - gw / 2, 185), glyph, font=wm_font, fill=col)
    points = (scene.get("compare_points") or [])[:2]
    sides = [
        (0, str(scene.get("a_label") or "A"), "a",
         scene.get("a_pose", "think"), scene.get("a_action")),
        (WIDTH // 2, str(scene.get("b_label") or "B"), "b",
         scene.get("b_pose", "idea"), scene.get("b_action")),
    ]
    total_elems = 2 + 2 * len(points)
    # 要点1件ならキャラを大きく、2件なら少し抑えてセーフゾーン内に収める
    char_h = 350 if len(points) <= 1 else 305
    char_ground = 655 if len(points) <= 1 else 618
    pts_y = 672 if len(points) <= 1 else 632
    pts_step = 150 if len(points) <= 1 else 112
    for side_i, (x_off, label, key, pose, act) in enumerate(sides):
        lab_alpha = _elem_alpha(scene, side_i, total_elems)
        lab_dy = _elem_slide(scene, side_i, total_elems, dist=14)
        if lab_alpha > 0:
            draw_text_safe(draw, label,
                           (x_off + 80, 208 + lab_dy,
                            x_off + WIDTH // 2 - 80, 300 + lab_dy),
                           _fade_color((100, 116, 139) if key == "a"
                                       else (37, 99, 235), lab_alpha), 92,
                           weight="heading",
                           min_size=HEADING_MIN_SIZE, kind="heading")
        action = act if act in ACTIONS else _POSE_TO_ACTION.get(pose, "idle")
        sface = None if action in ("celebrate", "surprise", "tired",
                                   "question") else \
            _POSE_TO_FACE.get(pose, "normal")
        _spk = infer_speaker(scene, index)
        if _spk == ("darake" if key == "a" else "hack"):
            _ef, _ea, _ep, _es = EMOTION_VISUAL[infer_emotion(scene)]
            if infer_emotion(scene) != "neutral":
                action, sface = _ea, _ef
        is_speaking = (_spk == ("darake" if key == "a" else "hack"))
        if not is_speaking:
            action, sface = "nod", "normal"
        if key == "a" and (action == "celebrate"
                           or _negative_context(scene)):
            # 左側はNG側（意志力頼み・根性で失敗等）。セリフが
            # 前向きでも紙吹雪 celebrate にせず落ち込みポーズにする
            action, sface = "tired", "troubled"
        if key == "b":
            # VS右側（正しい真実・博士側）は常に自信満々・指差しの
            # ポジティブ状態。前カット/セリフのネガティブ感情
            # （汗・Zzz・うなだれ）を引き継がない（2026-12-12）
            action, sface = "point", "happy"
        draw_stick_anim(draw, x_off + WIDTH // 4, char_ground, char_h,
                        action, t,
                        flip=1 if key == "a" else -1,
                        face=sface,
                        character="dara" if key == "a" else "hack",
                        speaking=is_speaking,
                        zzz_top_limit=316)
        y = pts_y
        for j, pt in enumerate(points):
            ei = 2 + j * 2 + side_i
            alpha = _elem_alpha(scene, ei, total_elems)
            dy = _elem_slide(scene, ei, total_elems)
            if alpha > 0:
                lab = str(pt.get("label", ""))
                if lab:
                    draw_text_safe(
                        draw, lab,
                        (x_off + 80, y + dy, x_off + WIDTH // 2 - 80,
                         y + 58 + dy),
                        _fade_color((100, 116, 139), alpha), 56,
                        weight="bold",
                        min_size=LABEL_MIN_SIZE, kind="label")
                draw_text_safe(
                    draw, str(pt.get(key, "")),
                    (x_off + 80, y + 60 + dy, x_off + WIDTH // 2 - 80,
                     y + 60 + (pts_step - 62) + dy),
                    _fade_color((30, 41, 59), alpha), 78, max_lines=1,
                    min_size=POINT_MIN_SIZE, kind="point")
            y += pts_step
    # VSバッジ（白地＋ブルー輪郭）
    cx, cy = WIDTH // 2, 465
    rr = 82 * _ease_out(min(t / 0.4, 1.0))
    if rr >= 72:
        draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr],
                     fill=(255, 255, 255), outline=(37, 99, 235), width=8)
        draw_text_safe(draw, "VS", (cx - rr + 10, cy - rr + 10,
                                    cx + rr - 10, cy + rr - 10),
                       (37, 99, 235), 84, weight="num",
                       min_size=HEADING_MIN_SIZE, kind="heading")


# ---------------------------------------------------------------- 4レイアウト
# 統一アートディレクション（2026-12-12）: 構図は4型に再整理し、
# 配分・ローテーションで単調さを避ける。
COMPOSITIONS = ["data_hero", "crowd", "closeup", "split", "prop_act"]
_COMP_SEQUENCE = ["data_hero", "closeup", "closeup", "data_hero"]
_DATA_VISUALS = ("crowd_sim", "dynamic_chart", "camera_pan",
                 "animated_chart", "isometric_3d", "cross_section",
                 "timeline_ba")
_DATA_DIAGRAMS = ("chart", "iso", "section", "timeline", "map", "number")
_DARK_KEYWORDS = ("危機", "絶望", "最悪", "危険", "逆効果", "誤解", "挫折",
                  "失敗", "罠", "損", "崩壊", "限界")


def _eligible_compositions(scene):
    """シーン内容に合うレイアウト候補を返す。"""
    vtype = str(scene.get("visual_type") or "").lower()
    dtype = str(scene.get("diagram_type") or "").lower()
    if vtype == "prescription":
        return ["prescription"]
    if scene.get("brand"):
        return ["closeup"]
    if vtype == "ab_comparison":
        return ["split"]
    if vtype == "crowd_sim":
        return ["crowd"]
    if vtype in _DATA_VISUALS or dtype in _DATA_DIAGRAMS:
        return ["data_hero"]
    # テキスト/再現/フロー系は要点カード付きクローズアップと交互に回す
    return ["data_hero", "closeup"]


def _is_dark_block(rep, comp):
    """強調・シリアス場面のみダークネイビー反転にする判定。"""
    if comp in ("split", "crowd", "prescription", "prop_act"):
        return False
    emotion = infer_emotion(rep)
    text = " ".join(str(rep.get(k) or "") for k in
                    ("heading", "emphasis", "statement"))
    return emotion in ("shock", "angry") or \
        any(w in text for w in _DARK_KEYWORDS)


def _assign_block_compositions(blocks):
    """話題ブロックごとに4レイアウトを割り当てる。

    一般シーンは data_hero / closeup を交互に回し（直近と被らない）、
    データ系・群衆・比較は内容で固定。ダーク反転は連続させない。
    """
    pointer = VIDEO_VISUAL_SEED % len(_COMP_SEQUENCE)
    recent = []
    prev_dark = False
    timeline_blocks = 0
    diagram_streak_key = None
    diagram_streak = 0
    closeup_count = 0
    last_prop_block = -10
    prop_count = 0
    recent_prop_kinds = []
    for block_i, block in enumerate(blocks):
        rep = next((sc for sc in block
                    if str(sc.get("visual_type") or "").lower()
                    in _BLOCK_MAIN_VISUALS), block[0])
        eligible = _eligible_compositions(rep)
        if len(eligible) == 1:
            comp = eligible[0]
        else:
            comp = None
            for step in range(len(_COMP_SEQUENCE)):
                cand = _COMP_SEQUENCE[(pointer + step)
                                      % len(_COMP_SEQUENCE)]
                if cand in eligible and cand != (recent[-1] if recent
                                                 else None):
                    comp = cand
                    pointer = pointer + step + 1
                    break
            if comp is None:
                comp = eligible[0]
        # 小道具シーン: セリフに具体物が出るブロックは中央演技に差し替え、
        # グラフ/VS/線路/群衆の4パターン偏りを崩す。ただし単位付き
        # グラフの核心ブロック（第2/第5）と処方箋はデータ表示を優先。
        # 連続させず2ブロック以上空ける。
        prop_kind = None
        for sc in block:
            prop_kind = infer_prop_act(sc)
            if prop_kind:
                break
        _rep_vtype = str(rep.get("visual_type") or "").lower()
        _chart_core = bool(rep.get("chart_values")) and \
            int(rep.get("section", 0) or 0) in (1, 4)
        if (prop_kind and comp != "prescription" and not _chart_core
                and block_i >= 1 and prop_count < 6
                and block_i - last_prop_block >= 3
                and prop_kind not in recent_prop_kinds[-2:]
                and not rep.get("brand")):
            comp = "prop_act"
            last_prop_block = block_i
            prop_count += 1
            recent_prop_kinds.append(prop_kind)
            for sc in block:
                sc["_prop_act"] = prop_kind
        # タイムライン図の重複防止: 2ブロック目以降は別レイアウト
        # （リラックスするダラけ君＋要点カード）に差し替える
        _is_timeline = str(rep.get("visual_type") or "").lower() == "timeline_ba" \
            or str(rep.get("diagram_type") or "").lower() == "timeline"
        if _is_timeline:
            timeline_blocks += 1
            if timeline_blocks >= 2:
                comp = "closeup"
                for sc in block:
                    sc["_timeline_alt"] = True
                    miles = sc.get("milestones") or rep.get("milestones") or []
                    if miles and not sc.get("points"):
                        sc["points"] = [
                            f"{m.get('year', '')} {m.get('label', '')}".strip()
                            for m in miles if isinstance(m, dict)]
        # 同じ図解が40秒以上連続しないよう、同一図解キーが3ブロック
        # （約45〜75秒）続いたら別レイアウト（要点カード＋達成感のある
        # ダラけ君クローズアップ）を挟む（2026-12-12恒久対策。
        # タイムライン専用の重複防止を全図解へ一般化）
        _dkey = (str(rep.get("visual_type") or "").lower(),
                 str(rep.get("diagram_type") or "").lower(),
                 tuple(rep.get("chart_labels") or []),
                 tuple(rep.get("items") or []),
                 tuple(str(m.get("label", ""))
                       for m in (rep.get("milestones") or [])
                       if isinstance(m, dict)))
        if _dkey == diagram_streak_key and _dkey[0] not in ("", "prescription"):
            diagram_streak += 1
        else:
            diagram_streak_key = _dkey
            diagram_streak = 1
        if diagram_streak >= 3 and comp in ("data_hero", "closeup", "crowd") \
                and not rep.get("brand"):
            comp = "closeup"
            for sc in block:
                sc["_timeline_alt"] = True
            diagram_streak = 0
            diagram_streak_key = None
        dark = _is_dark_block(rep, comp) and not prev_dark
        prev_dark = dark
        # クローズアップの描き分けをブロック単位で固定する
        # （statement=結論強調 / hack=博士主役 / darake=ダラけ君主役）
        variant = None
        if comp == "closeup" and any(sc.get("_timeline_alt") for sc in block):
            variant = "darake"
            closeup_count += 1
        elif comp == "closeup":
            dtype = str(rep.get("diagram_type") or "").lower()
            if dtype == "statement" or (
                    dtype in ("text", "") and rep.get("statement")
                    and not rep.get("points") and not rep.get("items")):
                variant = "statement"
            elif closeup_count % 2 == 1:
                # 代表シーンの話者に寄ると全て同じ型になるため、
                # クローズアップ同士で博士主役と交互に回す
                variant = "hack"
            else:
                variant = "darake"
            closeup_count += 1
        for sc in block:
            sc["_composition"] = comp
            sc["_dark_scene"] = dark
            if variant:
                sc["_closeup_variant"] = variant
        recent.append(comp)
    return blocks


def _blend(c1, c2, f):
    """c1→c2 を f だけ混ぜた色。"""
    return tuple(int(c1[i] + (c2[i] - c1[i]) * f) for i in range(3))


def _layout_points(scene, limit=4):
    """カード系構図で順番に出す要点テキストを取り出す。"""
    vals = []
    for key in ("points", "items"):
        for v in (scene.get(key) or []):
            if v and not _is_placeholder(v):
                vals.append(str(v))
        if vals:
            break
    if not vals:
        for key in ("statement", "inner_text", "surface_text"):
            v = scene.get(key)
            if v and not _is_placeholder(v):
                vals.append(str(v))
                break
    # 要点が1つだけなら1つのまま表示する。フォールバックで水増し
    # すると仮テキストや強調語との二重表示になる（2026-12-12）。
    if not vals:
        vals = _concrete_fallbacks(scene)[:2]
    # 見出しとの二重表示禁止: 見出しと同一/包含の文は除く
    heading = str(scene.get("heading") or "").strip()
    if heading and len(vals) > 1:
        vals = [v for v in vals
                if v.strip() != heading and heading not in v] or vals
    # 重複除去（順序維持）
    seen, out = set(), []
    for v in vals:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out[:limit]


def _char_pair(draw, scene, index, t, dara=None, hack=None):
    """左右固定の2人を描く。dara/hack は (cx, ground, h) か None。

    話者は微拡大＋口パク、聞き手は頷き等のリアクション。
    """
    speaker = infer_speaker(scene, index)
    emotion = infer_emotion(scene)
    e_face, e_action, _p, _se = EMOTION_VISUAL[emotion]
    action = infer_action(scene)
    dim = _blend(INK, BG_TOP, 0.45)
    if dara:
        if speaker == "darake":
            d_action = action if emotion == "neutral" else e_action
            d_face = e_face
            if scene.get("_timeline_alt"):
                d_action, d_face = "idle", "happy"  # リラックス表示
            elif d_action == "celebrate" and _negative_context(scene):
                d_action, d_face = "tired", "troubled"
        else:
            d_action = "tired" if emotion in ("sad", "angry") else "question"
            d_face = d_action
            if scene.get("_timeline_alt"):
                d_action, d_face = "idle", "happy"  # リラックス表示
        draw_stick_anim(draw, dara[0], dara[1], dara[2], d_action, t,
                        flip=1, face=d_face, character="dara",
                        speaking=(speaker == "darake"),
                        ink=None if speaker == "darake" else dim)
    if hack:
        if speaker == "hack":
            h_action = action if action in ("point", "idle", "surprise") \
                or (action == "celebrate" and emotion == "happy") \
                else "point"
            if emotion in ("sad", "angry"):
                h_action, h_face = "idle", "normal"
            elif emotion == "shock":
                h_action, h_face = "surprise", "surprise"
            elif emotion in ("happy", "idea"):
                h_face = "happy"
            else:
                h_face = "normal"
        else:
            h_action, h_face = "nod", "normal"
        draw_stick_anim(draw, hack[0], hack[1], hack[2], h_action, t,
                        flip=-1, face=h_face, character="hack",
                        speaking=(speaker == "hack"),
                        ink=None if speaker == "hack" else dim)
    return speaker


def _mouth_xy(cx, ground, h, flip=1, speaking=True):
    """棒人間の口元座標（吹き出し尻尾の正確な接続先）。

    draw_stick_anim の幾何（hip=ground-0.42h, shoulder=-0.26h,
    head_cy=shoulder-0.189h, r=0.185h）から口元=頭中心+0.35r を
    逆算する。話者は微拡大1.045倍がかかる。
    """
    hh = h * 1.045 if speaking else h
    m = 1 if flip >= 0 else -1
    return (cx + m * hh * 0.04, ground - hh * 0.804)


def _speaker_bubble(draw, scene, index, t, box, tail_x, tail_y):
    """発話者の吹き出しを box に描き、尻尾を (tail_x, tail_y) へ向ける。"""
    speaker = infer_speaker(scene, index)
    if speaker == "darake":
        bubble = str(scene.get("inner_text")
                     or scene.get("surface_text") or "")
    else:
        bubble = str(scene.get("surface_text") or "")
    # 要点・statement・見出しと同一文は二重表示しない
    # 要点との重複は要点側で除去する（吹き出し＝話者の声を優先。
    # ここで消すと吹き出し自体が出なくなる）
    shown = [str(scene.get("heading") or ""),
             str(scene.get("statement") or "")]
    if bubble and any(bubble.strip() == o.strip() for o in shown if o):
        bubble = ""
    if not bubble:
        return
    bx0, by0, bx1, by1 = box
    # 左上タイトル（y44〜196）と絶対に被らないよう上端を下げ、
    # テキストが収まる高さへ自動拡張する（枠からはみ出すバグ修正）
    by0 = max(by0, 232)
    _bf, _blines, _bsize = fit_text(draw, bubble, bx1 - bx0 - 72, 2, 56,
                                     POINT_MIN_SIZE, "round")
    by1 = max(by1, by0 + int(_bsize * 1.28) * len(_blines) + 36)
    by1 = min(by1, 856)
    p = _ease_out(min(max(t - 0.25, 0) / 0.4, 1.0))
    if p <= 0:
        return
    dy = int((1 - p) * 16)
    by0, by1 = by0 + dy, by1 + dy
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=40,
                           fill=(255, 255, 255, int(255 * p)),
                           outline=(17, 24, 39, int(255 * p)), width=8)
    tail_base = max(bx0 + 40, min(tail_x - 60, bx1 - 160))
    draw.polygon([(tail_base, by1 - 6), (tail_base + 120, by1 - 6),
                  (tail_x, tail_y)],
                 fill=(255, 255, 255, int(255 * p)))
    draw.line([(tail_base, by1 - 6), (tail_x, tail_y)],
              fill=(17, 24, 39, int(255 * p)), width=8)
    draw.line([(tail_base + 120, by1 - 6), (tail_x, tail_y)],
              fill=(17, 24, 39, int(255 * p)), width=8)
    draw.rectangle([tail_base + 4, by1 - 14, tail_base + 116, by1 - 2],
                   fill=(255, 255, 255, int(255 * p)))
    draw_text_safe(draw, bubble, (bx0 + 36, by0 + 6, bx1 - 36, by1 - 6),
                   (17, 24, 39, int(255 * p)), 56, weight="round",
                   max_lines=2, min_size=POINT_MIN_SIZE, kind="point")


def _point_card(draw, scene, i, n, box, number=True, fill=None):
    """要点をカード枠なしで空間に直接置く（脱・パワポ）。

    番号は小さな円、文字は大きく左寄せ。最新要素だけマーカー線で
    ハイライトし、既出は少し落とす（順番表示は維持）。
    """
    x0, y0, x1, y1 = box
    alpha = _elem_alpha(scene, i, n)
    if alpha <= 0:
        return
    dy = _elem_slide(scene, i, n)
    latest = (i == _elem_latest(scene, n))
    tx0 = x0
    if number and n > 1:  # 1項目のみの時は丸番号①を出さない
        cx_n, cy_n = x0 + 44, (y0 + y1) // 2 + dy
        draw.ellipse([cx_n - 40, cy_n - 40, cx_n + 40, cy_n + 40],
                     fill=_fade_color(BLUE if latest else SUBINK, alpha))
        draw_text_safe(draw, str(i + 1),
                       (cx_n - 38, cy_n - 38, cx_n + 38, cy_n + 38),
                       _fade_color((255, 255, 255), alpha), 50,
                       weight="num",
                       min_size=POINT_MIN_SIZE, kind="point")
        tx0 = x0 + 112
    pts = _layout_points(scene, limit=max(n, 1))
    text = pts[i] if i < len(pts) else ""
    if latest and text:
        # draw_text_safe と同じサイズ決定（高さ制約含む）で上端を逆算し、
        # 各行の下端35%にマーカーを敷く（中央横切りバグ防止）
        font, lines, size = fit_text(draw, text, x1 - tx0 - 16, 2, 64,
                                     POINT_MIN_SIZE, "black")
        while size > POINT_MIN_SIZE and \
                int(size * 1.28) * len(lines) > (y1 - y0 - 12):
            size = max(POINT_MIN_SIZE, size - 4)
            font, lines, size = fit_text(draw, text, x1 - tx0 - 16, 2,
                                         size, POINT_MIN_SIZE, "black")
        text_top = y0 + 6 + dy + max(
            0, ((y1 - y0 - 12) - int(size * 1.28) * len(lines)) / 2)
        for _li, _ln in enumerate(lines):
            # text_top はインク上端（draw_text_safe 基準）のため換算する
            draw_marker(draw, tx0,
                        text_top + _li * int(size * 1.28) - size * 0.25,
                        text_w(draw, _ln, font), size, kind="blue",
                        alpha=alpha)
    draw_text_safe(draw, text, (tx0, y0 + 6 + dy, x1 - 16, y1 - 6 + dy),
                   _fade_color(INK, alpha), 64, align="left", max_lines=2,
                   weight="black",
                   min_size=POINT_MIN_SIZE, kind="point")


def _draw_visual_content(img, draw, scene, index, t, duration, workdir,
                         theme, box):
    """図解・グラフ・群衆等のメインコンテンツを box 内に描く。"""
    vtype = str(scene.get("visual_type") or "").lower()
    dtype = str(scene.get("diagram_type") or "").lower()
    if scene.get("_timeline_alt"):
        # タイムライン重複回避の別レイアウト: 要点カード表示
        pts = _layout_points(scene)
        n = len(pts)
        x0, y0, x1, y1 = box
        gap = 22
        bh = min(150, (y1 - y0 - gap * (n - 1)) // max(n, 1))
        total_h = bh * n + gap * (n - 1)
        y = y0 + (y1 - y0 - total_h) // 2
        for i in range(n):
            _point_card(draw, scene, i, n, (x0, y, x1, y + bh))
            y += bh + gap
        return
    if vtype == "isometric_3d":
        scene = dict(scene, diagram_type="iso")
        dtype = "iso"
    elif vtype == "cross_section":
        scene = dict(scene, diagram_type="section")
        dtype = "section"
    elif vtype == "timeline_ba":
        scene = dict(scene, diagram_type="timeline")
        dtype = "timeline"
    if vtype == "crowd_sim":
        draw_crowd_sim(draw, scene, box, t, duration)
    elif vtype == "dynamic_chart":
        draw_dynamic_chart(draw, scene, box, t, duration)
    elif vtype == "camera_pan":
        draw_camera_pan(img, draw, scene, box, t, duration, index)
    elif vtype == "animated_chart" or dtype == "chart":
        draw_chart_pillow(draw, scene, box, _reveal_progress(scene))
    elif dtype in ("iso", "section", "timeline", "map", "scene",
                   "flow", "steps", "number", "text") and \
            not (box[2] - box[0] < 800
                 and dtype in ("flow", "steps", "scene")):
        draw_diagram(img, draw, scene, box, workdir, theme)
    else:
        # 要点カードを縦に並べる（順番表示）
        pts = _layout_points(scene)
        n = len(pts)
        x0, y0, x1, y1 = box
        gap = 22
        bh = min(150, (y1 - y0 - gap * (n - 1)) // max(n, 1))
        total_h = bh * n + gap * (n - 1)
        y = y0 + (y1 - y0 - total_h) // 2
        for i in range(n):
            _point_card(draw, scene, i, n, (x0, y, x1, y + bh))
            y += bh + gap


def _panel(draw, box, fill=None, outline=None, width=6, radius=26):
    """角丸カード枠は原則廃止（フルブリード）。互換のため何も描かない。

    処方箋コーナーのカルテは _comp_prescription が直接描くため不変。
    """
    return


def _closeup_variant(scene, index):
    """クローズアップ構図の描き分け（2026-12-12 ユーザー指示）。

    statement=結論強調（中央大文字）/ hack=博士主役（右に大きく）/
    darake=ダラけ君主役（左に大きく）。ブロック割当
    (_closeup_variant) を優先し、無ければシーン内容から推定する。
    """
    assigned = scene.get("_closeup_variant")
    if assigned in ("statement", "hack", "darake"):
        return assigned
    dtype = str(scene.get("diagram_type") or "").lower()
    if dtype == "statement" or (
            dtype in ("text", "") and scene.get("statement")
            and not scene.get("points") and not scene.get("items")):
        return "statement"
    if infer_speaker(scene, index) == "hack":
        return "hack"
    return "darake"


def _faint_brain_backdrop(img, cx, cy, r, alpha=52):
    """薄い脳アイコンを背景に敷き、新しい draw を返す。"""
    from PIL import Image, ImageDraw
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw_brain_icon(ImageDraw.Draw(layer, "RGBA"), cx, cy, r)
    a = layer.split()[3].point(lambda v: v * alpha // 255)
    layer.putalpha(a)
    img.alpha_composite(layer)
    return _redraw(img)


def _clock_backdrop(draw, cx, cy, r):
    """薄い時計の輪郭を背景に描く（ダラけ君クローズアップ用）。"""
    faint = _blend(SUBINK, BG_TOP, 0.72)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=faint, width=10)
    for k in range(12):
        ang = k * math.pi / 6
        draw.line([cx + (r - 38) * math.cos(ang),
                   cy + (r - 38) * math.sin(ang),
                   cx + (r - 8) * math.cos(ang),
                   cy + (r - 8) * math.sin(ang)], fill=faint, width=8)
    draw.line([cx, cy, cx, cy - r * 0.63], fill=faint, width=12)
    draw.line([cx, cy, cx + r * 0.47, cy + r * 0.27], fill=faint, width=12)


def _calendar_backdrop(draw, x0, y0, x1, y1):
    """薄いカレンダー格子を背景に描く（ダーク反転クローズアップ用）。"""
    faint = _blend(SUBINK, BG_TOP, 0.62)
    draw.rounded_rectangle([x0, y0, x1, y1], radius=28, outline=faint,
                           width=8)
    draw.line([x0, y0 + 74, x1, y0 + 74], fill=faint, width=8)
    cols, rows = 7, 4
    for c in range(1, cols):
        gx = x0 + (x1 - x0) * c / cols
        draw.line([gx, y0 + 74, gx, y1], fill=faint, width=5)
    for rr in range(1, rows):
        gy = y0 + 74 + (y1 - y0 - 74) * rr / rows
        draw.line([x0, gy, x1, gy], fill=faint, width=5)
    # 3日目に×印（挫折のイメージ）
    cw = (x1 - x0) / cols
    ch = (y1 - y0 - 74) / rows
    mx, my = x0 + cw * 2.5, y0 + 74 + ch * 1.5
    s = min(cw, ch) * 0.30
    draw.line([mx - s, my - s, mx + s, my + s], fill=(239, 68, 68, 150),
              width=12)
    draw.line([mx - s, my + s, mx + s, my - s], fill=(239, 68, 68, 150),
              width=12)


def _comp_statement(img, draw, scene, index, t):
    """結論強調カット: 中央に極太大文字＋マーカー線、両脇に小さく
    納得・ガッツポーズのキャラ（左=ダラけ君 / 右=ハック博士）。"""
    text = str(scene.get("statement") or scene.get("emphasis")
               or scene.get("heading") or "")
    alpha = _elem_alpha(scene, 0, 1)
    if text and alpha > 0:
        font, lines, size = fit_text(draw, text, 1320, 3, 168,
                                     HEADING_MIN_SIZE, "heading")
        line_h = int(size * 1.34)
        total_h = line_h * len(lines)
        y = 500 - total_h // 2
        for li, line in enumerate(lines):
            w = tracked_text_w(draw, line, font, size)
            x = (WIDTH - w) / 2
            # 蛍光マーカー（下端35%・背後、最終行はコーラル）
            # y はインク上端のため描画y基準へ換算する
            draw_marker(draw, x, y - size * 0.30, w, size,
                        kind="coral" if li == len(lines) - 1 else "blue",
                        alpha=alpha)
            bbox = draw.textbbox((0, 0), line, font=font)
            draw_tracked_text(draw, (x - bbox[0], y - bbox[1]), line,
                              font, size, _fade_color(INK, alpha))
            _record_text_ink((x, y, x + w, y + size), size, "heading",
                             line)
            y += line_h
    # 両脇下部に小さく添える（文字と重ならない位置）
    _emo = infer_emotion(scene)
    _d_act = "tired" if _emo in ("sad", "angry") else \
        "surprise" if _emo == "shock" else "idle"
    _d_face = "troubled" if _emo in ("sad", "angry") else \
        "surprise" if _emo == "shock" else "happy"
    draw_stick_anim(draw, 255, 850, 275, _d_act, t, flip=1,
                    face=_d_face, character="dara",
                    speaking=(infer_speaker(scene, index) == "darake"))
    draw_stick_anim(draw, WIDTH - 255, 850, 275, "point", t, flip=-1,
                    face="normal" if _emo in ("sad", "angry", "shock")
                    else "happy", character="hack",
                    speaking=(infer_speaker(scene, index) == "hack"))



# ---------------------------------------------------------------- 小道具シーン
# セリフに具体的なモノが出る場面は、グラフの端に棒立ちさせず
# 画面中央でダラけ君が演じる専用イラストにする（2026-12-12）。
_PROP_ACT_KEYWORDS = [
    ("pizza", ["ピザ"]),
    ("cookie", ["クッキー", "お菓子", "ケーキ", "甘いもの", "スナック菓子"]),
    ("futon", ["布団", "ベッド", "寝落ち", "二度寝", "寝る前"]),
    ("desk", ["机に突っ伏", "頭を抱え", "うなだれ", "机に伏"]),
    ("alarm", ["目覚まし", "アラーム", "朝起き", "起きられ"]),
    ("smartphone", ["スマホ", "スマートフォン", "通知", "SNS",
                    "スクロール", "画面を見"]),
    ("book", ["本を開", "読書", "参考書", "教科書", "ページを開",
              "本を読"]),
    ("exercise", ["筋トレを", "筋トレも", "腕立て", "スクワット",
                  "ダンベル"]),
    ("coffee", ["コーヒー", "カフェイン"]),
    ("write", ["ノートに", "メモを", "手帳", "書き出す", "書き殴"]),
]


def infer_prop_act(scene):
    """セリフ・画面テキストから小道具シーンの種類を推定する。"""
    # セリフ本文を優先し、要点テキストは補助に回す（本文と無関係な
    # 小道具が出る誤検出を防ぐ）
    main_text = " ".join(str(scene.get(k) or "") for k in
                         ("display_text", "heading", "statement",
                          "inner_text", "surface_text", "emphasis"))
    sub_text = " ".join([str(v) for v in (scene.get("points") or [])]
                        + [str(v) for v in (scene.get("items") or [])])
    for text in (main_text, sub_text):
        for kind, words in _PROP_ACT_KEYWORDS:
            if any(w in text for w in words):
                return kind
    return None


def _draw_prop_object(draw, kind, cx, ground, t):
    """小道具そのものをシルエット＋統一パレットで大きく描く。

    cx はダラけ君の中心、ground は地面。キャラより先/後に描くかは
    呼び出し側で調整する（布団だけキャラの上にかぶせる）。
    """
    navy = (15, 23, 42)
    blue = (37, 99, 235)
    coral = (239, 68, 68)
    pale_blue = (191, 219, 254)
    pale_coral = (254, 202, 202)
    bob = math.sin(t * 2.2) * 6
    if kind == "smartphone":
        x0, y0, x1, y1 = cx + 150, ground - 430 + bob, cx + 330, ground - 90
        draw.rounded_rectangle([x0, y0, x1, y1], radius=28, fill=navy)
        draw.rounded_rectangle([x0 + 14, y0 + 18, x1 - 14, y1 - 44],
                               radius=16, fill=(239, 246, 255))
        for i in range(3):
            yy = y0 + 70 + i * 74
            draw.rounded_rectangle([x0 + 34, yy, x1 - 34, yy + 42],
                                   radius=12, fill=pale_blue)
        draw.ellipse([cx + 222, y1 - 34, cx + 258, y1 - 8],
                     fill=(148, 163, 184))
        # 通知バッジ
        draw.ellipse([x1 - 42, y0 - 24, x1 + 26, y0 + 44], fill=coral)
        draw_label(draw, (x1 - 24, y0 - 14), "3", 44, (255, 255, 255),
                   weight="num", kind="label")
    elif kind == "alarm":
        ccx, ccy, r = cx + 300, ground - 300 + bob, 165
        for sx in (-1, 1):
            draw.ellipse([ccx + sx * r * 0.72 - 52, ccy - r - 58,
                          ccx + sx * r * 0.72 + 52, ccy - r + 30],
                         fill=coral)
        draw.ellipse([ccx - r, ccy - r, ccx + r, ccy + r], fill=(255, 255, 255),
                     outline=navy, width=16)
        for k in range(12):
            ang = k * math.pi / 6
            draw.line([ccx + (r - 34) * math.cos(ang),
                       ccy + (r - 34) * math.sin(ang),
                       ccx + (r - 12) * math.cos(ang),
                       ccy + (r - 12) * math.sin(ang)], fill=navy, width=8)
        draw.line([ccx, ccy, ccx, ccy - r * 0.62], fill=navy, width=16)
        draw.line([ccx, ccy, ccx + r * 0.45, ccy + r * 0.30], fill=coral,
                   width=16)
        for sx in (-1, 1):
            draw.line([ccx + sx * r * 0.55, ccy + r * 0.85,
                       ccx + sx * r * 0.85, ground], fill=navy, width=16)
    elif kind == "pizza":
        px, py = cx + 285, ground - 330 + bob
        draw.polygon([(px - 210, py - 150), (px + 210, py - 150),
                      (px, py + 230)], fill=(254, 240, 138),
                     outline=navy, width=10)
        draw.arc([px - 210, py - 215, px + 210, py - 65], start=180,
                 end=360, fill=(217, 119, 6), width=42)
        for dx, dy in ((-95, -80), (80, -95), (-25, 30), (45, 95),
                       (-70, 80)):
            draw.ellipse([px + dx - 34, py + dy - 34, px + dx + 34,
                          py + dy + 34], fill=coral)
    elif kind == "cookie":
        px, py, r = cx + 285, ground - 320 + bob, 175
        draw.ellipse([px - r, py - r, px + r, py + r], fill=(254, 215, 170),
                     outline=navy, width=10)
        for dx, dy in ((-80, -60), (55, -95), (95, 35), (-35, 75),
                       (-105, 45), (20, -5)):
            draw.ellipse([px + dx - 24, py + dy - 24, px + dx + 24,
                          py + dy + 24], fill=navy)
        # かじり跡
        draw.ellipse([px + r - 70, py - r - 30, px + r + 70, py - r + 110],
                     fill=BG_TOP)
    elif kind == "book":
        bx, by = cx + 40, ground - 360 + bob
        draw.polygon([(bx, by), (bx + 230, by - 42), (bx + 230, by + 250),
                      (bx, by + 292)], fill=(255, 255, 255), outline=navy,
                     width=10)
        draw.polygon([(bx + 460, by), (bx + 230, by - 42),
                      (bx + 230, by + 250), (bx + 460, by + 292)],
                     fill=(239, 246, 255), outline=navy, width=10)
        draw.line([bx + 230, by - 42, bx + 230, by + 250], fill=navy,
                   width=8)
        for i in range(4):
            yy = by + 45 + i * 52
            draw.line([bx + 36, yy, bx + 195, yy - 22], fill=(148, 163, 184),
                       width=9)
            draw.line([bx + 268, yy - 22, bx + 425, yy], fill=(148, 163, 184),
                       width=9)
    elif kind == "exercise":
        # ダンベルは1つだけ足元の床に横置き（浮いた2個は「H」に見える
        # ため廃止、2026-12-12）。バー＋両端のプレート積層で一目で分かる形に
        xx, yy = cx + 330, ground - 52
        draw.ellipse([xx - 230, ground - 18, xx + 230, ground + 14],
                     fill=(226, 232, 240))
        draw.line([xx - 200, yy, xx + 200, yy], fill=navy, width=26)
        for sx in (-1, 1):
            for off, hh, col in ((150, 104, navy), (188, 82, blue),
                                 (218, 58, coral)):
                px = xx + sx * off
                draw.rounded_rectangle([px - 24, yy - hh, px + 24, yy + hh],
                                       radius=16, fill=col)
    elif kind == "coffee":
        px, py = cx + 275, ground - 330 + bob
        draw.polygon([(px - 120, py - 110), (px + 120, py - 110),
                      (px + 88, py + 150), (px - 88, py + 150)],
                     fill=(255, 255, 255), outline=navy, width=12)
        draw.rectangle([px - 120, py - 45, px + 120, py + 35], fill=blue)
        draw.arc([px + 95, py - 80, px + 215, py + 80], start=270, end=90,
                 fill=navy, width=18)
        for dx in (-45, 35):
            pts = [(px + dx + 18 * math.sin((t * 2 + i * 0.7)),
                    py - 150 - i * 42) for i in range(4)]
            draw.line(pts, fill=(148, 163, 184), width=10)
    elif kind == "write":
        bx, by = cx + 60, ground - 390 + bob
        draw.rounded_rectangle([bx, by, bx + 380, by + 470], radius=18,
                               fill=(255, 255, 255), outline=navy, width=10)
        for i in range(5):
            yy = by + 70 + i * 72
            draw.line([bx + 42, yy, bx + 335, yy], fill=pale_blue, width=12)
        draw.line([bx + 300, by + 330, bx + 440, by + 150], fill=coral,
                  width=26)
        draw.polygon([(bx + 440, by + 150), (bx + 405, by + 205),
                      (bx + 465, by + 195)], fill=navy)
    elif kind in ("futon", "desk"):
        pass  # キャラ描画後にかぶせる（_draw_prop_overlay）
    # 地面ライン
    draw.line([cx - 430, ground + 6, cx + 560, ground + 6],
              fill=(203, 213, 225), width=8)


def _draw_prop_overlay(draw, kind, cx, ground, t):
    """布団・机などキャラにかぶせる小道具。"""
    navy = (15, 23, 42)
    if kind == "futon":
        # ベッド＋枕＋布団（下半身にかぶせて潜り込み感を出す）
        draw.rounded_rectangle([cx - 430, ground - 190, cx + 470, ground],
                               radius=26, fill=(191, 219, 254),
                               outline=navy, width=10)
        draw.rounded_rectangle([cx - 430, ground - 300, cx - 130,
                                ground - 165], radius=30,
                               fill=(255, 255, 255), outline=navy, width=10)
        draw.rounded_rectangle([cx - 150, ground - 265, cx + 470,
                                ground - 40], radius=42,
                               fill=(37, 99, 235), outline=navy, width=10)
        for i in range(3):
            yy = ground - 205 + i * 52
            draw.line([cx - 105, yy, cx + 425, yy], fill=(147, 197, 253),
                       width=10)
        # Zzz
        for i, (dx, dy, sz) in enumerate(((150, -520, 54), (225, -600, 72),
                                          (320, -700, 94))):
            draw_label(draw, (cx + dx, ground + dy + math.sin(t * 2 + i) * 8),
                       "Z", sz, (100, 116, 139), weight="num", kind="label")
    elif kind == "desk":
        # 机＋突っ伏し（机を体の前に置く）
        draw.rounded_rectangle([cx - 60, ground - 300, cx + 560,
                                ground - 245], radius=14,
                               fill=(255, 255, 255), outline=navy, width=10)
        for xx in (cx + 10, cx + 480):
            draw.line([xx, ground - 245, xx, ground], fill=navy, width=18)
        draw.rounded_rectangle([cx + 120, ground - 390, cx + 360,
                                ground - 300], radius=12,
                               fill=(239, 246, 255), outline=navy, width=8)
        for i in range(3):
            yy = ground - 362 + i * 24
            draw.line([cx + 145, yy, cx + 335, yy], fill=(148, 163, 184),
                       width=7)


_PROP_ACT_ACTION = {
    "smartphone": ("phone", "tired"), "futon": ("tired", "tired"),
    "pizza": ("surprise", "happy"), "cookie": ("surprise", "happy"),
    "book": ("read", "normal"), "desk": ("tired", "tired"),
    "alarm": ("surprise", "surprise"), "exercise": ("celebrate", "happy"),
    "coffee": ("idle", "normal"), "write": ("write", "think"),
}


def _comp_prop_act(img, draw, scene, index, t):
    """小道具シーン: 中央でダラけ君が具体物を演じ、博士は右で解説。"""
    kind = scene.get("_prop_act") or infer_prop_act(scene) or "smartphone"
    speaker = infer_speaker(scene, index)
    emotion = infer_emotion(scene)
    action, face = _PROP_ACT_ACTION.get(kind, ("idle", "normal"))
    if emotion in ("sad", "angry") and action == "celebrate":
        action, face = "tired", "tired"
    cx, ground = 700, 848
    # 背後の薄い円で主役を立てる（幾何学装飾ではなくスポット代わり）
    draw.ellipse([cx - 430, 215, cx + 560, 860],
                 fill=_blend(BG_TOP, (219, 234, 254), 0.55))
    if kind not in ("futon", "desk"):
        _draw_prop_object(draw, kind, cx, ground, t)
    else:
        draw.line([cx - 430, ground + 6, cx + 560, ground + 6],
                  fill=(203, 213, 225), width=8)
    # ダラけ君は左〜中央で大きく演じる。布団では横たわり気味に低く。
    d_h = 500 if kind == "futon" else 575
    d_cx = cx - 40 if kind == "futon" else cx
    draw_stick_anim(draw, d_cx, ground, d_h, action, t, flip=1,
                    face=face, character="dara",
                    speaking=(speaker == "darake"))
    if kind in ("futon", "desk"):
        _draw_prop_overlay(draw, kind, cx, ground, t)
    # ハック博士は右端で小さく解説（左右固定を維持）
    draw_stick_anim(draw, WIDTH - 205, 848, 330, "point", t, flip=-1,
                    face="normal", character="hack",
                    speaking=(speaker == "hack"))
    # 要点1つだけ右上にマーカー付きで（文字量を絞って絵を主役に）。
    # 吹き出し・セリフ・見出しと同じ文言は二重表示しない（正規化して
    # 包含判定し、別の要点を選ぶ。無ければ小道具の状況ラベルを出す）
    def _norm(s):
        return re.sub(r"[\s、。…・!！?？「」『』]", "", str(s or ""))
    _shown = [_norm(scene.get(k)) for k in
              ("display_text", "inner_text", "surface_text", "heading",
               "statement", "emphasis")]
    pts = []
    for _cand in _layout_points(scene, limit=4):
        _nc = _norm(_cand)
        if _nc and not any(_nc in s or s in _nc for s in _shown if s):
            pts = [_cand]
            break
    if not pts:
        _fallback = {"exercise": "筋トレ、3日で終了…",
                     "smartphone": "スマホで寝落ち…",
                     "futon": "布団から出られない…",
                     "desk": "机に突っ伏す毎日…",
                     "pizza": "つい食べすぎる…",
                     "cookie": "お菓子が止まらない…",
                     "alarm": "朝、起きられない…",
                     "book": "本を開いて3分で終了…",
                     "coffee": "コーヒーでごまかす…",
                     "write": "メモだけ増えていく…"}
        if kind in _fallback and _norm(_fallback[kind]) not in _shown:
            pts = [_fallback[kind]]
    if pts:
        alpha = _elem_alpha(scene, 0, 2)
        if alpha > 0:
            font, lines, size = fit_text(draw, pts[0], 470, 2, 64,
                                         POINT_MIN_SIZE, "heading")
            y = 250
            for line in lines:
                w = tracked_text_w(draw, line, font, size)
                # 右端見切れ防止: 画面内マージン（80px）に完全収納
                x = max(80, min(WIDTH - 80 - w, WIDTH - 345 - w / 2))
                draw_marker(draw, x, y - size * 0.30, w, size, kind="blue", alpha=alpha)
                bbox = draw.textbbox((0, 0), line, font=font)
                draw_tracked_text(draw, (x - bbox[0], y - bbox[1]), line,
                                  font, size, _fade_color(INK, alpha))
                _record_text_ink((x, y, x + w, y + size), size, "point",
                                 line)
                y += int(size * 1.3)
    if speaker == "hack":
        _speaker_bubble(draw, scene, index, t,
                        (WIDTH - 760, 430, WIDTH - 110, 520),
                        *_mouth_xy(WIDTH - 205, 848, 330, flip=-1))
    elif speaker == "darake":
        # 吹き出しは見出しの下・ダラけ君の左上（タイトルと被らず、
        # 頭にも重ならない位置。尻尾は頭の横へ）
        _speaker_bubble(draw, scene, index, t, (130, 245, 760, 335),
                        *_mouth_xy(d_cx, ground, d_h, flip=1))

def _comp_variety(img, draw, scene, index, t, duration, workdir, theme,
                  comp):
    """4レイアウトのうち data_hero / crowd / closeup を描く。

    共通ゾーン: 見出し y44〜196 / 内容 y205〜850 /
    下部20%（y864〜）は字幕専用セーフゾーン。
    キャラは左=ダラけ君（電球なし）/ 右=ハック博士（眼鏡）固定。
    群衆カットは主役の群衆・数字と重なるため左右キャラを置かない。
    クローズアップは話者・内容で darake / hack / statement に
    描き分け、同じ絵の繰り返しを避ける（2026-12-12）。
    """
    speaker = infer_speaker(scene, index)

    if comp == "prop_act":
        _comp_prop_act(img, draw, scene, index, t)
        draw = _redraw(img)
    elif comp == "crowd":
        # 群衆主役: 左右キャラは置かず、群衆と巨大％を全幅で見せる
        _draw_visual_content(img, draw, scene, index, t, duration,
                             workdir, theme, (110, 215, WIDTH - 110, 845))
        draw = _redraw(img)
    elif comp == "data_hero":
        # データ主役: 中央〜全体8割を巨大数字・グラフに使い、
        # キャラは隅に小さく置く。ただし図解自体がキャラを描く
        # 場合（再現図=2人 / カメラパン=ダラけ君）は重ねない
        # （4人分身バグの根絶。常にダラけ君1人・博士1人のみ）。
        _draw_visual_content(img, draw, scene, index, t, duration,
                             workdir, theme, (175, 215, WIDTH - 175, 845))
        draw = _redraw(img)
        _dtype_now = str(scene.get("diagram_type") or "").lower()
        _vtype_now = str(scene.get("visual_type") or "").lower()
        if _dtype_now == "scene":
            pass  # 再現図の中に2人いる
        elif _vtype_now == "camera_pan":
            _char_pair(draw, scene, index, t, None,
                       (WIDTH - 128, 850, 195))
        else:
            _char_pair(draw, scene, index, t, (128, 850, 195),
                       (WIDTH - 128, 850, 195))
    elif comp == "closeup":
        variant = _closeup_variant(scene, index)
        if variant == "statement":
            _comp_statement(img, draw, scene, index, t)
        elif variant == "hack":
            # 博士主役: 右に大きくクローズアップ（背後に薄い脳）、
            # 箇条書きは左側。時計ダラけ君は出さない
            _is_reenact = str(scene.get("diagram_type") or "").lower() == "scene"
            draw = _faint_brain_backdrop(img, WIDTH - 445, 500, 330)
            if not _is_reenact:
                _char_pair(draw, scene, index, t, None,
                           (WIDTH - 445, 850, 540))
            _draw_visual_content(img, draw, scene, index, t, duration,
                                 workdir, theme, (140, 330, 1090, 845))
            draw = _redraw(img)
            if speaker == "hack" and not _is_reenact:
                _speaker_bubble(draw, scene, index, t,
                                (WIDTH - 830, 200, WIDTH - 110, 290),
                                *_mouth_xy(WIDTH - 445, 850, 540,
                                           flip=-1))
        else:
            # ダラけ君主役: 左に大きく。背景は場面で描き分ける
            # （通常=薄い時計 / ダーク反転=カレンダー格子＋×印）
            dark = bool(scene.get("_dark_scene"))
            if dark:
                _calendar_backdrop(draw, 120, 235, 760, 800)
                _char_pair(draw, scene, index, t, (440, 850, 500),
                           (WIDTH - 215, 850, 285))
            else:
                _clock_backdrop(draw, 430, 520, 300)
                _char_pair(draw, scene, index, t, (430, 850, 520),
                           (WIDTH - 215, 850, 285))
            # 要点カード（右側・順番表示）
            _draw_visual_content(img, draw, scene, index, t, duration,
                                 workdir, theme, (860, 400, 1560, 845))
            draw = _redraw(img)
            if speaker == "darake":
                # 見出しとの余白確保のため吹き出しをキャラ右上へずらす
                _speaker_bubble(draw, scene, index, t, (395, 208, 1090, 298),
                                *_mouth_xy(430, 850, 520, flip=1))
            else:
                _speaker_bubble(draw, scene, index, t,
                                (WIDTH - 800, 200, WIDTH - 105, 290),
                                *_mouth_xy(WIDTH - 215, 850, 285,
                                           flip=-1))
        _emphasis_stamp(img, draw, scene, WIDTH // 2, 120, t)
    else:
        raise ValueError(f"unknown composition: {comp}")


def _redraw(img):
    from PIL import ImageDraw
    return ImageDraw.Draw(img, "RGBA")


def draw_header(draw, scene, section_title, index, total, dx=0):
    """大見出しのみ（章バッジは廃止）。dx は互換用に残すが使わない。"""
    _draw_heading(draw, scene)


def render_slide(scene, index, total, theme, section_title, out_path, workdir,
                 chart_progress=1.0, anim_base=False):
    """1シーンの静的フレームを構図A/B/Cで描く。

    anim_base=True では背景のみを返し、フレーム描画側で全要素を描く。
    """
    img = bg_image().convert("RGBA")
    if anim_base:
        return img
    img = render_scene_frame(img, scene, index, total, section_title,
                             1.6, 5.0, "", theme, workdir,
                             reveal_progress=1.0)
    if out_path:
        img.convert("RGB").save(out_path)
    return img


def render_chapter_card(section_no, section_title, out_path, anim_base=False):
    """章カードは文字と図形のみ。薄い巨大数字（？に見える）は廃止し、
    上部に小さな英語ラベル SECTION NN を添えるスッキリした構成。"""
    from PIL import ImageDraw
    apply_theme("unified", quiet=True)
    img = bg_image().convert("RGBA")
    draw = ImageDraw.Draw(img, "RGBA")
    draw_bg_pattern(draw, section_no)
    font, lines, size = fit_text(draw, section_title, 1560, 2, 150,
                                 HEADING_MIN_SIZE, "heading")
    total_h = len(lines) * int(size * 1.3)
    y = (HEIGHT - total_h) // 2 - 20
    # 英語ラベル（Montserrat、字間を広げて小さく）
    label = f"SECTION {section_no:02d}"
    lfont = get_font(44, "num")
    lw = text_w(draw, label, lfont) + 10 * (len(label) - 1)
    lx = (WIDTH - lw) / 2
    cx = lx
    for ch in label:
        draw.text((cx, y - 108), ch, font=lfont, fill=(37, 99, 235))
        cx += draw.textlength(ch, font=lfont) + 10
    _record_text_ink((lx, y - 108, lx + lw, y - 64), 44, "label", label)
    for line in lines:
        w = tracked_text_w(draw, line, font, size)
        # 蛍光マーカーは07_statementと同様に文字の下端35%・背後に
        # パステルブルーで敷く。章カードの大文字は字面がフォント枠の
        # 上寄りに出るため、実字面の下端へ合うよう少し下げる。
        draw_marker(draw, (WIDTH - w) / 2, y, w, size,
                    kind="blue")
        draw_label(draw, ((WIDTH - w) / 2, y), line, size, INK,
                   weight="heading", kind="heading")
        y += int(size * 1.3) + int(size * 0.22)
    pose = SECTION_POSES[(section_no - 1) % len(SECTION_POSES)]
    if out_path:
        img.convert("RGB").save(out_path)
    return img, (WIDTH // 2, y + 300, 240, pose)


# ---------------------------------------------------------------- サムネイル
# 2026-12-12 再構築（後にデータ・ストーリー構図へ全面刷新）:
# A〜Hの騒がしい装飾路線（集中線・斜めリボン・
# 二重太フチ・原色背景・紙吹雪・丸バッジ）を廃止し、I・J・Kの
# 「引き算デザイン」を拡大・洗練した主力5パターンに一本化する。
#   clean_statement    余白×巨大1フレーズ＋キャラ1人（I進化版）
#   clean_chart        シンプル図解1つ×結論ワード（J進化版）
#   clean_silhouette   ダーク1枚絵×鋭い一言（K進化版）
#   clean_giant_number 巨大数字×短文のみ（Bの騒がしさ抜き版）
#   clean_split        静かな2分割対比（A・Gの騒がしさ抜き版）
# 共通ルール: 背景はオフホワイト#F8FAFCか漆黒#0B1120のみ、文字は
# すべて水平・フチなし、色数は背景＋基本色＋アクセント1色
# （コーラルレッド#EF4444かブルー#2563EB）に厳格制限する。
# 旧A〜Kと旧10パターンの描画コードは明示指定時のみ残し、
# 自動選択では使わない。
THUMB_W, THUMB_H = 1280, 720
THUMB_PATTERNS = ["story_cliff_chart", "story_scale_tower",
                  "story_weight_crush", "story_crowd_pyramid",
                  "story_energy_drain"]
THUMB_MINIMAL_PATTERNS = tuple(THUMB_PATTERNS)
THUMB_OLD_PATTERNS = ["clean_statement", "clean_chart",
                      "clean_silhouette", "clean_giant_number",
                      "clean_split",
                      "diag_vs", "giant_number", "closeup_burst",
                      "bar_arrow_jump", "stamp_warning", "brain_xray",
                      "before_after", "two_choice_quiz",
                      "minimal_single_word", "minimal_data_graph",
                      "minimal_silhouette"]
THUMB_LEGACY_PATTERNS = [
    "sandwich_vs",        # 上下帯＋VS対比
    "left_text_stick",    # 左大文字＋右巨大棒人間
    "yellow_warning",     # 警告イエロー＋ストライプ
    "giant_question",     # 巨大な？
    "ab_split",           # 青/赤 斜め分割
    "center_impact",      # 赤背景＋集中線＋中央大文字
    "dark_minimal",       # ダークミニマル
    "diagonal_pop",       # 斜め配置ポップ
    "bubble_big_bottom",  # 吹き出し＋下部巨大文字
]
THUMB_TEXT_BOXES = []  # 検証用: 直近レンダリングの文字インク範囲


# sandwich_vs の配色バリエーション（上下帯・中央背景・ラベル）
SANDWICH_PALETTES = [
    {"top": (13, 27, 62), "bottom": (239, 68, 68),
     "bg": ((255, 255, 255), (226, 232, 240)), "burst": (203, 213, 225)},
    {"top": (185, 28, 28), "bottom": (13, 27, 62),
     "bg": ((254, 249, 195), (253, 224, 171)), "burst": (252, 211, 77)},
    {"top": (22, 101, 52), "bottom": (190, 24, 93),
     "bg": ((240, 253, 244), (220, 252, 231)), "burst": (134, 239, 172)},
    {"top": (88, 28, 135), "bottom": (234, 88, 12),
     "bg": ((250, 245, 255), (237, 233, 254)), "burst": (196, 181, 253)},
    {"top": (17, 24, 39), "bottom": (239, 68, 68),
     "bg": ((254, 252, 232), (254, 240, 138)), "burst": (250, 204, 21)},
    {"top": (12, 74, 110), "bottom": (22, 101, 52),
     "bg": ((240, 249, 255), (224, 242, 254)), "burst": (125, 211, 252)},
]



_THUMB_NUMBER_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(%|％|倍|割|分|秒|日|回|個|つ|人|円|時間)")
_THUMB_STRONG_UNITS = ("%", "％", "倍", "割")


def _thumb_number_token(data):
    """サムネで巨大表示する数字トークン（例 10倍 / 88% / 100回）を探す。

    台本データの thumb_number があれば優先。なければサムネ文言→タイトル→
    core_message の順に探し、%・倍・割など衝撃の大きい単位を優先する。
    """
    data = data or {}
    explicit = str(data.get("thumb_number") or "").strip()
    if explicit:
        return explicit
    texts = [str(data.get(k) or "") for k in
             ("thumb_bottom", "thumb_top", "title", "core_message")]
    found = []
    for text in texts:
        for m in _THUMB_NUMBER_RE.finditer(text):
            found.append((m.group(2) in _THUMB_STRONG_UNITS,
                          m.group(1) + m.group(2)))
    if not found:
        return ""
    found.sort(key=lambda t: not t[0])
    return found[0][1]


# 旧パターン名のヒントが来たら洗練5パターンの対応先へ読み替える
_THUMB_HINT_ALIASES = {
    "diag_vs": "story_weight_crush", "before_after": "story_scale_tower",
    "two_choice_quiz": "story_weight_crush",
    "giant_number": "story_scale_tower",
    "closeup_burst": "story_energy_drain",
    "brain_xray": "story_energy_drain",
    "minimal_silhouette": "story_energy_drain",
    "bar_arrow_jump": "story_cliff_chart",
    "minimal_data_graph": "story_cliff_chart",
    "stamp_warning": "story_weight_crush",
    "minimal_single_word": "story_crowd_pyramid",
    "clean_statement": "story_crowd_pyramid",
    "clean_chart": "story_cliff_chart",
    "clean_silhouette": "story_energy_drain",
    "clean_giant_number": "story_scale_tower",
    "clean_split": "story_weight_crush",
}


def choose_thumb_pattern(history, data=None):
    """データ・ストーリー構図5パターンから企画の切り口で選ぶ。

    - 急落・脱落・率の変化を統計チャートで見せる → story_cliff_chart
    - 倍・回数・日数の圧倒的縮尺差 → story_scale_tower
    - TODO/タスクの重圧・抱える vs 絞る対比 → story_weight_crush
    - 100人分布・上位〇%の生存者可視化 → story_crowd_pyramid
    - スマホ依存・脳バッテリー消耗の仕組み図解 → story_energy_drain
    旧パターンのヒントは対応する新パターンへ読み替える。
    直前動画と同パターンになる場合は、次点との差が小さいときだけ回避。
    """
    data = data or {}
    hint = str(data.get("thumb_pattern_hint") or "").strip()
    hint = _THUMB_HINT_ALIASES.get(hint, hint)
    if hint in THUMB_PATTERNS:
        return hint
    text = " ".join(str(data.get(k) or "") for k in
                    ("title", "theme", "thumb_top", "thumb_bottom",
                     "thumb_minimal", "core_message", "sub_topic"))
    scores = {q: 0.0 for q in THUMB_PATTERNS}
    scores["story_cliff_chart"] = 1.0  # 既定は精密データチャート
    token = _thumb_number_token(data)
    if any(w in text for w in ("急落", "脱落", "折れ線", "グラフ",
                               "日目", "完了率", "成功率", "半減",
                               "消える", "続かない", "三日坊主")):
        scores["story_cliff_chart"] += 4
    if token:
        unit = _THUMB_NUMBER_RE.search(token)
        if unit and unit.group(2) in ("倍", "回", "日") \
                and float(unit.group(1)) >= 10:
            scores["story_scale_tower"] += 5
        if unit and unit.group(2) in ("%", "％"):
            scores["story_cliff_chart"] += 2
            scores["story_crowd_pyramid"] += 2
    if any(w in text for w in ("倍", "タワー", "積み重ね", "年間",
                               "100回", "300日", "縮尺", "高さ")):
        scores["story_scale_tower"] += 3
    if any(w in text for w in ("TODO", "タスク", "やることリスト",
                               "抱える", "絞る", "リスト", "付箋",
                               "重圧", "押し潰", "10個", "3つ")):
        scores["story_weight_crush"] += 4
    if data.get("thumb_a") and data.get("thumb_b"):
        scores["story_weight_crush"] += 3
    if any(w in text for w in ("100人", "上位", "分布", "何人",
                               "生存", "ピラミッド", "少数派",
                               "大多数", "みんな")):
        scores["story_crowd_pyramid"] += 4
    if any(w in text for w in ("スマホ", "依存", "中毒", "通知",
                               "バッテリー", "電池", "消耗", "溶ける",
                               "脳内", "ドーパミン", "SNS")):
        scores["story_energy_drain"] += 4
    videos = (history or {}).get("videos") or []
    last = videos[-1].get("thumb_pattern") if videos else None
    ranked = sorted(THUMB_PATTERNS, key=lambda q: -scores[q])
    if ranked[0] == last and scores[ranked[0]] - scores[ranked[1]] <= 1:
        return ranked[1]
    return ranked[0]

_THUMB_HIGHLIGHT_WORDS = (
    # 複合語を先に（単語の真っ二つ分割を防ぐ）
    "三日坊主", "逆効果", "勘違い", "思い込み", "先延ばし", "集中力",
    "完了率", "成功率", "バッテリー", "NG行動", "依存", "スマホ",
    "停止", "危険", "完了", "成功", "失敗", "集中", "消える", "半分",
    "脳内", "脳", "バグ", "逆転", "別人", "挫折", "急上昇", "急落")
_THUMB_PARTICLES = ("でも", "だけ", "ほど", "から", "まで", "より",
                    "は", "が", "を", "に", "で", "と", "も", "の")


def _thumb_segments(text, sub_color, accent_color):
    """1行を「サブ（通常）＋強調キーワード（大きく色変え）」に分割する。

    強調指定は3通り受け付ける（2026-12-12 バグ修正）:
    - dict {"sub": "三日坊主でも", "em": "年間300日"}（em を強調）
    - マークアップ "三日坊主でも【年間300日】" / "**年間300日**"
    - 文字列のみ: 数字＋単位 → 複合語・パワーワード → 文節境界の順に
      探し、単語の途中で絶対に切らない。見つからなければ全体を強調。
    戻り値: [(文字列, 色, サイズ倍率), ...]
    """
    if isinstance(text, dict):
        sub = str(text.get("sub") or "")
        em = str(text.get("em") or "")
        segs = []
        if sub:
            segs.append((sub, sub_color, 1.0))
        if em:
            segs.append((em, accent_color, 1.45))
        return segs
    text = str(text or "").strip()
    if not text:
        return []
    for pat in (r"【(.+?)】", r"\*\*(.+?)\*\*"):
        m = re.search(pat, text)
        if m:
            segs = []
            if text[:m.start()]:
                segs.append((text[:m.start()], sub_color, 1.0))
            segs.append((m.group(1), accent_color, 1.45))
            if text[m.end():]:
                segs.append((text[m.end():], sub_color, 1.0))
            return segs
    # 「1日目：挫折」「A：毎日1時間」型はコロンで区切り、後半を強調。
    # 数字側（1日）だけを強調すると「目」など単語の途中で切れるため。
    for sep in ("：", ":"):
        if sep in text:
            label, _, value = text.partition(sep)
            if label and value:
                return [(label + sep, sub_color, 1.0),
                        (value, accent_color, 1.45)]
    span = None
    matches = list(_THUMB_NUMBER_RE.finditer(text))
    if matches:
        # 数字が複数ある場合は衝撃の大きい方を強調（B：3日坊主100回
        # では「3日」ではなく「100回」。単語の真っ二つを防ぐ）
        m = max(matches, key=lambda mm: (
            mm.group(2) in _THUMB_STRONG_UNITS, float(mm.group(1))))
        # 数字の直前の接頭は「年間300日」のような決まった語だけ同じ
        # 強調に含める。「完了率10倍」の「完了率」は独立した単語なので
        # 含めず、「完了率」＋「10倍」の自然な区切りで分ける
        # （旧実装は直前2漢字を無条件に含め「完」＋「了率10倍」と
        # 単語の途中で色・サイズが変わっていた）。
        a = m.start()
        for prefix in ("年間", "月間", "週間", "合計", "最大", "わずか"):
            if text[:a].endswith(prefix):
                a -= len(prefix)
                break
        b = m.end()
        while b < len(text) and text[b] in "！？!?":
            b += 1
        span = (a, b)
    else:
        for w in _THUMB_HIGHLIGHT_WORDS:
            i = text.find(w)
            if i >= 0:
                span = (i, i + len(w))
                break
    if span is None:
        # 文節境界（助詞の直後）で切って前半を強調。機械的な文字数
        # 分割はしない（「三日坊主でも」→「三日坊主」＋「でも」）
        for i in range(2, len(text)):
            for part in _THUMB_PARTICLES:
                if text.startswith(part, i) and i + len(part) >= len(text) - 1:
                    span = (0, i)
                    break
            if span:
                break
    if span is None:
        return [(text, accent_color, 1.45)]
    a, b = span
    segs = []
    if text[:a]:
        segs.append((text[:a], sub_color, 1.0))
    segs.append((text[a:b], accent_color, 1.45))
    if text[b:]:
        segs.append((text[b:], sub_color, 1.0))
    return segs


# 心理・警告・シリアス強調ワード（極太明朝 Noto Serif JP Black で描く）
_THUMB_CRISIS_WORDS = (
    "逆効果", "脳が停止", "停止", "挫折", "危険", "依存", "失敗",
    "禁止", "やめろ", "危機", "中毒", "暴走", "フリーズ", "壊れる",
    "消える", "急落", "低下", "半減", "NG行動")


def _thumb_gradient_pair(col):
    """強調色に対する縦グラデーション（上→下）。対象外は None。"""
    r, g, b = col[:3]
    if r > 180 and g < 110 and b < 110:  # 赤系
        return ((255, 75, 75), (220, 38, 38))
    if r > 200 and g > 150 and b < 110:  # 黄系
        return ((254, 240, 138), (245, 158, 11))
    if b > 180 and r < 130:  # 青系
        return ((96, 165, 250), (37, 99, 235))
    return None


def _paste_gradient_text(base_img, items, pair):
    """items=[(x, y, text, font)] を縦グラデーションで base_img に描く。"""
    from PIL import Image, ImageDraw
    mask = Image.new("L", base_img.size, 0)
    mdraw = ImageDraw.Draw(mask)
    for x, y, text, font in items:
        mdraw.text((x, y), text, font=font, fill=255)
    bbox = mask.getbbox()
    if not bbox:
        return
    gw, gh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    grad = Image.new("RGBA", (gw, gh))
    gpx = grad.load()
    top, bottom = pair
    for yy in range(gh):
        t = yy / max(1, gh - 1)
        row = tuple(int(top[i] + (bottom[i] - top[i]) * t)
                    for i in range(3)) + (255,)
        for xx in range(gw):
            gpx[xx, yy] = row
    base_img.paste(grad, (bbox[0], bbox[1]), mask.crop(bbox))


def _composite_layer(base_img, layer):
    if base_img.mode == "RGBA":
        base_img.alpha_composite(layer)
    else:
        base_img.paste(layer, (0, 0), layer)


def _rotate_layer_2x(layer, pil_angle, center):
    """最終サイズのレイヤーを2倍に拡大して回転し LANCZOS で戻す。"""
    from PIL import Image
    big = layer.resize((layer.width * 2, layer.height * 2), Image.LANCZOS)
    rotated = big.rotate(pil_angle, resample=Image.BICUBIC,
                         center=(center[0] * 2, center[1] * 2))
    return rotated.resize(layer.size, Image.LANCZOS)


def _downscale_rotated(big_layer, pil_angle, center2, out_size):
    """2倍解像度で描画済みレイヤーを回転し LANCZOS で最終サイズへ。"""
    from PIL import Image
    rotated = big_layer.rotate(pil_angle, resample=Image.BICUBIC,
                               center=center2)
    return rotated.resize(out_size, Image.LANCZOS)
def _thumb_rich_text(draw, box, text, sub_color=(255, 255, 255),
                     accent_color=(250, 204, 21), max_size=150,
                     align="center", angle=0, borderless=False, shadow=True):
    # Dela / Noto Serif JP Black / Anton, gradient accent, 4-pass,
    # proportional stroke, borderless ribbon mode, baseline aligned,
    # angled text rendered at 2x and downscaled with LANCZOS.
    if isinstance(text, dict):
        plain = str(text.get("sub") or "") + str(text.get("em") or "")
    else:
        plain = re.sub(r"【|】|\*\*", "", str(text or ""))
    if not plain.strip():
        return 0
    x0, y0, x1, y1 = box
    if angle:
        from PIL import Image, ImageDraw
        base_img = draw._image
        layer = Image.new("RGBA", (base_img.width * 2,
                                   base_img.height * 2), (0, 0, 0, 0))
        size = _thumb_rich_text(
            ImageDraw.Draw(layer, "RGBA"),
            (x0 * 2, y0 * 2, x1 * 2, y1 * 2), text,
            sub_color=sub_color, accent_color=accent_color,
            max_size=max_size * 2, align=align, angle=0,
            borderless=borderless, shadow=shadow)
        rotated = _downscale_rotated(layer, -angle,
                                     ((x0 + x1), (y0 + y1)), base_img.size)
        _composite_layer(base_img, rotated)
        return size // 2
    segs = _thumb_segments(text, sub_color, accent_color)
    crisis_spans = []
    for w in _THUMB_CRISIS_WORDS:
        start = 0
        while True:
            i = plain.find(w, start)
            if i < 0:
                break
            crisis_spans.append((i, i + len(w)))
            start = i + len(w)

    def char_font(ch, size, idx, scale=1.45):
        if ch.isascii() and (ch.isdigit() or ch.isalpha() or ch in ".%"):
            weight = "anton"
        elif any(a <= idx < b for a, b in crisis_spans):
            weight = "serifblack"
        elif scale > 1.0:
            weight = "dela"
        else:
            # サブの小文字はDelaだと字面が潰れるため Zen Kaku Black
            weight = "heading"
        return get_font(max(20, int(size)), weight)

    def black_w(size, scale=1.45):
        if borderless:
            return 0
        # 強調は黒0.11/白0.05。サブ小文字は字面が潰れないよう細めに比例
        return max(3, int(size * (0.11 if scale > 1.0 else 0.07)))

    def white_w(size, scale=1.45):
        if borderless:
            return 0
        return max(2, int(size * (0.05 if scale > 1.0 else 0.03)))

    def layout(base):
        glyphs = []
        cx = 0.0
        idx = 0
        top_rel, bot_rel = 0.0, 0.0
        for seg_text, col, scale in segs:
            size = base * scale
            for ch in seg_text:
                font = char_font(ch, size, idx, scale)
                ascent, _descent = font.getmetrics()
                bb = draw.textbbox((0, 0), ch, font=font)
                top_rel = min(top_rel, bb[1] - ascent)
                bot_rel = max(bot_rel, bb[3] - ascent)
                adv = draw.textlength(ch, font=font) + black_w(size, scale) * 1.2
                glyphs.append([cx, ch, font, size, col, scale, ascent])
                cx += adv
                idx += 1
        total_w = cx + black_w(base * 1.45) * 0.8
        total_h = (bot_rel - top_rel) + black_w(base * 1.45) * 2
        return glyphs, total_w, total_h, top_rel

    base = float(max_size)
    while base > 34:
        _g, w, h, _t = layout(base)
        if w <= (x1 - x0) and h <= (y1 - y0):
            break
        base -= 4
    glyphs, w, h, top_rel = layout(base)
    if align == "left":
        start_x = x0 + black_w(base * 1.45)
    elif align == "right":
        start_x = x1 - w
    else:
        start_x = x0 + ((x1 - x0) - w) / 2
    baseline = y0 + max(0.0, ((y1 - y0) - h) / 2) \
        - top_rel + black_w(base * 1.45)
    placed = [(start_x + gx, baseline - ascent, ch, font, size, col, scale)
              for gx, ch, font, size, col, scale, ascent in glyphs]
    for cx, y, ch, font, size, col, _scale in placed:
        if not shadow:
            break
        if borderless:
            draw.text((cx + size * 0.02, y + size * 0.025), ch, font=font,
                      fill=(0, 0, 0, 110))
        else:
            draw.text((cx + size * 0.045, y + size * 0.05), ch, font=font,
                      fill=(0, 0, 0), stroke_width=black_w(size, _scale),
                      stroke_fill=(0, 0, 0))
    if not borderless:
        for cx, y, ch, font, size, col, _scale in placed:
            draw.text((cx, y), ch, font=font, fill=(0, 0, 0),
                      stroke_width=black_w(size, _scale),
                      stroke_fill=(0, 0, 0))
        for cx, y, ch, font, size, col, _scale in placed:
            draw.text((cx, y), ch, font=font, fill=(255, 255, 255),
                      stroke_width=white_w(size, _scale),
                      stroke_fill=(255, 255, 255))
    grad_groups = {}
    for cx, y, ch, font, size, col, scale in placed:
        pair = _thumb_gradient_pair(col) if scale > 1.0 else None
        if pair:
            grad_groups.setdefault(pair, []).append((cx, y, ch, font))
        else:
            draw.text((cx, y), ch, font=font, fill=col)
    for pair, items in grad_groups.items():
        _paste_gradient_text(draw._image, items, pair)
    THUMB_TEXT_BOXES.append((x0, y0, x1, y1))
    return int(base)


def _thumb_minimal_text(draw, box, text, color=(15, 23, 42),
                        accent=(220, 38, 38), max_size=120,
                        align="left"):
    """引き算サムネ用: フチなし極太明朝の短い1フレーズ。

    数字だけ赤/青で強調し、それ以外は単色。装飾・影・縁取りなし。
    """
    text = str(text or "").strip()
    if not text:
        return 0
    x0, y0, x1, y1 = box
    size = float(max_size)
    while size > 30:
        font = get_font(int(size), "serifblack")
        tracking = size * 0.04
        w = sum(draw.textlength(ch, font=font) + tracking
                for ch in text) - tracking
        if w <= x1 - x0 and size * 1.25 <= y1 - y0:
            break
        size -= 4
    font = get_font(int(size), "serifblack")
    tracking = size * 0.04
    widths = [draw.textlength(ch, font=font) for ch in text]
    total = sum(widths) + tracking * (len(text) - 1)
    if align == "right":
        cx = x1 - total
    elif align == "center":
        cx = x0 + (x1 - x0 - total) / 2
    else:
        cx = x0
    ascent, _ = font.getmetrics()
    bb = draw.textbbox((0, 0), text, font=font)
    y = y0 + (y1 - y0 - (bb[3] - bb[1])) / 2 - bb[1]
    for ch, cw in zip(text, widths):
        col = accent if (ch.isdigit() or ch in "%％") else color
        draw.text((cx, y), ch, font=font, fill=col)
        cx += cw + tracking
    THUMB_TEXT_BOXES.append((x0, y0, x1, y1))
    return int(size)



# ---- 洗練・引き算サムネ共通（2026-12-12 再構築）----
CLEAN_BG = (248, 250, 252)
CLEAN_DARK = (11, 17, 32)
CLEAN_INK = (15, 23, 42)
CLEAN_RED = (239, 68, 68)
CLEAN_BLUE = (37, 99, 235)
CLEAN_GRAY = (148, 163, 184)
# YouTube右下の再生時間バッジ（幅約18%×高さ約15%）セーフゾーン。
# 重要な文字・数値・主役キャラは x>THUMB_SAFE_X かつ y>THUMB_SAFE_Y の
# 右下隅に置かない（2026-12-12 最終微調整）。
THUMB_SAFE_X = int(THUMB_W * 0.82)   # 1050
THUMB_SAFE_Y = int(THUMB_H * 0.85)   # 612
# パターン別サムネ文言の文字数上限（プロンプトと描画フォールバック共通）。
# 上限超過でも _clean_text の実測縮小で枠内に収めて崩さない。
CLEAN_TEXT_LIMITS = {"clean_statement": 8, "clean_chart": 8,
                     "clean_silhouette": 6, "clean_split": 6}


def _clean_bg(dark=False, grid=True):
    """オフホワイト/漆黒の無地背景（ごく薄い方眼のみ可）。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (THUMB_W, THUMB_H),
                    CLEAN_DARK if dark else CLEAN_BG)
    if grid and not dark:
        draw = ImageDraw.Draw(img, "RGBA")
        for gx in range(0, THUMB_W + 1, 80):
            draw.line([gx, 0, gx, THUMB_H], fill=(226, 232, 240), width=1)
        for gy in range(0, THUMB_H + 1, 80):
            draw.line([0, gy, THUMB_W, gy], fill=(226, 232, 240), width=1)
    return img


def _clean_accent_span(text):
    """強調する1単語の範囲を返す（単語の途中で色を変えない）。

    優先順: マークアップ → 数字＋単位 → 複合語・パワーワード →
    文末の述語（ムダ。/溶ける。等の最後の文節）。
    """
    text = str(text or "")
    m = re.search(r"【([^】]+)】|\*\*([^*]+)\*\*", text)
    if m:
        return (m.start(), m.end(), m.group(1) or m.group(2))
    m = _THUMB_NUMBER_RE.search(text)
    if m:
        end = m.end()
        if text[end:end + 1] == "目":  # 「4日目」を単語として一体に
            end += 1
        return (m.start(), end, text[m.start():end])
    for w in _THUMB_HIGHLIGHT_WORDS:
        i = text.find(w)
        if i >= 0:
            return (i, i + len(w), w)
    core = text.rstrip("。！？!?")
    if text != core and len(core) <= 5:
        # 「ムダ。」のような短い文末述語は句点まで全体をアクセントにする
        return (0, len(text), text)
    for part in ("は", "が", "を", "に", "で"):
        i = core.rfind(part)
        if 0 < i < len(core) - 1 and len(core) - i - 1 <= 4:
            return (i + 1, len(core), core[i + 1:])
    return None


def _clean_text(draw, box, text, color=CLEAN_INK, accent=CLEAN_RED,
                max_size=160, align="left", weight="serifblack",
                marker=False):
    """水平・フチなしの巨大1フレーズ。重要1単語だけアクセント色。

    サイズは全文字同一（単語途中で色・サイズを変えない）。
    marker=True のときは強調語の下にマーカー線を引く。
    """
    raw = str(text or "").strip()
    if not raw:
        return 0
    if "\n" in raw:
        lines = [ln for ln in raw.split("\n") if ln.strip()]
        x0, y0, x1, y1 = box
        lh = (y1 - y0) / len(lines)
        return min(_clean_text(draw, (x0, y0 + i * lh, x1,
                                       y0 + (i + 1) * lh), ln,
                               color=color, accent=accent,
                               max_size=max_size, align=align,
                               weight=weight, marker=marker)
                   for i, ln in enumerate(lines))
    span = _clean_accent_span(raw)
    if span and ("【" in raw or "**" in raw):
        clean = raw.replace("【", "").replace("】", "").replace("**", "")
        i = clean.find(span[2])
        span = (i, i + len(span[2]), span[2]) if i >= 0 else None
        raw = clean
    x0, y0, x1, y1 = box
    size = float(max_size)
    while size > 28:
        font = get_font(int(size), weight)
        tracking = size * 0.02
        w = sum(draw.textlength(ch, font=font) + tracking
                for ch in raw) - tracking
        if w <= x1 - x0 and size * 1.22 <= y1 - y0:
            break
        size -= 4
    font = get_font(int(size), weight)
    tracking = size * 0.02
    widths = [draw.textlength(ch, font=font) for ch in raw]
    total = sum(widths) + tracking * (len(raw) - 1)
    if align == "right":
        cx = x1 - total
    elif align == "center":
        cx = x0 + (x1 - x0 - total) / 2
    else:
        cx = x0
    bb = draw.textbbox((0, 0), raw, font=font)
    y = y0 + (y1 - y0 - (bb[3] - bb[1])) / 2 - bb[1]
    accent_box = None
    for idx, (ch, cw) in enumerate(zip(raw, widths)):
        col = accent if (span and span[0] <= idx < span[1]) else color
        if span and idx == span[0]:
            accent_box = [cx, None]
        draw.text((cx, y), ch, font=font, fill=col)
        cx += cw + tracking
        if span and idx == span[1] - 1 and accent_box is not None:
            accent_box[1] = cx - tracking
    if marker and accent_box and accent_box[1]:
        my = y + bb[3] + size * 0.10
        draw.line([accent_box[0], my, accent_box[1], my],
                  fill=accent, width=max(6, int(size * 0.07)))
    THUMB_TEXT_BOXES.append((x0, y0, x1, y1))
    return int(size)


def _thumb_stick(draw, cx, ground, h, action, t, character,
                 dark_bg=True, flip=1, clean=False):
    """サムネ用棒人間: 頭・胴体・手足を必ず同じ単色で描く。

    ダーク背景=全身ライトグレー #CBD5E1、白背景=全身チャコール/濃紺。
    頭だけ別色のパンダ/心霊化を防ぐ（2026-12-12 バグ修正）。
    """
    col = (203, 213, 225) if dark_bg else (30, 41, 59)
    # 聞き手マーク（博士のうなずき弧）は頭頂のゴミ線に見えるため
    # サムネでは描かない。汗も腕と重ならないよう控えめに。
    draw_stick_anim(draw, cx, ground, h, action, t, flip=flip,
                    ink=col, head=col, character=character,
                    listener_marks=False,
                    sweat_scale=0.0 if clean else 0.68)


def _thumb_bust(draw, cx, action, t, character="dara", dark_bg=True,
                flip=1, h=680, ground=1010, col_override=None,
                sweat=True):
    """上半身ドアップ: 胸〜両肩・腕のポーズが見える専用描画。

    全身棒人間をそのまま拡大すると頭だけ巨大化し、肩と腕が頭と
    画面下に隠れて「丸い頭＋細い棒」のお団子シルエットになる。
    そのため頭は相対的に小さく、肩幅と腕を大きく取った上半身
    専用の比率で描く（1.5〜1.7倍相当）。全身単色ルールは維持。
    """
    col = col_override or ((203, 213, 225) if dark_bg else (30, 41, 59))
    m = 1 if flip >= 0 else -1
    r = h * 0.155
    head_cx = cx + m * h * 0.02
    head_cy = ground - h * 0.90
    sh_y = ground - h * 0.69
    lw = max(16, int(h * 0.045))
    # 腕の手先（ポーズ別）。両肩・両腕が画面内に収まる位置に置く
    if action == "surprise":
        hands = [(cx - h * 0.30, sh_y - h * 0.24),
                 (cx + h * 0.30, sh_y - h * 0.24)]
    elif action == "celebrate":
        hands = [(cx - h * 0.32, sh_y - h * 0.30),
                 (cx + h * 0.32, sh_y - h * 0.30)]
    elif action == "tired":
        hands = [(cx - h * 0.26, sh_y + h * 0.26),
                 (cx + h * 0.26, sh_y + h * 0.26)]
    else:  # idle 等: 片手上げ・片手下げの説明ジェスチャー
        hands = [(cx - m * h * 0.28, sh_y + h * 0.16),
                 (cx + m * h * 0.30, sh_y - h * 0.18)]
    # 胴体（肩から画面下へ見切れ）
    draw.line([cx, sh_y, cx, ground + h * 0.10], fill=col, width=lw)
    # 両肩〜腕（肘を外へ張って肩幅を見せる）
    for hx, hy in hands:
        side = 1 if hx >= cx else -1
        elbow = (cx + side * h * 0.24, (sh_y + hy) / 2 + h * 0.05)
        _seg(draw, (cx, sh_y), elbow, (hx, hy), col, lw)
        draw.ellipse([hx - lw * 0.55, hy - lw * 0.55,
                      hx + lw * 0.55, hy + lw * 0.55], fill=col)
    draw.ellipse([cx - lw / 2, sh_y - lw / 2, cx + lw / 2, sh_y + lw / 2],
                 fill=col)
    # 頭（単色シルエット＋白丸目。博士は眼鏡で区別、頭頂ピンなし）
    draw.ellipse([head_cx - r, head_cy - r, head_cx + r, head_cy + r],
                 fill=col)
    lum = 0.299 * col[0] + 0.587 * col[1] + 0.114 * col[2]
    face_ink = (15, 23, 42) if lum > 140 else (248, 250, 252)
    face = {"surprise": "surprise", "celebrate": "happy",
            "tired": "tired"}.get(action, "normal")
    _draw_face(draw, head_cx, head_cy, r, face, face_ink, t,
               look_dx=m * r * 0.08)
    if character == "hack":
        glass = (15, 23, 42) if lum > 140 else (248, 250, 252)
        ex, ey, gr = r * 0.38, head_cy - r * 0.08, r * 0.32
        for sgn in (-1, 1):
            bx = head_cx + sgn * ex
            draw.ellipse([bx - gr, ey - gr * 0.82, bx + gr, ey + gr * 0.82],
                         outline=glass, width=max(3, int(r * 0.10)))
        draw.line([head_cx - ex + gr, ey, head_cx + ex - gr, ey],
                  fill=glass, width=max(3, int(r * 0.10)))
    elif face != "happy" and sweat:
        # 汗は控えめに（腕と重ならない小ささ・位置）
        for sgn in (-1, 1):
            sx = head_cx + sgn * r * 1.22
            sy = head_cy - r * 0.35 + (r * 0.30 if sgn > 0 else 0)
            sr = r * 0.115
            draw.polygon([(sx, sy - sr * 1.5), (sx - sr * 0.8, sy + sr * 0.4),
                          (sx + sr * 0.8, sy + sr * 0.4)],
                         fill=(96, 165, 250))
            draw.ellipse([sx - sr * 0.8, sy, sx + sr * 0.8,
                          sy + sr * 1.4], fill=(96, 165, 250))


def _thumb_grid_bg(base=(248, 250, 252), grid=(203, 213, 225), step=72):
    """真っ白〜極薄グレーの方眼背景（B/Dのハイコントラスト用）。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (THUMB_W, THUMB_H), base)
    draw = ImageDraw.Draw(img, "RGBA")
    for gx in range(0, THUMB_W + 1, step):
        draw.line([gx, 0, gx, THUMB_H], fill=grid, width=2)
    for gy in range(0, THUMB_H + 1, step):
        draw.line([0, gy, THUMB_W, gy], fill=grid, width=2)
    return img


def _thumb_ribbon(draw, box, text, fill, sub_color=(255, 255, 255),
                  accent_color=(250, 204, 21), max_size=96, angle=-5):
    """斜め帯（リボン座布団）＋極太文字。帯と文字を同じ角度で傾ける。"""
    from PIL import Image, ImageDraw
    x0, y0, x1, y1 = box
    base_img = draw._image
    # 2倍解像度で帯と文字を描画・回転し LANCZOS 縮小合成（ジャギー解消）。
    # リボン上の文字はフチなし（borderless）で小文字潰れをゼロにする。
    layer = Image.new("RGBA", (base_img.width * 2, base_img.height * 2),
                      (0, 0, 0, 0))
    ldraw = ImageDraw.Draw(layer, "RGBA")
    skew = 68
    ldraw.polygon([(x0 * 2 + skew, y0 * 2), (x1 * 2, y0 * 2),
                   (x1 * 2 - skew, y1 * 2), (x0 * 2, y1 * 2)],
                  fill=fill, outline=(255, 255, 255), width=12)
    _thumb_rich_text(ldraw, ((x0 + 56) * 2, (y0 + 6) * 2,
                             (x1 - 56) * 2, (y1 - 6) * 2), text,
                     sub_color=sub_color, accent_color=accent_color,
                     max_size=max_size * 2, angle=0, borderless=True)
    rotated = _downscale_rotated(layer, -angle, ((x0 + x1), (y0 + y1)),
                                 base_img.size)
    _composite_layer(base_img, rotated)


def _thumb_vignette(img, strength=170):
    """周囲を暗く落とすビネットを重ねる。"""
    from PIL import Image
    sw, sh = 320, 180
    small = Image.new("L", (sw, sh), 0)
    px = small.load()
    for yy in range(sh):
        for xx in range(sw):
            dx, dy = (xx - sw / 2) / (sw / 2), (yy - sh / 2) / (sh / 2)
            d = min(1.0, (dx * dx + dy * dy) ** 0.5)
            px[xx, yy] = int(strength * max(0.0, d - 0.45) / 0.55)
    alpha = small.resize(img.size, Image.BICUBIC)
    black = Image.new("RGBA", img.size, (0, 0, 0, 255))
    black.putalpha(alpha)
    return Image.alpha_composite(img.convert("RGBA"), black)


def _choose_thumb_pattern_legacy(history):
    """サムネ10パターンを回す（2026-12-12 ユーザー指示で復活）。

    直近4本で使ったパターンは避け、その中で最も長く使っていない
    ものを選ぶ。
    """
    videos = (history or {}).get("videos") or []
    recent = [v.get("thumb_pattern") for v in videos[-4:]
              if v.get("thumb_pattern") in THUMB_LEGACY_PATTERNS]
    last_used = {}
    for idx, v in enumerate(videos):
        if v.get("thumb_pattern") in THUMB_LEGACY_PATTERNS:
            last_used[v["thumb_pattern"]] = idx
    candidates = [q for q in THUMB_LEGACY_PATTERNS if q not in recent] \
        or list(THUMB_LEGACY_PATTERNS)
    return min(candidates,
               key=lambda q: (last_used.get(q, -1),
                              THUMB_LEGACY_PATTERNS.index(q)))


def choose_design(data, history):
    """統一パレットのため常に unified（dark反転は場面限定で別判定）。"""
    return "unified"


def _thumb_gradient(top, bottom):
    from PIL import Image
    img = Image.new("RGB", (THUMB_W, THUMB_H))
    px = img.load()
    for y in range(THUMB_H):
        t = y / (THUMB_H - 1)
        col = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        for x in range(THUMB_W):
            px[x, y] = col
    return img


def _thumb_fit(draw, text, max_w, max_h, start_size, min_size=56,
               weight="dela"):
    """枠（幅・高さ両方）に収まる最大フォントを実測で選ぶ。"""
    size = start_size
    while size > min_size:
        font = get_font(size, weight)
        bbox = draw.textbbox((0, 0), text, font=font,
                             stroke_width=max(3, int(size * 0.11)))
        if bbox[2] - bbox[0] <= max_w and bbox[3] - bbox[1] <= max_h:
            return font, size
        size -= 4
    return get_font(min_size, weight), min_size


def _thumb_text_box(draw, box, text, fill, stroke_fill=(0, 0, 0),
                    max_size=150, align="center", shadow=True):
    """box 内に実測センタリング（または左寄せ）で極太文字を描く。

    文字位置のズレを防ぐため textbbox の実インク範囲で配置する。
    """
    text = str(text or "").strip()
    if not text:
        return 0
    x0, y0, x1, y1 = box
    # 下限（56px）でも収まらない長文は縮めず短縮する。
    # max_size が56未満の小ラベルは従来どおり収まるサイズまで縮める。
    eff_min = min(56, max_size)
    if re.fullmatch(r"[0-9A-Za-z.%!?]+", text):
        weight = "anton"
    elif any(w in text for w in _THUMB_CRISIS_WORDS):
        weight = "serifblack"
    else:
        weight = "dela"
    while len(text) > 4 and max_size >= 56:
        font, size = _thumb_fit(draw, text, x1 - x0, y1 - y0, max_size,
                                min_size=eff_min, weight=weight)
        bbox = draw.textbbox((0, 0), text, font=font,
                             stroke_width=max(3, int(size * 0.11)))
        if bbox[2] - bbox[0] <= x1 - x0 and bbox[3] - bbox[1] <= y1 - y0:
            break
        text = text[:-2].rstrip() + "…"
    font, size = _thumb_fit(draw, text, x1 - x0, y1 - y0, max_size,
                            min_size=eff_min, weight=weight)
    stroke = max(3, int(size * 0.11))
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    if align == "left":
        x = x0 - bbox[0]
    elif align == "right":
        x = x1 - tw - bbox[0]
    else:
        x = x0 + (x1 - x0 - tw) / 2 - bbox[0]
    y = y0 + (y1 - y0 - th) / 2 - bbox[1]
    if shadow:
        draw.text((x + 6, y + 7), text, font=font, fill=(0, 0, 0),
                  stroke_width=stroke, stroke_fill=(0, 0, 0))
    draw.text((x, y), text, font=font, fill=fill,
              stroke_width=stroke, stroke_fill=stroke_fill)
    THUMB_TEXT_BOXES.append((x + bbox[0], y + bbox[1],
                             x + bbox[2], y + bbox[3]))
    return size


def _thumb_text(draw, cx, y, text, max_w, max_size, suffix_yellow=0):
    """旧API互換: 中心cx・上端yに1行文字（実測センタリング）。"""
    return _thumb_text_box(draw, (cx - max_w / 2, y, cx + max_w / 2,
                                  y + max_size * 1.35), text,
                           (255, 255, 255), max_size=max_size)


def _thumb_burst(draw, cx, cy, col, n=36, r_in=120, r_out=980):
    for k in range(n):
        ang = 2 * math.pi * k / n
        draw.line([cx + r_in * math.cos(ang), cy + r_in * math.sin(ang),
                   cx + r_out * math.cos(ang), cy + r_out * math.sin(ang)],
                  fill=col, width=7)


def _thumb_stripes(draw, y0, y1, col_a=(17, 24, 39), col_b=(250, 204, 21)):
    draw.rectangle([0, y0, THUMB_W, y1], fill=col_b)
    step = 64
    for x in range(-int(y1 - y0), THUMB_W, step * 2):
        draw.polygon([(x, y1), (x + step, y1), (x + step + (y1 - y0), y0),
                      (x + (y1 - y0), y0)], fill=col_a)


# ---- データ・ストーリーサムネ (2026-12-12 全面刷新／高級感再設計) ----
# 「文字＋横に棒立ちキャラ」を全廃し、画面の65%以上を使って
# 実験・統計・物理メタファーそのものを描く5パターン。
#   story_cliff_chart    精密データ急落・落下グラフ型
#   story_scale_tower    圧倒的縮尺差・高さ比較グラフ型
#   story_weight_crush   物理メタファー・重圧比較型
#   story_crowd_pyramid  100人分布・生存者可視化型
#   story_energy_drain   脳内メカニズム・システム図解型
#
# 高級感ルール (2026-12-12):
# - 棒人間に顔パーツ（目玉・--・××）を描かない。目も口もない
#   単色シルエット＋関節ポーズだけで感情を表現する（サムネのみ。
#   本編のキャラ描画には波及させない）。
# - ぼかしドロップシャドウと大角丸を廃止し、シャープなエッジ
#   （角丸2〜4px）＋繊細な1pxボーダー＋フラットな面で組む。
# - 脳は落書き丸ではなく、脳溝をベジェ曲線で描いたシルエット。
# - 見出しは極太ゴシック＋数字Anton。英字マイクロラベルは出さない。
# - 線はスマホ視認性のため2倍の太さ。答え・オチは見せず「？」を残す。
# - パレット: ライト #F4F3EF＋#0F172A＋深紅#DC2626/ロイヤル
#   ブルー#1D4ED8、ダーク #070B12＋クリムゾン#F43F5E。
#
# 描画方式: 本番はGitHub Actionsで動くが、ワークフローファイルは
# コネクタ経由でpushできない(403)。Playwright/cairosvgは依存を
# ワークフロー変更なしでは確実に用意できないため、既存依存
# (Pillow)のみで3倍スーパーサンプリング描画→LANCZOS縮小する。
# 依存追加ゼロでローカルとActionsの出力が完全一致する。
STORY_PATTERNS = ["story_cliff_chart", "story_scale_tower",
                  "story_weight_crush", "story_crowd_pyramid",
                  "story_energy_drain"]
_STORY_SS = 3  # スーパーサンプリング倍率

# 高級パレット
_ST_PAPER = (244, 243, 239)        # #F4F3EF 上質な紙のオフホワイト
_ST_PAPER_D = (233, 231, 224)      # 紙の陰影側
_ST_INK = (15, 23, 42)             # #0F172A
_ST_CRIMSON = (220, 38, 38)        # #DC2626 深紅
_ST_ROYAL = (29, 78, 216)          # #1D4ED8 ロイヤルブルー
_ST_DARK = (7, 11, 18)             # #070B12 深い漆黒スレート
_ST_DARK_RED = (244, 63, 94)       # #F43F5E クリムゾン
_ST_GOLD = (245, 158, 11)          # #F59E0B アンバーゴールド
_ST_GRAY = (100, 116, 139)
_ST_FAINT = (203, 213, 225)


class _SC:
    """1280x720座標で描き、内部では3倍解像度でラスタライズする画布。"""

    def __init__(self, dark=False):
        from PIL import Image, ImageDraw, ImageFilter
        self._Image, self._ImageDraw = Image, ImageDraw
        self._filter = ImageFilter
        self.s = _STORY_SS
        self.dark = dark
        self.img = self._bg(dark)
        self.draw = ImageDraw.Draw(self.img, "RGBA")

    def _bg(self, dark):
        # 紙質感の微細なラジアル＋精密方眼。ダークは中心に光源。
        Image = self._Image
        small_w, small_h = 160, 90
        cx, cy = (0.40, 0.36) if not dark else (0.50, 0.44)
        if dark:
            inner, outer = (17, 26, 43), _ST_DARK
        else:
            inner, outer = (250, 249, 246), _ST_PAPER_D
        px = []
        for yy in range(small_h):
            for xx in range(small_w):
                d = ((xx / small_w - cx) ** 2
                     + (yy / small_h - cy) ** 2) ** 0.5
                t = min(1.0, d / 0.85)
                px.append(tuple(int(inner[i] + (outer[i] - inner[i]) * t)
                                for i in range(3)))
        img = Image.new("RGB", (small_w, small_h))
        img.putdata(px)
        img = img.resize((THUMB_W * self.s, THUMB_H * self.s),
                         Image.Resampling.BICUBIC)
        draw = self._ImageDraw.Draw(img, "RGBA")
        grid = (148, 163, 184, 20) if dark else (148, 163, 184, 34)
        step = 64 * self.s
        for gx in range(0, THUMB_W * self.s + 1, step):
            draw.line([gx, 0, gx, THUMB_H * self.s], fill=grid,
                      width=self.s)
        for gy in range(0, THUMB_H * self.s + 1, step):
            draw.line([0, gy, THUMB_W * self.s, gy], fill=grid,
                      width=self.s)
        return img

    def p(self, x, y):
        return (x * self.s, y * self.s)

    def line(self, pts, fill, width=4, joint="curve"):
        # スマホ視認性最優先: 図解・棒人間の線はすべて2倍の太さ
        width = width * 2
        self.draw.line([self.p(x, y) for x, y in pts], fill=fill,
                       width=max(1, int(width * self.s)), joint=joint)
        r = width * self.s / 2
        for x, y in (pts[0], pts[-1]):
            cx, cy = self.p(x, y)
            self.draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill)

    def curve(self, pts, fill, width=4):
        """Catmull-Romスプラインで滑らかな曲線を描く。"""
        if len(pts) < 3:
            self.line(pts, fill, width)
            return
        ext = [pts[0]] + list(pts) + [pts[-1]]
        sampled = []
        for i in range(len(ext) - 3):
            p0, p1, p2, p3 = ext[i:i + 4]
            for j in range(24):
                t = j / 24
                t2, t3 = t * t, t * t * t
                sampled.append(tuple(
                    0.5 * ((2 * p1[k]) + (-p0[k] + p2[k]) * t
                           + (2 * p0[k] - 5 * p1[k] + 4 * p2[k] - p3[k]) * t2
                           + (-p0[k] + 3 * p1[k] - 3 * p2[k] + p3[k]) * t3)
                    for k in (0, 1)))
        sampled.append(pts[-1])
        self.line(sampled, fill, width)

    def ellipse(self, box, fill=None, outline=None, width=3):
        self.draw.ellipse([box[0] * self.s, box[1] * self.s,
                           box[2] * self.s, box[3] * self.s],
                          fill=fill, outline=outline,
                          width=max(1, int(width * 2 * self.s)))

    def circle(self, cx, cy, r, fill=None, outline=None, width=3):
        self.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill,
                     outline=outline, width=width)

    def rect(self, box, fill=None, outline=None, width=3):
        self.draw.rectangle([box[0] * self.s, box[1] * self.s,
                             box[2] * self.s, box[3] * self.s],
                            fill=fill, outline=outline,
                            width=max(1, int(width * 2 * self.s)))

    def rrect(self, box, radius, fill=None, outline=None, width=3):
        self.draw.rounded_rectangle(
            [box[0] * self.s, box[1] * self.s,
             box[2] * self.s, box[3] * self.s],
            radius=radius * self.s, fill=fill, outline=outline,
            width=max(1, int(width * 2 * self.s)))

    def polygon(self, pts, fill=None, outline=None, width=3):
        self.draw.polygon([self.p(x, y) for x, y in pts], fill=fill,
                          outline=outline,
                          width=max(1, int(width * 2 * self.s)))

    def glow(self, cx, cy, r, color, alpha=60):
        """上品な発光グロー（ぼかし影ではなく光源として使う）。"""
        Image = self._Image
        pad = r
        size = int((r * 2 + pad * 2) * self.s)
        layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = self._ImageDraw.Draw(layer)
        d.ellipse([pad * self.s, pad * self.s,
                   (r * 2 + pad) * self.s, (r * 2 + pad) * self.s],
                  fill=color + (alpha,))
        layer = layer.filter(self._filter.GaussianBlur(r * self.s / 2))
        self.img.paste(layer, (int((cx - r - pad) * self.s),
                               int((cy - r - pad) * self.s)), layer)
        self.draw = self._ImageDraw.Draw(self.img, "RGBA")

    def arrow(self, x0, y0, x1, y1, fill, width=7, head=26):
        import math
        self.line([(x0, y0), (x1, y1)], fill, width)
        ang = math.atan2(y1 - y0, x1 - x0)
        for da in (2.65, -2.65):
            self.line([(x1, y1),
                       (x1 + head * math.cos(ang + da),
                        y1 + head * math.sin(ang + da))], fill, width)

    def text_w(self, text, size, weight="sansblack", tracking=0.0):
        font = get_font(int(size * self.s), weight)
        w = sum(self.draw.textlength(ch, font=font) for ch in text)
        return w / self.s + tracking * size * max(0, len(text) - 1)

    def text(self, x, y, text, size, fill, weight="sansblack",
             align="left", tracking=0.0):
        font = get_font(int(size * self.s), weight)
        total = self.text_w(text, size, weight, tracking)
        cx = x - total / 2 if align == "center" else \
            x - total if align == "right" else x
        for ch in text:
            self.draw.text(self.p(cx, y), ch, font=font, fill=fill)
            cx += self.draw.textlength(ch, font=font) / self.s \
                + tracking * size
        return total

    def finish(self):
        return self.img.resize((THUMB_W, THUMB_H),
                               self._Image.Resampling.LANCZOS)


def _story_wrap(sc, text, max_w, size, weight):
    """単語を割らずに最大2行へ折る。収まらなければ None。"""
    if sc.text_w(text, size, weight) <= max_w:
        return [text]
    best = None
    for i in range(2, len(text) - 1):
        if text[i - 1] in "、。？！…はがをにでとへも" or text[i] in "？！…":
            a, b = text[:i], text[i:]
            wa, wb = sc.text_w(a, size, weight), sc.text_w(b, size, weight)
            if wa <= max_w and wb <= max_w:
                score = abs(wa - wb)
                if best is None or score < best[0]:
                    best = (score, [a, b])
    return best[1] if best else None


_ST_PARTICLES = "はがをにでとへもの"


def _story_tokens(text):
    """見出しを (文字列, 種別) に分ける。種別: num / part / word。

    数字＋単位は一体、助詞は単独、残りは単語としてまとめる。
    単語の途中で色・サイズを変えないための最小単位。
    """
    tokens = []
    i = 0
    while i < len(text):
        m = _THUMB_NUMBER_RE.match(text, i)
        if m:
            end = m.end()
            if text[end:end + 1] == "目":
                end += 1
            tokens.append((text[i:end], "num"))
            i = end
            continue
        ch = text[i]
        if ch in _ST_PARTICLES:
            tokens.append((ch, "part"))
            i += 1
            continue
        j = i
        while j < len(text) and text[j] not in _ST_PARTICLES \
                and not _THUMB_NUMBER_RE.match(text, j):
            j += 1
        tokens.append((text[i:j], "word"))
        i = j
    return tokens


def _story_token_style(kind, size):
    """トークン種別ごとの (フォントサイズ, ウェイト)。"""
    if kind == "num":
        return size * 1.22, "anton"
    if kind == "part":
        return size * 0.72, "sansblack"
    return size, "sansblack"


def _story_line_w(sc, tokens, size):
    total = 0.0
    for tok, kind in tokens:
        ts, weight = _story_token_style(kind, size)
        for ch in tok:
            cw, cs = weight, ts
            if weight == "anton" and not ch.isascii():
                cw, cs = "sansblack", size * 1.02
            total += sc.text_w(ch, cs, cw)
        total += size * 0.03
    return total - size * 0.03


def _story_headline(sc, box, label, text, color, accent, max_size=72,
                    align="left"):
    """見出し: 極太ゴシック＋数字(Anton)の劇的コントラスト。

    英字マイクロラベルは出さない。キーワード1語だけアクセント色。
    水平・フチなし。
    """
    raw = str(text or "").strip().replace("【", "").replace("】", "") \
        .replace("**", "")
    if not raw:
        return
    x0, y0, x1, y1 = box
    # 英字マイクロラベルは廃止（スマホ視認性優先）。label引数は互換用。
    head_y = y0
    span = _clean_accent_span(raw)
    tokens = _story_tokens(raw)
    # %・倍の数字があればそちらを核心キーワードとして優先する
    _pos = 0
    for _tok, _kind in tokens:
        if _kind == "num" and ("%" in _tok or "倍" in _tok):
            span = (_pos, _pos + len(_tok), _tok)
            break
        _pos += len(_tok)
    starts, pos = [], 0
    for tok, _kind in tokens:
        starts.append(pos)
        pos += len(tok)

    def token_accent(idx):
        if not span:
            return False
        s, e = starts[idx], starts[idx] + len(tokens[idx][0])
        return s >= span[0] and e <= span[1]

    size = float(max_size)
    lines = [tokens]
    while size > 34 and _story_line_w(sc, tokens, size) > x1 - x0:
        size -= 3
    # 1行に収めるため大きく縮む場合は、助詞の後で2行に組んで
    # 文字サイズを保つ（スマホ視認性優先、単語は割らない）
    if size < max_size * 0.78:
        best = None
        for i in range(1, len(tokens)):
            if tokens[i - 1][1] not in ("part", "num"):
                continue
            a, b = tokens[:i], tokens[i:]
            wa = _story_line_w(sc, a, max_size)
            wb = _story_line_w(sc, b, max_size)
            if wa <= x1 - x0 and wb <= x1 - x0:
                score = abs(wa - wb)
                if best is None or score < best[0]:
                    best = (score, i)
        if best:
            lines = [tokens[:best[1]], tokens[best[1]:]]
            size = float(max_size)
            while size > 34 and max(_story_line_w(sc, ln, size)
                                    for ln in lines) > x1 - x0:
                size -= 3
    baseline = head_y + size * 1.08
    tok_idx = 0
    for ln in lines:
        total = _story_line_w(sc, ln, size)
        cx = x0 + (x1 - x0 - total) / 2 if align == "center" else \
            x1 - total if align == "right" else x0
        for tok, kind in ln:
            ts, weight = _story_token_style(kind, size)
            col = accent if token_accent(tok_idx) else color
            tok_idx += 1
            # Antonは欧文専用: 数字・記号だけAnton、日本語単位は明朝
            for ch in tok:
                cw = weight
                cs = ts
                if weight == "anton" and not ch.isascii():
                    cw, cs = "sansblack", size * 1.02
                font = get_font(int(cs * sc.s), cw)
                sc.draw.text(sc.p(cx, baseline), ch, font=font,
                             fill=col, anchor="ls")
                cx += sc.text_w(ch, cs, cw)
            cx += size * 0.03
        baseline += size * 1.30
    THUMB_TEXT_BOXES.append((x0, y0, x1, y1))



# 芝居ポーズの関節定義（原点=足元中心、y下向き、高さ1.0）
_STORY_POSES = {
    "stand": {"head": (0, -0.88), "neck": (0, -0.72), "hip": (0, -0.42),
              "el": (-0.22, -0.62), "hl": (-0.30, -0.88),
              "er": (0.22, -0.62), "hr": (0.30, -0.88),
              "kl": (-0.11, -0.22), "fl": (-0.15, 0),
              "kr": (0.11, -0.22), "fr": (0.15, 0)},
    "point": {"head": (0, -0.88), "neck": (0, -0.72), "hip": (0, -0.42),
              "el": (-0.20, -0.58), "hl": (-0.16, -0.40),
              "er": (0.22, -0.68), "hr": (0.42, -0.74),
              "kl": (-0.11, -0.22), "fl": (-0.16, 0),
              "kr": (0.12, -0.22), "fr": (0.18, 0)},
    "tired": {"head": (0.07, -0.79), "neck": (0.02, -0.65),
              "hip": (0, -0.40),
              "el": (-0.20, -0.52), "hl": (-0.24, -0.34),
              "er": (0.24, -0.52), "hr": (0.28, -0.36),
              "kl": (-0.13, -0.20), "fl": (-0.19, 0),
              "kr": (0.13, -0.20), "fr": (0.19, 0)},
    "slide": {"head": (-0.30, -0.76), "neck": (-0.18, -0.60),
              "hip": (0, -0.34),
              "el": (-0.42, -0.78), "hl": (-0.52, -0.98),
              "er": (-0.02, -0.80), "hr": (0.10, -1.0),
              "kl": (0.24, -0.26), "fl": (0.46, -0.34),
              "kr": (0.30, -0.14), "fr": (0.52, -0.10)},
    "slump": {"head": (0.16, -0.58), "neck": (0.06, -0.46),
              "hip": (0, -0.18),
              "el": (-0.18, -0.34), "hl": (-0.26, -0.06),
              "er": (0.26, -0.32), "hr": (0.34, -0.08),
              "kl": (0.30, -0.14), "fl": (0.50, -0.02),
              "kr": (0.22, -0.04), "fr": (0.42, 0.02)},
    "sit": {"head": (0.10, -0.62), "neck": (0.04, -0.48),
            "hip": (0, -0.16),
            "el": (-0.26, -0.38), "hl": (-0.38, -0.20),
            "er": (0.28, -0.38), "hr": (0.40, -0.22),
            "kl": (0.32, -0.17), "fl": (0.38, 0.0),
            "kr": (-0.26, -0.07), "fr": (-0.42, 0.0)},
    "kneel": {"head": (0.16, -0.56), "neck": (0.07, -0.42),
              "hip": (0, -0.20),
              "el": (-0.32, -0.36), "hl": (-0.02, -0.62),
              "er": (0.40, -0.36), "hr": (0.32, -0.62),
              "kl": (-0.09, -0.02), "fl": (-0.36, 0),
              "kr": (0.11, -0.02), "fr": (-0.14, 0)},
    "crouch": {"head": (0.05, -0.52), "neck": (0.02, -0.40),
               "hip": (0, -0.20),
               "el": (-0.30, -0.42), "hl": (-0.10, -0.60),
               "er": (0.32, -0.42), "hr": (0.18, -0.60),
               "kl": (-0.24, -0.12), "fl": (-0.30, 0),
               "kr": (0.24, -0.12), "fr": (0.30, 0)},
    "surprise": {"head": (0, -0.88), "neck": (0, -0.72), "hip": (0, -0.42),
                 "el": (-0.26, -0.66), "hl": (-0.20, -0.92),
                 "er": (0.26, -0.66), "hr": (0.20, -0.92),
                 "kl": (-0.12, -0.22), "fl": (-0.18, 0),
                 "kr": (0.12, -0.22), "fr": (0.18, 0)},
}


def _story_stick(sc, cx, ground, h, pose="stand", color=(30, 41, 59),
                 flip=1, width_ratio=0.046, outline=None):
    """目も口もない単色シルエット。関節ポーズだけで感情を表現する。

    outline を渡すと先に太いアウトライン色で描き、背景の線から
    浮き立たせる（急落グラフの滑落キャラ用、白フチ）。
    """
    P = _STORY_POSES.get(pose, _STORY_POSES["stand"])

    def pt(name):
        x, y = P[name]
        return (cx + x * h * flip, ground + y * h)

    def draw_body(col, lw, head_extra=0.0):
        for hip_k, knee_k, foot_k in (("hip", "kl", "fl"),
                                      ("hip", "kr", "fr")):
            sc.curve([pt(hip_k), pt(knee_k), pt(foot_k)], col, lw)
        sc.curve([pt("neck"),
                  ((pt("neck")[0] + pt("hip")[0]) / 2
                   + (pt("head")[0] - pt("neck")[0]) * 0.4,
                   (pt("neck")[1] + pt("hip")[1]) / 2),
                  pt("hip")], col, lw * 1.08)
        for elbow_k, hand_k in (("el", "hl"), ("er", "hr")):
            shoulder = (pt("neck")[0], pt("neck")[1] + h * 0.03)
            sc.curve([shoulder, pt(elbow_k), pt(hand_k)], col, lw)
        hx, hy = pt("head")
        sc.circle(hx, hy, h * 0.105 + head_extra, fill=col)

    lw = max(3.5, h * width_ratio)
    if outline is not None:
        draw_body(outline, lw + 7, head_extra=8)
    draw_body(color, lw)
    hx, hy = pt("head")
    return (hx, hy, h * 0.105)


def _story_sunken(sc, cx, ground, h, color=(148, 163, 184), flip=1):
    """谷底に静かに沈むシルエット（横たわり、顔パーツなし）。"""
    lw = max(3.0, h * 0.045)
    hip = (cx, ground - h * 0.08)
    neck = (cx - h * 0.32 * flip, ground - h * 0.13)
    head = (cx - h * 0.50 * flip, ground - h * 0.16)
    sc.curve([neck, ((neck[0] + hip[0]) / 2, ground - h * 0.16), hip],
             color, lw)
    sc.curve([hip, (cx + h * 0.28 * flip, ground - h * 0.18),
              (cx + h * 0.50 * flip, ground - h * 0.04)], color, lw)
    sc.curve([hip, (cx + h * 0.24 * flip, ground - h * 0.01),
              (cx + h * 0.44 * flip, ground + h * 0.01)], color, lw)
    sc.curve([neck, (cx - h * 0.28 * flip, ground - h * 0.34),
              (cx - h * 0.08 * flip, ground - h * 0.38)], color, lw)
    sc.circle(head[0], head[1], h * 0.12, fill=color)


def _story_brain(sc, cx, cy, w, h, stroke, fill=None, gyri=None):
    """脳溝をベジェ曲線で描いた脳シルエット（落書き丸の禁止）。"""
    import math
    pts = []
    for i in range(72):
        a = i / 72 * 2 * math.pi
        bump = 1 + 0.055 * math.sin(a * 5 + 0.8) \
            + 0.035 * math.sin(a * 9 + 2.0)
        x = cx + math.cos(a) * w / 2 * bump
        y = cy + math.sin(a) * h / 2 * bump
        if math.sin(a) > 0:
            y = cy + (y - cy) * 0.82
        pts.append((x, y))
    if fill:
        sc.polygon(pts, fill=fill)
    sc.line(pts + [pts[0]], stroke, 4)
    # 大脳縦裂（中央の溝）
    sc.curve([(cx, cy - h * 0.46), (cx - w * 0.02, cy - h * 0.16),
              (cx + w * 0.02, cy + h * 0.14), (cx, cy + h * 0.40)],
             stroke, 3.5)
    # 脳溝（左右半球のうねり）
    gyri = gyri or stroke
    for side in (-1, 1):
        for fy, fw in ((-0.30, 0.30), (-0.06, 0.38), (0.18, 0.30)):
            gx = cx + side * w * 0.24
            gy = cy + h * fy
            sc.curve([(gx - side * w * fw / 2, gy + h * 0.05),
                      (gx - side * w * fw / 6, gy - h * 0.09),
                      (gx + side * w * fw / 6, gy + h * 0.07),
                      (gx + side * w * fw / 2, gy - h * 0.04)],
                     gyri, 3)
        sc.curve([(cx + side * w * 0.10, cy + h * 0.34),
                  (cx + side * w * 0.26, cy + h * 0.28),
                  (cx + side * w * 0.38, cy + h * 0.34)], gyri, 2.5)


def _story_plate(sc, box, fill, edge, label=None, label_col=None,
                 angle=0.0):
    """シャープなタスクプレート（角丸3px＋1pxボーダー、ぼかし影なし）。"""
    import math
    x0, y0, x1, y1 = box
    if angle:
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        ca, sa = math.cos(angle), math.sin(angle)
        pts = []
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            dx, dy = x - cx, y - cy
            pts.append((cx + dx * ca - dy * sa, cy + dx * sa + dy * ca))
        sc.polygon(pts, fill=fill, outline=edge, width=1.6)
    else:
        sc.rrect(box, 3, fill=fill, outline=edge, width=1.6)
    if label:
        sc.text((x0 + x1) / 2, (y0 + y1) / 2 - 15, label, 30,
                label_col or _ST_GRAY, weight="anton", align="center",
                tracking=0.22)


def _story_headline_text(data, default):
    """知的好奇心ギャップ文（thumb_minimal優先、なければtop/bottom連結）。"""
    phrase = str(data.get("thumb_minimal") or "").strip()
    if phrase:
        return phrase
    top = str(data.get("thumb_top") or data.get("catch") or "").strip()
    bot = str(data.get("thumb_bottom") or "").strip()
    if top and bot:
        return top + bot
    return top or bot or default



def _render_story_thumbnail(data, pattern):
    """データ・ストーリー構図5パターンを描いて1280x720画像を返す。"""
    ink = _ST_INK
    red, blue = _ST_CRIMSON, _ST_ROYAL
    gray, faint = _ST_GRAY, _ST_FAINT
    token = _thumb_number_token(data)

    if pattern == "story_cliff_chart":
        # 1: 精密データ急落。軸・目盛り・補助線入りの統計チャート。
        sc = _SC(dark=False)
        headline = _story_headline_text(
            data, "なぜ4日目に88%が消えるのか？")
        _story_headline(sc, (72, 36, 1208, 210),
                        "EXPERIMENT 01 // HABIT DROPOFF",
                        headline, ink, red, max_size=85)
        x0, x1, y_top, y_base = 210, 900, 286, 592
        vals = [100, 85, 60, 12]  # 数値と正確に一致させる
        xs = [290 + i * 186 for i in range(4)]

        def vy(v):
            return y_base - (v / 100) * (y_base - y_top)

        for v in (100, 50, 0):
            yy = vy(v)
            xx = x0
            while xx < x1:
                sc.line([(xx, yy), (min(xx + 14, x1), yy)],
                        (210, 208, 200), 2)
                xx += 28
            sc.text(x0 - 24, yy - 20, f"{v}%", 36, gray,
                    weight="anton", align="right")
        sc.line([(x0, y_top - 18), (x0, y_base)], (160, 168, 182), 3)
        sc.line([(x0, y_base), (x1 + 16, y_base)], (160, 168, 182), 3)
        pts = [(xs[i], vy(vals[i])) for i in range(4)]
        area = []
        ext = [pts[0]] + pts + [pts[-1]]
        for i in range(len(ext) - 3):
            p0, p1, p2, p3 = ext[i:i + 4]
            for j in range(20):
                t = j / 20
                t2, t3 = t * t, t * t * t
                area.append(tuple(
                    0.5 * ((2 * p1[k]) + (-p0[k] + p2[k]) * t
                           + (2 * p0[k] - 5 * p1[k] + 4 * p2[k] - p3[k]) * t2
                           + (-p0[k] + 3 * p1[k] - 3 * p2[k] + p3[k]) * t3)
                    for k in (0, 1)))
        area.append(pts[-1])
        sc.polygon(area + [(pts[-1][0], y_base), (pts[0][0], y_base)],
                   fill=(220, 38, 38, 26))
        sc.curve(pts, red, 12)
        for px, py in pts:
            sc.circle(px, py, 12, fill=(255, 255, 255), outline=red,
                      width=6)
        for i, px in enumerate(xs):
            sc.text(px, y_base + 18, f"{i + 1}日目", 36, gray,
                    weight="sansblack", align="center")
        # 崖を滑り落ちるシルエット1体＋谷底に沈む静かなシルエット
        _story_stick(sc, 712, 500, 208, "slide", color=ink,
                     outline=(255, 255, 255))
        _story_sunken(sc, 850, 604, 116, color=(150, 160, 176))
        # -88% はタグではなく引き出し線＋ダイレクトな巨大数字
        pin = token if (token and "%" in token) else "-88%"
        if not pin.startswith("-"):
            pin = "-" + pin
        sc.line([(pts[-1][0] + 14, pts[-1][1] - 8), (946, 486)], red, 3)
        sc.circle(pts[-1][0], pts[-1][1], 7, fill=red)
        sc.text(952, 420, pin, 104, red, weight="anton", align="left")
        return sc.finish()

    if pattern == "story_scale_tower":
        # 2: 圧倒的縮尺差。3日 vs 300日を実際の高さで見せる。
        sc = _SC(dark=False)
        headline = _story_headline_text(data, "3日坊主を100回やった結果…")
        _story_headline(sc, (72, 36, 800, 210),
                        "LONG-TERM DATA // SCALE", headline, ink, blue,
                        max_size=85)
        ground = 652
        sc.line([(90, ground), (1036, ground)], (160, 168, 182), 3)
        # 左: 極小の3日バー＋座り込むシルエット
        sc.rrect([206, ground - 18, 326, ground], 3, fill=faint,
                 outline=(160, 168, 182), width=1.6)
        sc.text(266, ground - 86, "3日", 52, gray, weight="sansblack",
                align="center")
        _story_stick(sc, 440, ground, 190, "kneel", color=(100, 116, 139))
        # 右: シャープな建築的グラフ柱（濃いロイヤルブルーのグラデーション
        # ＋上端のみ明るく＋内部の水平目盛り）
        tx0, tx1, ty = 808, 1040, 262
        from PIL import Image as _Img, ImageDraw as _ID
        grad = _Img.new("RGB", (1, 256))
        for i in range(256):
            t = i / 255
            top_c, bot_c = (59, 110, 246), (23, 55, 165)
            grad.putpixel((0, i), tuple(
                int(top_c[k] + (bot_c[k] - top_c[k]) * t)
                for k in range(3)))
        grad = grad.resize((int((tx1 - tx0) * sc.s),
                            int((ground - ty) * sc.s)))
        mask = _Img.new("L", grad.size, 0)
        _ID.Draw(mask).rounded_rectangle(
            [0, 0, grad.size[0], grad.size[1]], radius=3 * sc.s, fill=255)
        sc.img.paste(grad, (int(tx0 * sc.s), int(ty * sc.s)), mask)
        sc.draw = sc._ImageDraw.Draw(sc.img, "RGBA")
        sc.rrect([tx0, ty, tx1, ground], 3, outline=(23, 55, 165),
                 width=1.6)
        sc.line([(tx0, ty + 4), (tx1, ty + 4)], (147, 184, 255), 5)
        yy = ty + 64
        while yy < ground - 24:
            sc.line([(tx0 + 16, yy), (tx1 - 16, yy)],
                    (255, 255, 255, 64), 2.5)
            yy += 58
        # 答えの数字は見せず「？？？」で余白を残す（ネタバレ防止）
        sc.text((tx0 + tx1) / 2, ty + 92, "？？？", 84,
                (255, 255, 255), weight="sansblack", align="center")
        _story_stick(sc, (tx0 + tx1) / 2, ty, 112, "stand", color=ink)
        # 対比矢印は文字を貫通しない放物線（文字の下を通す）
        arc = [(524, ground - 92), (640, 452), (736, 382), (800, 330)]
        sc.curve(arc, blue, 7)
        sc.arrow(756, 356, 804, 326, blue, width=7, head=30)
        # 倍率（答え）も表示しない。矢印と縮尺差だけで引く。
        return sc.finish()

    if pattern == "story_weight_crush":
        # 3: 物理メタファー・重圧比較。TODOプレート10枚 vs 3枚。
        sc = _SC(dark=False)
        sc.rect([0, 0, 640, 720], fill=(236, 234, 228, 255))
        sc.line([(640, 0), (640, 720)], (210, 208, 200), 2)
        left_word = str(data.get("thumb_a") or "10個抱える人")
        right_word = str(data.get("thumb_b") or "3つに絞る人")
        left_word = re.sub(r"^[ABＡＢ][：:]\s*", "", left_word)
        right_word = re.sub(r"^[ABＡＢ][：:]\s*", "", right_word)
        _story_headline(sc, (64, 36, 600, 180),
                        "OVERLOAD // 10 TASKS", left_word, ink, red,
                        max_size=69)
        _story_headline(sc, (704, 36, 1240, 180),
                        "FOCUS // 3 TASKS", right_word, ink, blue,
                        max_size=69)
        ground = 660
        # 左: 頭を抱えてうずくまるシルエットの上に、傾いたプレートの山
        _story_stick(sc, 322, ground + 8, 212, "crouch", color=ink)
        bw, bh = 308, 30
        stack_base = 556
        for i in range(10):  # TODOブロックは正確に10個
            top = stack_base - (i + 1) * (bh + 4)
            off = (-16, 12, -8, 18, -20, 8, -12, 16, -6, 10)[i]
            ang = (-0.012, 0.010, -0.008, 0.014, -0.016,
                   0.008, -0.010, 0.012, -0.006, 0.020)[i]
            face = (250, 244, 244) if i % 3 == 0 else (252, 252, 250)
            edge = (216, 180, 180) if i % 3 == 0 else (198, 202, 210)
            _story_plate(sc, [322 + off - bw / 2, top,
                              322 + off + bw / 2, top + bh],
                         face, edge,
                         label="TODO",
                         label_col=(165, 130, 130), angle=ang)
        # 右: 整然とした白プレート3枚（全てに番号ライン）の上に立つ
        for i in range(3):
            top = ground - (i + 1) * 72
            _story_plate(sc, [726, top, 1030, top + 62],
                         (255, 255, 255), (198, 202, 210))
            sc.text(752, top + 14, f"0{3 - i}", 34, blue,
                    weight="anton")
            sc.line([(812, top + 24), (992, top + 24)],
                    (210, 214, 222), 4)
            sc.line([(812, top + 42), (930, top + 42)],
                    (226, 230, 236), 4)
        _story_stick(sc, 878, ground - 3 * 72, 226, "point", color=ink)
        # 好奇心フック（答えは見せない）
        sc.text(1112, 206, "なぜ人生が", 40, blue,
                weight="sansblack", align="center")
        sc.text(1112, 256, "変わるのか？", 40, blue,
                weight="sansblack", align="center")
        return sc.finish()

    if pattern == "story_crowd_pyramid":
        # 4: 100人分布。左上から連続した上位だけが浮かび上がる統計アート。
        sc = _SC(dark=False)
        headline = _story_headline_text(data, "100人中、続くのは何人？")
        _story_headline(sc, (72, 36, 1208, 190),
                        "DISTRIBUTION // 100 PEOPLE", headline, ink, blue,
                        max_size=85)
        top_n = 9
        if token and "%" in token:
            m = _THUMB_NUMBER_RE.search(token)
            if m:
                top_n = max(1, min(50, round(float(m.group(1)))))
        cols, rows = 10, 10
        gx0, gy0, dx, dy = 148, 248, 78, 42
        # 上位の背後に上品な青い発光グロー（囲み枠は使わない）
        sc.glow(gx0 + dx * (min(top_n, cols) - 1) / 2, gy0 + 8,
                200, blue, alpha=58)
        for r in range(rows):
            for c in range(cols):
                idx = r * cols + c
                cx = gx0 + c * dx
                ground = gy0 + r * dy + 32
                if idx < top_n:
                    _story_stick(sc, cx, ground, 60, "stand", color=blue,
                                 width_ratio=0.085)
                else:
                    _story_stick(sc, cx, ground, 52, "tired",
                                 color=(168, 178, 194), width_ratio=0.10)
        # 答え（上位%・人数）は見せず、小さな「？」だけ添える
        last_top_x = gx0 + (min(top_n, cols) - 1) * dx
        sc.text(last_top_x + 62, gy0 - 34, "？", 72, blue,
                weight="sansblack", align="center")
        return sc.finish()

    # 5: story_energy_drain（脳内メカニズム・システム図解）
    sc = _SC(dark=True)
    headline = _story_headline_text(data, "スマホが脳を吸い取る仕組み")
    _story_headline(sc, (72, 36, 1208, 190),
                    "COGNITIVE LOAD // SYSTEM", headline,
                    (248, 250, 252), _ST_DARK_RED, max_size=85)
    hx, hy, hr = 306, 442, 172
    sc.glow(hx, hy - 30, 200, _ST_DARK_RED, alpha=40)
    # 頭部シルエット（顔パーツなし）＋精巧な脳シルエット
    sc.circle(hx, hy, hr, fill=(10, 16, 28), outline=(148, 163, 184),
              width=4)
    _story_brain(sc, hx, hy - 62, 216, 150,
                 stroke=(190, 200, 216), fill=(16, 26, 44),
                 gyri=(110, 126, 150))
    # 脳バッテリー残量3%（計測UIとして下部にクリーン配置）
    bx0, by0, bx1, by1 = hx - 92, hy + 66, hx + 48, hy + 104
    sc.rrect([bx0, by0, bx1, by1], 4, outline=(190, 200, 216), width=3)
    sc.rrect([bx1 + 5, by0 + 9, bx1 + 19, by1 - 9], 3,
             fill=(190, 200, 216))
    sc.rect([bx0 + 5, by0 + 5, bx0 + 5 + (bx1 - bx0 - 10) * 0.05,
             by1 - 5], fill=_ST_DARK_RED)
    # 「3%」は枠の真下中央に置き、輪郭線と重ねない
    sc.text(hx - 22, by1 + 10, "3%", 50, _ST_DARK_RED, weight="anton",
            align="center")
    # スマホ: 光沢枠＋通知カード＋通知グラフ
    px0, py0, px1, py1 = 892, 208, 1072, 604
    sc.glow((px0 + px1) / 2, (py0 + py1) / 2, 230, (59, 110, 246),
            alpha=44)
    sc.rrect([px0, py0, px1, py1], 16, fill=(13, 20, 36),
             outline=(190, 200, 216), width=4)
    sc.line([(px0 + 14, py0 + 10), (px0 + 14, py1 - 10)],
            (255, 255, 255, 90), 3)
    for i in range(3):
        cy0 = py0 + 36 + i * 78
        sc.rrect([px0 + 20, cy0, px1 - 20, cy0 + 58], 4,
                 fill=(22, 32, 52), outline=(71, 85, 105), width=1.6)
        sc.circle(px0 + 48, cy0 + 29, 13,
                  fill=_ST_DARK_RED if i == 0 else (100, 116, 139))
        sc.line([(px0 + 74, cy0 + 22), (px1 - 40, cy0 + 22)],
                (170, 182, 200), 6)
        sc.line([(px0 + 74, cy0 + 40), (px1 - 70, cy0 + 40)],
                (90, 104, 126), 6)
    # 通知グラフ（小さな折れ線）
    gpts = [(px0 + 28 + i * 30, py1 - 96 - v)
            for i, v in enumerate((6, 22, 14, 38, 30))]
    sc.curve(gpts, _ST_GOLD, 4)
    sc.line([(px0 + 24, py1 - 84), (px1 - 24, py1 - 84)],
            (71, 85, 105), 2.5)
    sc.line([(px0 + 62, py1 - 32), (px1 - 62, py1 - 32)],
            (148, 163, 184), 6)
    # 脳からスマホへ真っ直ぐ均等に流れる3本の光粒子ライン
    # （脳のエネルギーがスマホに吸い取られる向き）
    for sy, ey in ((368, 318), (442, 406), (512, 494)):
        x_start, x_end = hx + hr + 30, px0 - 18
        sc.line([(x_start, sy), (x_end, ey)],
                (244, 63, 94, 190), 4)
        sc.arrow(x_end - 44, ey - (ey - sy) * 0.06, x_end, ey,
                 _ST_DARK_RED, width=5, head=24)
        for t in (0.22, 0.46, 0.70):
            qx = x_start + (x_end - x_start) * t
            qy = sy + (ey - sy) * t
            sc.circle(qx, qy, 7, fill=(251, 113, 133))
    drain = token if (token and "%" in token) else "-75%"
    if not drain.startswith("-"):
        drain = "-" + drain
    # 計測値は矢印と重ならない脳の真上に配置
    sc.text(hx - 34, 150, drain, 84, _ST_DARK_RED, weight="anton",
            align="center")
    sc.text(hx + 104, 196, "消耗", 42, (226, 232, 240),
            weight="sansblack", align="center")
    return sc.finish()

def render_thumbnail(data, out_path, workdir, pattern=None, history=None):
    """サムネイル (1280x720) をデータ・ストーリー構図5パターンで描く。

    画面の65%以上で実験・統計・物理メタファーそのものを精密に描き、
    絵だけで異常事態や比較が伝わる構成。旧clean5・A〜K・旧10
    パターンは明示指定時のみ描画し、自動選択では使わない。
    """
    from PIL import Image, ImageDraw
    if pattern not in (THUMB_PATTERNS + THUMB_OLD_PATTERNS
                       + THUMB_LEGACY_PATTERNS):
        pattern = choose_thumb_pattern(history, data)
    global _UNIFIED_VIDEO
    _prev_unified = _UNIFIED_VIDEO
    _UNIFIED_VIDEO = False  # サムネ配色は動画パレットと分けて管理
    try:
        return _render_thumbnail_inner(data, out_path, workdir, pattern,
                                       history)
    finally:
        _UNIFIED_VIDEO = _prev_unified


def _render_thumbnail_inner(data, out_path, workdir, pattern, history):
    from PIL import Image, ImageDraw
    top_text = str(data.get("thumb_top") or data.get("catch") or "")
    bot_text = str(data.get("thumb_bottom") or "")
    W, H = THUMB_W, THUMB_H
    NAVY, RED_C, YEL = (13, 27, 62), (220, 38, 38), (250, 204, 21)
    WHITE_C, BLACK_C = (255, 255, 255), (10, 10, 12)
    THUMB_TEXT_BOXES.clear()

    if pattern in STORY_PATTERNS:
        img = _render_story_thumbnail(data, pattern)
        img.save(out_path)
        return pattern

    if pattern == "clean_statement":
        # 1: 余白×巨大1フレーズ＋キャラ1人（I進化版）。
        dark = str(data.get("thumb_minimal_bg") or "") == "dark"
        img = _clean_bg(dark=dark)
        draw = ImageDraw.Draw(img, "RGBA")
        phrase = str(data.get("thumb_minimal") or top_text
                     or "努力はムダ。")
        # 机ラインは腰を横切る謎の水平線に見えるため描かない。
        # Zzz上端・足元下端・右下セーフゾーンを避けて内側に収める。
        _thumb_stick(draw, 940, 696, 452, "tired", 0.8, "dara",
                     dark_bg=dark, clean=True)
        if "\n" not in phrase and len(phrase) >= 5:
            # 助詞の後で2行に組み、文字を巨大化する（単語は割らない）
            for part in ("は", "が", "を", "に"):
                i = phrase.find(part)
                if 1 <= i <= 3:
                    phrase = phrase[:i + 1] + "\n" + phrase[i + 1:]
                    break
        _clean_text(draw, (84, 64, 880, 500), phrase,
                    color=(248, 250, 252) if dark else CLEAN_INK,
                    accent=CLEAN_RED, max_size=230, align="left")

    elif pattern == "clean_chart":
        # 2: シンプル図解1つ×結論ワード（J進化版）。
        img = _clean_bg()
        draw = ImageDraw.Draw(img, "RGBA")
        phrase = str(data.get("thumb_minimal") or top_text
                     or "4日目で終了")
        joined = phrase + top_text + bot_text + str(data.get("title") or "")
        bar_mode = (str(data.get("thumb_chart") or "") == "bar"
                    or (any(w in joined for w in ("完了率", "成功率"))
                        and not any(w in joined for w in
                                    ("急落", "脱落", "日目で終了"))))
        _clean_text(draw, (84, 36, 1196, 240), phrase,
                    color=CLEAN_INK, accent=CLEAN_RED,
                    max_size=177, align="left")
        axis = (203, 213, 225)
        if bar_mode:
            # 棒2本のみ: 従来（淡グレー）vs 改善（アクセント青）
            base_y = 596
            draw.line([180, base_y, 1020, base_y], fill=axis, width=4)
            draw.rectangle([330, 454, 560, base_y], fill=(203, 213, 225))
            draw.rectangle([760, 252, 990, base_y], fill=CLEAN_BLUE)
            f_lab = get_font(40, "sansblack")
            for cx, label in ((445, "従来"), (875, "改善後")):
                lw = draw.textlength(label, font=f_lab)
                draw.text((cx - lw / 2, base_y + 18), label,
                          font=f_lab, fill=CLEAN_GRAY)
            # 差の場所にシンプルな矢印1本だけ
            draw.line([575, 436, 745, 276], fill=CLEAN_BLUE, width=14)
            draw.polygon([(745, 276), (700, 284), (728, 324)],
                         fill=CLEAN_BLUE)
        else:
            # 強調丸が横軸に接触しないよう全体を上・左へ寄せ、
            # 右下セーフゾーン（x>1050, y>612）にも入れない
            draw.line([170, 252, 170, 584], fill=axis, width=4)
            draw.line([170, 584, 1010, 584], fill=axis, width=4)
            pts = [(230, 336), (460, 358), (690, 380), (930, 528)]
            draw.line(pts, fill=CLEAN_RED, width=28, joint="curve")
            for px, py in pts:
                draw.ellipse([px - 20, py - 20, px + 20, py + 20],
                             fill=CLEAN_RED,
                             outline=CLEAN_BG, width=6)
            # 急落点を赤い強調丸1つで示す
            px, py = pts[-1]
            draw.ellipse([px - 46, py - 46, px + 46, py + 46],
                         outline=CLEAN_RED, width=8)
            f_axis = get_font(38, "sansblack")
            for i, (px, _py) in enumerate(pts):
                label = f"{i + 1}日目"
                lw = draw.textlength(label, font=f_axis)
                draw.text((px - lw / 2, 600), label, font=f_axis,
                          fill=CLEAN_GRAY)

    elif pattern == "clean_silhouette":
        # 3: ダーク1枚絵×鋭い一言（K進化版）。文字は上段に堂々と。
        img = _clean_bg(dark=True, grid=False)
        draw = ImageDraw.Draw(img, "RGBA")
        phrase = str(data.get("thumb_minimal") or top_text
                     or "脳が溶ける。")
        _clean_text(draw, (84, 52, 1196, 280), phrase,
                    color=(248, 250, 252), accent=CLEAN_RED,
                    max_size=180, align="left")
        # スマホ画面の淡い光（アクセントは赤のみに絞る）
        for gr, alpha in ((330, 10), (240, 16), (160, 24)):
            draw.ellipse([760 - gr, 560 - gr, 760 + gr, 560 + gr],
                         fill=(203, 213, 225, alpha))
        _thumb_bust(draw, 766, "tired", 0.6, "dara", dark_bg=True,
                    h=620, ground=1040, col_override=(51, 65, 85),
                    sweat=False)
        _thumb_bust(draw, 760, "tired", 0.6, "dara", dark_bg=True,
                    h=620, ground=1040, col_override=(15, 23, 42),
                    sweat=False)
        # 頭部の赤い警告点
        draw.ellipse([742, 330, 778, 366], fill=CLEAN_RED)
        draw.ellipse([730, 318, 790, 378],
                     outline=CLEAN_RED + (120,), width=5)
        # 淡く光るスマホ
        # スマホ上枠と目元の空間を確保するため14px下げる
        draw.rounded_rectangle([676, 506, 844, 734], radius=24,
                               fill=(226, 232, 240),
                               outline=(15, 23, 42), width=10)
        draw.line([726, 700, 794, 700], fill=(15, 23, 42), width=8)

    elif pattern == "clean_giant_number":
        # 4: 巨大数字×短文のみ。フチ・集中線・リボンなし。
        img = _clean_bg()
        draw = ImageDraw.Draw(img, "RGBA")
        token = _thumb_number_token(data) or "10倍"
        m = _THUMB_NUMBER_RE.search(token)
        num_part = m.group(1) if m else token
        unit_part = m.group(2) if m else ""
        size = 420
        while size > 160:
            f_num = get_font(size, "numblack")
            f_unit = get_font(int(size * 0.40), "sansblack")
            tracking = size * 0.02
            w_num = sum(draw.textlength(ch, font=f_num) + tracking
                        for ch in num_part) - tracking
            w_unit = draw.textlength(unit_part, font=f_unit) \
                if unit_part else 0
            if w_num + w_unit + 20 <= 660:
                break
            size -= 16
        bb = draw.textbbox((0, 0), num_part, font=f_num)
        y = 360 - (bb[3] - bb[1]) / 2 - bb[1]
        cx = 64
        for ch in num_part:
            draw.text((cx, y), ch, font=f_num, fill=CLEAN_RED)
            cx += draw.textlength(ch, font=f_num) + tracking
        if unit_part:
            ubb = draw.textbbox((0, 0), unit_part, font=f_unit)
            draw.text((cx + 20, y + bb[3] - ubb[3]), unit_part,
                      font=f_unit, fill=CLEAN_RED)
        # 反対側: 水平の短文2行＋棒人間1人だけ
        # アクセントは巨大数字と結論（300日等）に絞る。上段は黒単色。
        # テキスト群を上げてキャラ頭頂との余白を確保する。
        _clean_text(draw, (760, 84, 1216, 224), top_text,
                    color=CLEAN_INK, accent=CLEAN_INK,
                    max_size=104, align="left", weight="sansblack")
        _clean_text(draw, (760, 224, 1216, 364), bot_text,
                    color=CLEAN_INK, accent=CLEAN_RED,
                    max_size=104, align="left", weight="sansblack")
        _positive = any(w in (top_text + bot_text
                              + str(data.get("title") or ""))
                        for w in ("達成", "完了", "成功", "倍", "伸び",
                                  "続く", "習慣", "別人", "300日"))
        # ポジティブ文脈は驚き「！」の表情。右下セーフゾーン回避で
        # 中心を左へ寄せ、足元も下端から上げる。
        _thumb_stick(draw, 960, 700, 280,
                     "surprise", 0.3,
                     "dara", dark_bg=False, flip=-1, clean=True)

    elif pattern == "clean_split":
        # 5: 静かな2分割対比。真っ直ぐな縦線だけ、余白たっぷり。
        img = Image.new("RGB", (W, H), CLEAN_BG)
        draw = ImageDraw.Draw(img, "RGBA")
        draw.rectangle([0, 0, W // 2, H], fill=(238, 242, 247))
        draw.line([W // 2, 0, W // 2, H], fill=(203, 213, 225), width=3)
        left_word = str(data.get("thumb_a") or top_text or "10個書く")
        right_word = str(data.get("thumb_b") or bot_text or "3つだけ")
        # 「A：」「B：」接頭はクイズ用なので対比では外す
        left_word = re.sub(r"^[ABＡＢ][：:]\s*", "", left_word)
        right_word = re.sub(r"^[ABＡＢ][：:]\s*", "", right_word)
        # 見出しを上げ、左キャラのZzzとぶつからない余白を作る。
        # 左=コーラルレッド、右=ブルーの直感対比。
        _clean_text(draw, (56, 56, 596, 232), left_word,
                    color=CLEAN_INK, accent=CLEAN_RED,
                    max_size=128, align="center", weight="sansblack")
        _clean_text(draw, (684, 56, 1224, 232), right_word,
                    color=CLEAN_INK, accent=CLEAN_BLUE,
                    max_size=128, align="center", weight="sansblack")
        _thumb_stick(draw, 320, 696, 368, "tired", 0.8, "dara",
                     dark_bg=False, clean=True)
        _thumb_stick(draw, 960, 696, 368, "point", 0.4, "hack",
                     dark_bg=False, flip=-1, clean=True)
        f_mark = get_font(110, "sansblack")
        for cx, mark, col in ((140, "×", CLEAN_RED),
                              (1140, "✓", CLEAN_BLUE)):
            mw = draw.textlength(mark, font=f_mark)
            draw.text((cx - mw / 2, 300), mark, font=f_mark, fill=col)

    elif pattern == "diag_vs":
        # A: 斜め2分割・対比型。左=ダーク＋赤で失敗、右=明＋青で成功。
        img = Image.new("RGB", (W, H), (15, 23, 42))
        draw = ImageDraw.Draw(img, "RGBA")
        draw.polygon([(760, 0), (W, 0), (W, H), (520, H)],
                     fill=(219, 234, 254))
        bolt = [(760, 0), (700, 210), (742, 210), (640, 470),
                (684, 470), (520, H)]
        draw.line(bolt, fill=(250, 204, 21), width=30, joint="curve")
        draw.line(bolt, fill=(255, 255, 255), width=9, joint="curve")
        _thumb_stick(draw, 270, 718, 480, "tired", 0.7, "dara",
                     dark_bg=True)
        _thumb_stick(draw, 1010, 705, 520, "celebrate", 0.4, "hack",
                     dark_bg=False, flip=-1)
        _thumb_rich_text(draw, (84, 14, 780, 206), top_text,
                         sub_color=WHITE_C, accent_color=(239, 68, 68),
                         max_size=116, align="left", angle=-5)
        _thumb_rich_text(draw, (632, 472, W - 24, 690), bot_text,
                         sub_color=(15, 23, 42),
                         accent_color=(37, 99, 235),
                         max_size=116, align="right", angle=-5)

    elif pattern == "giant_number":
        # B: 巨大数字・データ衝撃型。真っ白方眼背景＋極太赤数字で
        # ハイコントラストに（2026-12-12 迫力強化）。
        img = _thumb_grid_bg()
        draw = ImageDraw.Draw(img, "RGBA")
        _thumb_burst(draw, 370, 390, (191, 219, 254), r_in=250)
        token = _thumb_number_token(data) or "10倍"
        m = _THUMB_NUMBER_RE.search(token)
        num_part = m.group(1) if m else token
        unit_part = m.group(2) if m else ""
        size = 400
        while size > 160:
            f_num = get_font(size, "anton")
            f_unit = get_font(int(size * 0.42), "dela")
            # 数字同士がくっつかないよう字間を少し広げる
            tracking = size * 0.045
            w_num = sum(draw.textlength(ch, font=f_num) + tracking
                        for ch in num_part) - tracking
            w_unit = draw.textlength(unit_part, font=f_unit) \
                if unit_part else 0
            if w_num + w_unit + 26 <= 760:
                break
            size -= 16
        x, y = 66, 372 - size * 0.52
        # フチはサイズ比例（黒0.11/白0.05）。本体は赤グラデーション。
        _bw, _ww = int(size * 0.11), int(size * 0.05)
        _passes = ((10, 12, (0, 0, 0), _bw, (0, 0, 0)),
                   (0, 0, (0, 0, 0), _bw, (0, 0, 0)),
                   (0, 0, (255, 255, 255), _ww, (255, 255, 255)))
        def _num_positions(dx, dy):
            pos, cx = [], x + dx
            for ch in num_part:
                pos.append((cx, y + dy, ch, f_num))
                cx += draw.textlength(ch, font=f_num) + tracking
            return pos
        for dx, dy, fill, sw, sf in _passes:
            for px, py, ch, fnt in _num_positions(dx, dy):
                draw.text((px, py), ch, font=fnt, fill=fill,
                          stroke_width=sw, stroke_fill=sf)
            if unit_part:
                draw.text((x + w_num + 26 + dx, y + size * 0.46 + dy),
                          unit_part, font=f_unit, fill=fill,
                          stroke_width=max(0, int(sw * 0.7)),
                          stroke_fill=sf)
        _items = _num_positions(0, 0)
        if unit_part:
            _items.append((x + w_num + 26, y + size * 0.46,
                           unit_part, f_unit))
        _paste_gradient_text(img, _items,
                             _thumb_gradient_pair((220, 38, 38)))
        draw_motif(draw, infer_motif(data), 1075, 172, 245, 0.6)
        _positive = any(w in (top_text + bot_text + str(data.get("title") or ""))
                        for w in ("達成", "完了", "成功", "倍", "伸び",
                                  "続く", "習慣", "別人", "300日"))
        _thumb_stick(draw, 1040, 718, 445,
                     "celebrate" if _positive else "surprise", 0.3,
                     "dara", dark_bg=False, flip=-1)
        _thumb_rich_text(draw, (30, 10, 920, 172), top_text,
                         sub_color=(15, 23, 42),
                         accent_color=(220, 38, 38),
                         max_size=104, align="left", angle=-5)
        _thumb_ribbon(draw, (28, 562, 790, 706), bot_text, NAVY,
                      sub_color=WHITE_C, accent_color=(250, 204, 21),
                      max_size=102, angle=-5)

    elif pattern == "closeup_burst":
        # C: 上半身ドアップ＋集中線＋ビネット。腰から上だけ見切れ拡大。
        img = _thumb_gradient((30, 27, 75), (2, 6, 23))
        draw = ImageDraw.Draw(img, "RGBA")
        for k in range(48):
            ang = 2 * math.pi * k / 48
            draw.line([640 + 190 * math.cos(ang), 360 + 190 * math.sin(ang),
                       640 + 1050 * math.cos(ang), 360 + 1050 * math.sin(ang)],
                      fill=(67, 56, 202), width=10)
        draw_motif(draw, infer_motif(data), 925, 395, 530, 0.5)
        _thumb_bust(draw, 430, "surprise", 0.35, "dara", dark_bg=True,
                    h=680, ground=1010)
        img = _thumb_vignette(img)
        draw = ImageDraw.Draw(img, "RGBA")
        _thumb_rich_text(draw, (52, 12, 888, 186), top_text,
                         sub_color=WHITE_C, accent_color=(250, 204, 21),
                         max_size=118, align="left", angle=-6)
        _thumb_rich_text(draw, (90, 518, 860, 690), bot_text,
                         sub_color=WHITE_C, accent_color=(239, 68, 68),
                         max_size=118, align="left", angle=-6)

    elif pattern == "bar_arrow_jump":
        # D: 棒グラフ急上昇/急落。真っ白方眼＋太い棒＋大きな数値ラベル。
        # 文字はキャラと被らない上段に置く。
        img = _thumb_grid_bg()
        draw = ImageDraw.Draw(img, "RGBA")
        decline = any(w in (top_text + bot_text
                            + str(data.get("title") or ""))
                      for w in ("急落", "低下", "半減", "下がる", "落ちる",
                                "減る", "消える"))
        base_y = 652
        draw.line([60, base_y, 660, base_y], fill=(15, 23, 42), width=10)
        heights = (470, 180) if decline else (180, 470)
        cols = ((148, 163, 184), (220, 38, 38)) if decline else \
            ((100, 116, 139), (37, 99, 235))
        token = _thumb_number_token(data) or "10倍"
        # 低い棒は「1倍」ではなく「従来」、高い棒は先端に「10倍！」
        short_label = "従来"
        # 右上コピー（例「完了率10倍」）とグラフ内ラベルの重複を避ける。
        # 実データでない数字は作らず「劇的UP」等の定性表現にする。
        if token and token in (top_text + bot_text):
            tall_label = "劇的DOWN" if decline else "劇的UP"
        else:
            tall_label = token + "！" if token.endswith("倍") \
                and not decline else token
        for i, (bh, col) in enumerate(zip(heights, cols)):
            bx = 115 + i * 275
            draw.rounded_rectangle([bx, base_y - bh, bx + 228, base_y],
                                   radius=16, fill=col,
                                   outline=(15, 23, 42), width=7)
        if decline:
            pts = [(180, 255), (520, 470)]
            head = [(520, 470), (430, 462), (482, 382)]
        else:
            pts = [(180, 470), (520, 255)]
            head = [(520, 255), (430, 263), (482, 343)]
        draw.line(pts, fill=(220, 38, 38), width=52)
        draw.line(pts, fill=(250, 204, 21), width=20)
        draw.polygon(head, fill=(220, 38, 38), outline=(15, 23, 42))
        # 数値ラベルは矢印の後に描き、矢印に隠れないようにする
        for i, bh in enumerate(heights):
            bx = 115 + i * 275
            label = tall_label if bh == max(heights) else short_label
            if label and bh == max(heights):
                _thumb_rich_text(draw, (bx - 12, base_y - bh + 14,
                                        bx + 240, base_y - bh + 140),
                                 label, sub_color=WHITE_C,
                                 accent_color=(250, 204, 21), max_size=96,
                                 borderless=True)
            elif label:
                _thumb_rich_text(draw, (bx - 30, base_y - bh - 118,
                                        bx + 198, base_y - bh - 8),
                                 label, sub_color=(15, 23, 42),
                                 accent_color=(220, 38, 38), max_size=84,
                                 align="left")
        _thumb_bust(draw, 1025, "tired" if decline else "surprise", 0.3,
                    "dara", dark_bg=False, flip=-1, h=680, ground=1005)
        _thumb_ribbon(draw, (34, 22, 632, 152), bot_text, NAVY,
                      sub_color=WHITE_C, accent_color=(250, 204, 21),
                      max_size=94, angle=-6)
        _thumb_rich_text(draw, (596, 52, W - 172, 244), top_text,
                         sub_color=(15, 23, 42),
                         accent_color=(220, 38, 38),
                         max_size=128, align="left", angle=-6)

    elif pattern == "stamp_warning":
        # E: 赤スタンプ警告。警告イエロー＋赤集中線、スタンプと
        # コピーの言葉重複を避ける。
        img = Image.new("RGB", (W, H), (250, 204, 21))
        draw = ImageDraw.Draw(img, "RGBA")
        for k in range(40):
            ang = 2 * math.pi * k / 40
            draw.line([760 + 240 * math.cos(ang), 375 + 240 * math.sin(ang),
                       760 + 1050 * math.cos(ang), 375 + 1050 * math.sin(ang)],
                      fill=(220, 38, 38), width=11)
        stamp_word = "NG"
        for w in ("今すぐやめろ", "逆効果", "禁止", "NG"):
            if w in (top_text + bot_text + str(data.get("title") or "")):
                stamp_word = w
                break
        top_line = top_text
        bot_line = bot_text
        if stamp_word in top_line and top_line.strip() != stamp_word:
            top_line = "良かれと思って"
        if stamp_word in bot_line and bot_line.strip() != stamp_word:
            bot_line = "やってるNG行動"
        draw_motif(draw, infer_motif(data), 815, 400, 530, 0.5,
                   bulb=False)  # 電球の輪郭が謎の輪っかになるため消す
        # 頭頂が左上コピー「書くほど停止」に重ならないよう右下へ
        _thumb_bust(draw, 295, "surprise", 0.35, "dara", dark_bg=False,
                    h=660, ground=1000)
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ldraw = ImageDraw.Draw(layer, "RGBA")
        sw = 360 + len(stamp_word) * 175
        ldraw.rounded_rectangle([815 - sw / 2, 262, 815 + sw / 2, 488],
                                radius=30, fill=(255, 255, 255, 225),
                                outline=(220, 38, 38), width=34)
        ldraw.rounded_rectangle([815 - sw / 2 + 28, 290,
                                 815 + sw / 2 - 28, 460],
                                radius=20, outline=(220, 38, 38), width=9)
        _thumb_rich_text(ldraw, (815 - sw / 2 + 36, 282,
                                 815 + sw / 2 - 36, 468), stamp_word,
                         sub_color=(220, 38, 38),
                         accent_color=(220, 38, 38), max_size=148,
                         borderless=True, shadow=False)
        img = Image.alpha_composite(
            img.convert("RGBA"),
            _rotate_layer_2x(layer, 11, (815, 375)))
        draw = ImageDraw.Draw(img, "RGBA")
        _thumb_rich_text(draw, (52, 14, 948, 194), top_line,
                         sub_color=(15, 23, 42),
                         accent_color=(220, 38, 38),
                         max_size=118, align="left", angle=-6)
        _thumb_ribbon(draw, (470, 556, W - 28, 700), bot_line, NAVY,
                      sub_color=WHITE_C, accent_color=(250, 204, 21),
                      max_size=104, angle=-5)

    elif pattern == "brain_xray":
        # F: 脳内レントゲン。ドアップしたダラけ君の頭をスキャン円で
        # 拡大し火花と1%警告を映す。文字と円は重ねない。
        img = _thumb_gradient((8, 47, 73), (2, 6, 23))
        draw = ImageDraw.Draw(img, "RGBA")
        for gx in range(0, W, 80):
            draw.line([gx, 0, gx, H], fill=(12, 74, 110), width=2)
        for gy in range(0, H, 80):
            draw.line([0, gy, W, gy], fill=(12, 74, 110), width=2)
        _thumb_bust(draw, 500, "surprise", 0.35, "dara", dark_bg=True,
                    h=680, ground=1010)
        draw.ellipse([595, 125, 1005, 535], fill=(15, 23, 42, 238),
                     outline=WHITE_C, width=20)
        draw.line([955, 485, 1145, 675], fill=WHITE_C, width=38)
        draw.line([955, 485, 1145, 675], fill=(100, 116, 139), width=20)
        for sx, sy, ln, ang in ((700, 230, 95, -0.6), (800, 195, 110, 0.2),
                                (905, 245, 90, 0.9), (735, 320, 80, -1.2),
                                (880, 330, 85, 1.4)):
            pts = [(sx, sy)]
            for i in range(1, 5):
                px_ = sx + ln * i / 4 * math.cos(ang) + (26 if i % 2 else -26) * math.sin(ang)
                py_ = sy + ln * i / 4 * math.sin(ang) - (26 if i % 2 else -26) * math.cos(ang)
                pts.append((px_, py_))
            draw.line(pts, fill=(250, 204, 21), width=13, joint="curve")
            draw.line(pts, fill=(239, 68, 68), width=6, joint="curve")
        draw.polygon([(800, 300), (715, 440), (885, 440)],
                     fill=(250, 204, 21), outline=(0, 0, 0))
        _thumb_text_box(draw, (752, 352, 848, 438), "!", BLACK_C,
                        stroke_fill=(250, 204, 21), max_size=96,
                        shadow=False)
        draw.rounded_rectangle([690, 452, 910, 512], radius=13,
                               outline=WHITE_C, width=8)
        draw.rectangle([910, 470, 936, 494], fill=WHITE_C)
        draw.rectangle([699, 461, 718, 503], fill=(239, 68, 68))
        _thumb_text_box(draw, (724, 452, 904, 512), "1%", (239, 68, 68),
                        max_size=54, shadow=False)
        _thumb_rich_text(draw, (84, 12, 860, 178), top_text,
                         sub_color=WHITE_C, accent_color=(250, 204, 21),
                         max_size=112, align="left", angle=-5)
        _thumb_rich_text(draw, (88, 534, 720, 704), bot_text,
                         sub_color=WHITE_C, accent_color=(239, 68, 68),
                         max_size=118, align="left", angle=-6)

    elif pattern == "before_after":
        # G: ビフォーアフター。キャラ大きく、矢印太く光らせ、ラベルは
        # 下端から上げて赤/青帯座布団で大きく。
        img = Image.new("RGB", (W, H), (69, 10, 10))
        draw = ImageDraw.Draw(img, "RGBA")
        draw.rectangle([W // 2, 0, W, H], fill=(219, 234, 254))
        _thumb_burst(draw, 960, 320, (147, 197, 253), r_in=180)
        left_label = str(data.get("thumb_left") or top_text or "1日目：挫折")
        right_label = str(data.get("thumb_right") or bot_text
                          or "1ヶ月後：別人")
        _thumb_stick(draw, 295, 548, 475, "tired", 0.8, "dara",
                     dark_bg=True)
        _thumb_stick(draw, 980, 565, 455, "celebrate", 0.4, "dara",
                     dark_bg=False, flip=-1)
        for glow_w, alpha in ((34, 70), (20, 110)):
            for i in range(3):
                ax = 512 + i * 86
                draw.polygon([(ax - glow_w, 252 - glow_w // 2),
                              (ax + 104 + glow_w, 360),
                              (ax - glow_w, 468 + glow_w // 2)],
                             fill=(250, 204, 21, alpha))
        for i, col in enumerate(((220, 38, 38), (245, 158, 11),
                                 (250, 204, 21))):
            ax = 512 + i * 86
            draw.polygon([(ax, 252), (ax + 104, 360), (ax, 468)],
                         fill=col, outline=WHITE_C, width=6)
        _thumb_ribbon(draw, (50, 526, 582, 668), left_label,
                      (185, 28, 28), sub_color=WHITE_C,
                      accent_color=(250, 204, 21), max_size=96, angle=-5)
        _thumb_ribbon(draw, (698, 526, 1230, 668), right_label, NAVY,
                      sub_color=WHITE_C, accent_color=(250, 204, 21),
                      max_size=96, angle=-5)

    elif pattern == "two_choice_quiz":
        # H: 二択クイズ。ネタバレ厳禁——左右対等な色・思考ポーズ、
        # 紙吹雪なし、巨大な？で迷わせる。
        img = _thumb_gradient((30, 27, 75), (2, 6, 23))
        draw = ImageDraw.Draw(img, "RGBA")
        question = str(data.get("thumb_question") or
                       (top_text if ("？" in top_text or "?" in top_text
                                     or "どっち" in top_text)
                        else "続くのはどっち？"))
        label_a = str(data.get("thumb_a") or "A：毎日1時間")
        label_b = str(data.get("thumb_b") or "B：3日坊主100回")
        if any(w in label_a for w in ("挫折", "失敗", "続かない", "負け")):
            label_a = "A：毎日1時間"
        if any(w in label_b for w in ("仕組みで続く", "成功", "正解",
                                      "勝ち", "別人", "続く")):
            label_b = "B：3日坊主100回"
        _thumb_rich_text(draw, (130, 10, W - 180, 176), question,
                         sub_color=WHITE_C, accent_color=(250, 204, 21),
                         max_size=108, angle=-5)
        for i, (px0, fill) in enumerate(((42, (127, 29, 29)),
                                         (672, (30, 58, 138)))):
            px1 = px0 + 566
            draw.rounded_rectangle([px0, 192, px1, 694], radius=30,
                                   fill=fill, outline=WHITE_C, width=8)
            # 左右でポーズ差別化（左=疲労・Zzz / 右=迷い・？）。
            # どちらも勝者演出なしでネタバレ厳禁は維持する。
            _thumb_bust(draw, px0 + 283,
                        "tired" if i == 0 else "idle", 0.5, "dara",
                        dark_bg=True, flip=1 if i == 0 else -1,
                        h=545, ground=925)
            if i == 0:
                for k, (zx, zy, zs) in enumerate(
                        ((px0 + 372, 318, 42), (px0 + 408, 268, 54),
                         (px0 + 452, 212, 68))):
                    _thumb_text_box(draw, (zx, zy, zx + zs, zy + zs),
                                    "Z", (203, 213, 225),
                                    stroke_fill=(127, 29, 29),
                                    max_size=zs, shadow=False)
            else:
                _thumb_text_box(draw, (px0 + 420, 216, px0 + 512, 330),
                                "?", (250, 204, 21),
                                stroke_fill=(30, 58, 138),
                                max_size=104, shadow=False)
            _thumb_ribbon(draw, (px0 + 10, 558, px1 - 10, 680),
                          label_a if i == 0 else label_b, (15, 23, 42),
                          sub_color=WHITE_C,
                          accent_color=(250, 204, 21), max_size=60,
                          angle=-4)
        draw.ellipse([548, 268, 732, 452], fill=(250, 204, 21),
                     outline=(15, 23, 42), width=10)
        _thumb_text_box(draw, (568, 282, 712, 442), "?", (15, 23, 42),
                        stroke_fill=(250, 204, 21), max_size=168,
                        shadow=False)

    elif pattern == "minimal_single_word":
        # I: 超余白×1フレーズ＋キャラ1人。装飾・バッジ・縁取りなし。
        dark = str(data.get("thumb_minimal_bg") or "") == "dark"
        bg = (11, 17, 32) if dark else (248, 250, 252)
        img = Image.new("RGB", (W, H), bg)
        draw = ImageDraw.Draw(img, "RGBA")
        phrase = str(data.get("thumb_minimal") or top_text
                     or "努力はムダ。")
        # 机に突っ伏す雰囲気: 細い机ライン＋うなだれるダラけ君1人だけ
        desk_col = (51, 65, 85) if dark else (203, 213, 225)
        draw.line([780, 628, 1180, 628], fill=desk_col, width=6)
        _thumb_stick(draw, 980, 720, 380, "tired", 0.8, "dara",
                     dark_bg=dark)
        _thumb_minimal_text(
            draw, (96, 150, 980, 330), phrase,
            color=(248, 250, 252) if dark else (15, 23, 42),
            accent=(239, 68, 68), max_size=128, align="left")

    elif pattern == "minimal_data_graph":
        # J: 図解1個×1フレーズのみ。棒人間・バッジ・縁取りなし。
        img = Image.new("RGB", (W, H), (248, 250, 252))
        draw = ImageDraw.Draw(img, "RGBA")
        phrase = str(data.get("thumb_minimal") or top_text
                     or "4日目で終了")
        axis = (203, 213, 225)
        draw.line([170, 190, 170, 600], fill=axis, width=4)
        draw.line([170, 600, 1130, 600], fill=axis, width=4)
        pts = [(230, 300), (470, 318), (710, 338), (950, 565)]
        # 急落点の静かな強調（破線＋薄い赤面）
        for yy in range(360, 600, 26):
            draw.line([950, yy, 950, yy + 13], fill=(252, 165, 165),
                      width=4)
        draw.polygon([pts[2], pts[3], (950, 600), (710, 600)],
                     fill=(254, 226, 226))
        draw.line(pts, fill=(220, 38, 38), width=14, joint="curve")
        for px, py in pts:
            draw.ellipse([px - 15, py - 15, px + 15, py + 15],
                         fill=(220, 38, 38),
                         outline=(248, 250, 252), width=5)
        f_axis = get_font(34, "heading")
        for i, (px, _py) in enumerate(pts):
            label = f"{i + 1}日目"
            lw = draw.textlength(label, font=f_axis)
            draw.text((px - lw / 2, 618), label, font=f_axis,
                      fill=(100, 116, 139))
        _thumb_minimal_text(draw, (96, 52, 900, 190), phrase,
                            color=(15, 23, 42), accent=(220, 38, 38),
                            max_size=104, align="left")

    elif pattern == "minimal_silhouette":
        # K: 雰囲気1枚絵×極小ワード。ダーク背景＋スマホの青白い光。
        img = Image.new("RGB", (W, H), (11, 17, 32))
        draw = ImageDraw.Draw(img, "RGBA")
        phrase = str(data.get("thumb_minimal") or top_text
                     or "脳が溶ける。")
        # スマホ画面の青白いグロー
        for gr, alpha in ((360, 14), (270, 22), (190, 34)):
            draw.ellipse([640 - gr, 520 - gr, 640 + gr, 520 + gr],
                         fill=(125, 211, 252, alpha))
        # シルエット（輪郭のリムライトをずらして重ねる）
        _thumb_bust(draw, 646, "tired", 0.6, "dara", dark_bg=True,
                    h=640, ground=1010, col_override=(71, 85, 105))
        _thumb_bust(draw, 640, "tired", 0.6, "dara", dark_bg=True,
                    h=640, ground=1010, col_override=(15, 23, 42))
        # 頭部の赤い警告点滅
        draw.ellipse([622, 282, 658, 318], fill=(239, 68, 68))
        draw.ellipse([610, 270, 670, 330], outline=(239, 68, 68, 120),
                     width=5)
        # 青白く光るスマホ
        draw.rounded_rectangle([556, 452, 724, 700], radius=26,
                               fill=(186, 230, 253),
                               outline=(15, 23, 42), width=10)
        draw.line([606, 668, 674, 668], fill=(15, 23, 42), width=8)
        _thumb_minimal_text(draw, (72, 556, 620, 672), phrase,
                            color=(248, 250, 252),
                            accent=(239, 68, 68), max_size=72,
                            align="left")

    elif pattern == "sandwich_vs":
        # 配色はタイトル等から決定的に選び、毎回同じ見た目にならないようにする
        seed_src = str(data.get("title") or "") + str(data.get("theme") or "") \
            + top_text + bot_text
        pal = SANDWICH_PALETTES[sum(seed_src.encode("utf-8"))
                                % len(SANDWICH_PALETTES)]
        motif = infer_motif(data)
        img = _thumb_gradient(pal["bg"][0], pal["bg"][1])
        draw = ImageDraw.Draw(img, "RGBA")
        _thumb_burst(draw, W // 2, 360, pal["burst"])
        # 中央のテーマモチーフ（大きくカラフルに）
        draw_motif(draw, motif, W // 2, 382, 290, 0.8)
        # 左右ラベル＋極太棒人間（思い込み vs 心理の真実）
        draw.rounded_rectangle([56, 188, 356, 258], radius=18,
                               fill=(75, 85, 99), outline=(255, 255, 255),
                               width=5)
        _thumb_text_box(draw, (66, 194, 346, 252), "思い込み", WHITE_C,
                        max_size=52, shadow=False)
        draw_stick_anim(draw, 240, 548, 240, "tired", 0.6,
                        ink=(17, 24, 39), head=WHITE_C, character="dara")
        draw.rounded_rectangle([924, 188, 1224, 258], radius=18, fill=RED_C,
                               outline=(255, 255, 255), width=5)
        _thumb_text_box(draw, (934, 194, 1214, 252), "心理の真実", WHITE_C,
                        max_size=52, shadow=False)
        draw.ellipse([900, 264, 1172, 536], outline=RED_C, width=12)
        draw_stick_anim(draw, 1036, 548, 240, "point", 0.4, flip=-1,
                        ink=(17, 24, 39), head=WHITE_C, character="hack")
        # VSバッジ（モチーフ上部に重ねる）
        draw.ellipse([W // 2 - 62, 196, W // 2 + 62, 320], fill=RED_C,
                     outline=WHITE_C, width=8)
        _thumb_text_box(draw, (W // 2 - 54, 206, W // 2 + 54, 310), "VS",
                        WHITE_C, max_size=68, shadow=False)
        # 上下の極太帯（文字は横幅いっぱい近くまで大きく）
        draw.rectangle([0, 0, W, 172], fill=pal["top"])
        _thumb_text_box(draw, (24, 10, W - 196, 162), top_text, WHITE_C,  # 右上はバッジ用
                        max_size=152)
        draw.rectangle([0, 548, W, H], fill=pal["bottom"])
        _thumb_text_box(draw, (24, 558, W - 24, H - 10), bot_text, YEL,
                        max_size=152)

    elif pattern == "left_text_stick":
        img = _thumb_gradient(NAVY, (7, 17, 45))
        draw = ImageDraw.Draw(img, "RGBA")
        _thumb_burst(draw, 1010, 360, (30, 58, 138), r_in=200)
        draw.ellipse([790, 90, 1240, 540], fill=(30, 58, 138))
        draw.ellipse([790, 90, 1240, 540], outline=YEL, width=8)
        draw_stick_anim(draw, 1015, 545, 420, "surprise", 0.25, flip=-1,
                        ink=WHITE_C, head=WHITE_C, character="hack")
        draw.rectangle([0, 0, 18, H], fill=RED_C)
        _thumb_text_box(draw, (52, 70, 790, 330), top_text, WHITE_C,
                        max_size=150, align="left")
        draw.rectangle([56, 356, 420, 368], fill=YEL)
        _thumb_text_box(draw, (52, 392, 800, 660), bot_text, YEL,
                        max_size=158, align="left")

    elif pattern == "yellow_warning":
        img = Image.new("RGB", (W, H), YEL)
        draw = ImageDraw.Draw(img, "RGBA")
        _thumb_stripes(draw, 0, 54)
        _thumb_stripes(draw, H - 54, H)
        draw.ellipse([1010, 120, 1210, 320], fill=RED_C, outline=BLACK_C, width=7)
        _thumb_text_box(draw, (1020, 130, 1200, 310), "!", WHITE_C,
                        max_size=190, shadow=False)
        draw_stick_anim(draw, 1095, 640, 300, "tired", 0.8, flip=-1,
                        ink=BLACK_C, head=WHITE_C, character="dara")
        _thumb_text_box(draw, (48, 96, 990, 360), top_text, BLACK_C,
                        stroke_fill=WHITE_C, max_size=156, align="left")
        draw.rounded_rectangle([48, 392, 960, 620], radius=22, fill=BLACK_C)
        _thumb_text_box(draw, (72, 404, 936, 608), bot_text, YEL,
                        stroke_fill=BLACK_C, max_size=140, align="left",
                        shadow=False)

    elif pattern == "giant_question":
        img = _thumb_gradient((15, 23, 42), (2, 6, 23))
        draw = ImageDraw.Draw(img, "RGBA")
        for (x, y, s) in [(120, 110, 7), (300, 620, 6), (620, 90, 5),
                          (760, 640, 7), (90, 400, 5), (520, 660, 5)]:
            draw.ellipse([x - s, y - s, x + s, y + s], fill=(148, 163, 184))
        f_q = get_font(560, "black")
        draw.text((838, 62), "?", font=f_q, fill=YEL,
                  stroke_width=14, stroke_fill=BLACK_C)
        draw_stick_anim(draw, 855, 660, 300, "question", 0.5, flip=-1,
                        ink=WHITE_C, head=WHITE_C, character="dara")
        _thumb_text_box(draw, (52, 84, 860, 350), top_text, WHITE_C,
                        max_size=152, align="left")
        draw.rectangle([56, 376, 380, 388], fill=RED_C)
        _thumb_text_box(draw, (52, 408, 880, 664), bot_text, RED_C,
                        stroke_fill=WHITE_C, max_size=156, align="left")

    elif pattern == "ab_split":
        img = Image.new("RGB", (W, H), (37, 99, 235))
        draw = ImageDraw.Draw(img, "RGBA")
        draw.polygon([(700, 0), (W, 0), (W, H), (480, H)], fill=RED_C)
        draw.line([(700, 0), (480, H)], fill=WHITE_C, width=12)
        draw_stick_anim(draw, 300, 600, 330, "tired", 0.7,
                        ink=WHITE_C, head=WHITE_C, character="dara")
        draw_stick_anim(draw, 985, 600, 330, "celebrate", 0.45, flip=-1,
                        ink=WHITE_C, head=WHITE_C, character="hack")
        draw.ellipse([W // 2 - 62, 300, W // 2 + 62, 424], fill=BLACK_C,
                     outline=WHITE_C, width=8)
        _thumb_text_box(draw, (W // 2 - 54, 308, W // 2 + 54, 416), "VS",
                        YEL, max_size=66, shadow=False)
        draw.rounded_rectangle([36, 36, 760, 196], radius=20, fill=BLACK_C)
        _thumb_text_box(draw, (56, 46, 740, 186), top_text, WHITE_C,
                        max_size=116, align="left", shadow=False)
        draw.rounded_rectangle([500, 524, W - 36, 684], radius=20, fill=YEL)
        _thumb_text_box(draw, (520, 534, W - 56, 674), bot_text, BLACK_C,
                        stroke_fill=YEL, max_size=116, align="right",
                        shadow=False)

    elif pattern == "center_impact":
        img = _thumb_gradient((185, 28, 28), (185, 28, 28))
        draw = ImageDraw.Draw(img, "RGBA")
        _thumb_burst(draw, W // 2, 400, (239, 68, 68), r_in=160)
        draw.rounded_rectangle([290, 44, 990, 196], radius=76, fill=WHITE_C)
        _thumb_text_box(draw, (330, 56, 950, 184), top_text, BLACK_C,
                        stroke_fill=WHITE_C, max_size=112, shadow=False)
        draw_stick_anim(draw, 170, 660, 330, "surprise", 0.3,
                        ink=WHITE_C, head=WHITE_C, character="dara")
        draw_stick_anim(draw, 1110, 660, 330, "point", 0.5, flip=-1,
                        ink=WHITE_C, head=WHITE_C, character="hack")
        _thumb_text_box(draw, (210, 250, W - 210, 560), bot_text, YEL,
                        max_size=210)

    elif pattern == "before_after":
        img = Image.new("RGB", (W, H), (226, 232, 240))
        draw = ImageDraw.Draw(img, "RGBA")
        draw.rectangle([W // 2, 0, W, H], fill=(254, 249, 195))
        draw.rectangle([W // 2 - 5, 0, W // 2 + 5, H], fill=BLACK_C)
        _thumb_text_box(draw, (40, 36, W // 2 - 40, 150), "ビフォー",
                        (100, 116, 139), stroke_fill=WHITE_C, max_size=72)
        _thumb_text_box(draw, (W // 2 + 40, 36, W - 40, 150), "アフター",
                        RED_C, stroke_fill=WHITE_C, max_size=72)
        draw_stick_anim(draw, 320, 520, 330, "tired", 0.9,
                        ink=(71, 85, 105), head=WHITE_C, character="dara")
        draw_stick_anim(draw, 960, 520, 330, "celebrate", 0.4, flip=-1,
                        ink=(30, 41, 59), head=WHITE_C, character="hack")
        draw.polygon([(560, 330), (680, 330), (680, 296), (760, 368),
                      (680, 440), (680, 406), (560, 406)], fill=RED_C,
                     outline=WHITE_C, width=5)
        draw.rounded_rectangle([36, 548, W // 2 - 30, 684], radius=18,
                               fill=(71, 85, 105))
        _thumb_text_box(draw, (52, 556, W // 2 - 46, 676), top_text, WHITE_C,
                        max_size=88, shadow=False)
        draw.rounded_rectangle([W // 2 + 30, 548, W - 36, 684], radius=18,
                               fill=RED_C)
        _thumb_text_box(draw, (W // 2 + 46, 556, W - 52, 676), bot_text, YEL,
                        max_size=88, shadow=False)

    elif pattern == "dark_minimal":
        img = _thumb_gradient((17, 24, 39), (3, 7, 18))
        draw = ImageDraw.Draw(img, "RGBA")
        draw.rectangle([64, 120, 64 + 120, 132], fill=YEL)
        draw.ellipse([940, 90, 1180, 330], outline=(51, 65, 85), width=5)
        draw_stick_anim(draw, 1050, 660, 320, "sit_think", 0.6, flip=-1,
                        ink=WHITE_C, head=(17, 24, 39), character="hack")
        _thumb_text_box(draw, (64, 160, 880, 400), top_text, WHITE_C,
                        max_size=138, align="left")
        _thumb_text_box(draw, (64, 428, 900, 640), bot_text, YEL,
                        max_size=138, align="left")

    elif pattern == "diagonal_pop":
        img = Image.new("RGB", (W, H), WHITE_C)
        draw = ImageDraw.Draw(img, "RGBA")
        draw.polygon([(0, 470), (W, 250), (W, H), (0, H)], fill=NAVY)
        draw.polygon([(0, 500), (W, 280), (W, 330), (0, 550)], fill=YEL)
        draw.ellipse([930, 40, 1240, 350], fill=(219, 234, 254))
        draw_stick_anim(draw, 1085, 400, 320, "point", 0.5, flip=-1,
                        ink=(30, 41, 59), head=WHITE_C, character="hack")
        # 斜め文字: 透明レイヤーに描いて回転
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ldraw = ImageDraw.Draw(layer, "RGBA")
        _thumb_text_box(ldraw, (48, 60, 960, 300), top_text, NAVY,
                        stroke_fill=WHITE_C, max_size=150, align="left")
        _thumb_text_box(ldraw, (48, 420, 1050, 660), bot_text, YEL,
                        max_size=162, align="left")
        img = Image.alpha_composite(img.convert("RGBA"),
                                    _rotate_layer_2x(layer, 3.5,
                                                     (W // 2, H // 2)))
        draw = ImageDraw.Draw(img, "RGBA")

    elif pattern == "bubble_big_bottom":
        img = _thumb_gradient((219, 234, 254), (191, 219, 254))
        draw = ImageDraw.Draw(img, "RGBA")
        draw_stick_anim(draw, 215, 400, 320, "question", 0.5,
                        ink=(30, 41, 59), head=WHITE_C, character="dara")
        draw.rounded_rectangle([420, 52, 1236, 300], radius=44, fill=WHITE_C,
                               outline=BLACK_C, width=7)
        draw.polygon([(430, 240), (330, 300), (470, 300)], fill=WHITE_C,
                     outline=BLACK_C)
        draw.line([(430, 240), (330, 300)], fill=BLACK_C, width=7)
        draw.line([(330, 300), (470, 300)], fill=BLACK_C, width=7)
        _thumb_text_box(draw, (460, 72, 1196, 280), top_text, BLACK_C,
                        stroke_fill=WHITE_C, max_size=128, shadow=False)
        draw.rectangle([0, 400, W, H], fill=NAVY)
        draw.rectangle([0, 400, W, 416], fill=RED_C)
        _thumb_text_box(draw, (40, 432, W - 40, H - 28), bot_text, YEL,
                        max_size=196)

    img = img.convert("RGBA")
    if pattern in THUMB_MINIMAL_PATTERNS:
        pass  # 引き算サムネはバッジなし（静けさを守る）
    elif pattern in THUMB_PATTERNS:
        # 新パターンは主役を大きく見せるためバッジは右上に小さくロゴ的に
        draw_channel_badge(ImageDraw.Draw(img, "RGBA"), W - 56, 56, 34)
    else:
        draw_channel_badge(ImageDraw.Draw(img, "RGBA"), W - 92, 86, 68)
    img.convert("RGB").save(out_path)
    log(f"サムネイル生成: パターン {pattern}")
    return pattern


# ---------------------------------------------------------------- Gemini 台本
OUTLINE_PROMPT = """あなたはYouTube「人の心理」解説チャンネルの企画担当です。
コンセプトは「日常あるあるコント × 2人掛け合いエンタメ解説」。
看板キャラ2人（ダラけ君=視聴者代表のツッコミ・感情役、
ハック博士=優しい解説・導き役）の自然な口語の会話劇で進める。
1人の硬い朗読・論文調は完全禁止。専門用語の羅列も禁止し、
中学生でも直感で分かる日常の言葉に言い換えること。
冒頭と中盤には、視聴者が「自分のことだ！」と苦笑する具体的な
日常あるあるミニドラマ（失敗シーンの再現）を必ず入れる前提で企画すること。
心理実験は結論だけを15秒以内で要約し、手順の細かい説明はしないこと。

# 作者の修正傾向（過去の台本レビューから学習したルール。必ず反映する）
{edit_rules}

# 企画の3軸（厳密に守ること）
- 軸1（ジャンル）: 人の心理・脳のバグの仕組み
- 軸2（ターゲットの悩み）: 仕事・勉強の自己管理。今回の悩みテーマは
  「{sub_topic}」に固定すること（この悩みに悩む人向けの企画にすること）
- 軸3（制約・切り口）: 根性論や気合は一切不要という前提で、
  「今日から5分で脳の仕組みを逆手に取る実践法」につながる内容にすること
- 直近の動画で扱った悩みテーマ（{avoid_topics}）は絶対に選ばないこと
- intro_type: 冒頭10〜15秒の導入パターンを以下6種から、テーマと最も相性が良く、
  かつ直近3本で使った（{avoid_intros}）もの以外から1つ選ぶこと
  relatable_struggle（あるある情景・心の葛藤共感）/
  daily_mystery（日常の小さな違和感・なぜ？投げかけ）/
  counter_quiz（直感と逆の2択クイズ参加型）/
  psych_experiment（有名心理実験・エピソード物語）/
  single_stat_shock（数字データ1つだけ提示）/
  future_contrast（未来のビフォー・アフター想像）

# 過去に扱ったテーマ（重なるテーマは絶対に避ける）
{past_themes}

# 要件
- テーマは過去と重ならない新しいものを自分で選ぶこと
- core_message: まず「この動画で1番伝えたい結論」を平易な1文（30文字以内）で
  決めること。タイトルとサムネは必ずこの結論から作ること。
  例:「ご褒美を先に約束すると、やる気と集中力が半分に減る」
- title: 「具体的な題材・状況＋結果／主張」がタイトル単体で分かる文にすること。
  全角26〜30文字を目安とするが、分かりやすさのため多少の逸脱（22〜34文字）は
  許容する。分類タグや「｜満率3%」のような意味不明な造語・数値タグは禁止。
  良い例:「ご褒美を用意すると集中力が消える理由と対策法」
  良い例:「スマホを机に置くだけで集中力が下がる実験結果」
  悪い例:「自分へのご褒美が逆効果？やる気が出ない本当の理由と対策法」
  （何がどうなるのか結論が見えない）
- サムネイルは【データ・ストーリー構図】路線のみ。画面の65%以上で
  実験・統計・物理メタファーそのものを精密に描き、文字を隠しても
  絵だけで異常事態や比較が伝わる構成にする（集中線・斜めリボン・
  太い縁取り・原色背景・バッジ等の騒がしい装飾は使わない）。
  thumb_pattern_hint で構図を指定:
  story_cliff_chart（精密データ急落・落下グラフ）/
  story_scale_tower（圧倒的縮尺差・高さ比較）/
  story_weight_crush（TODOブロック重圧比較）/
  story_crowd_pyramid（100人分布・生存者可視化）/
  story_energy_drain（脳バッテリー消耗のシステム図解）
  【コピーのネタバレ・説教禁止】「努力はムダ。」「年間300日」のような
  説教や結果の全ネタバレは禁止。thumb_minimal には
  「なぜ〇〇するのか？」「〇〇を3つに絞った結果…」のような
  知的好奇心のギャップを作るフレーズ（8〜13文字程度、2行以内）を
  必ず入れること。タイトルと同じ文章・言い換えも禁止。
  例:「なぜ4日目に88%が消えるのか？」「3日坊主を100回やった結果…」
  「100人中、続くのは何人？」「スマホが脳を吸い取る仕組み」
  キーワード1語だけが赤/青でハイライトされるため、単語の途中で
  色が変わるような不自然な区切り方はしないこと。
  thumb_top / thumb_bottom は補助文言（各3〜6文字、合計10〜14文字）。
  数字（〇倍・〇%）が図解の注釈になる企画では
  thumb_number にその数字（例「100倍」「88%」）を入れること。
  数字は台本データに基づく場合のみ使い、捏造しないこと。
  【答えを隠す】サムネイル内で答え・オチをすべて見せないこと。
  story_scale_tower では到達日数・倍率（例「300日」「100倍」）を
  文言に出さず「？？？」の余白を残す。story_crowd_pyramid では
  上位%・人数（例「上位9%」）を文言に出さず「？」だけ残す。
  視聴者がクリックしたくなる疑問の余白を必ず作ること。
  【story_weight_crush の対比】thumb_a / thumb_b に対比ラベルを
  各3〜8文字で入れること（例「10個抱える人」vs「3つに絞る人」）。
  左右で同じ言葉を重複させないこと。
- 【抽象語の禁止】「真実」「罠」「カラクリ」「衝撃」「正体」「秘密」等の抽象語
  だけで題材や結論が分からないタイトル／サムネ文は禁止。使う場合も必ず
  具体的な題材と結果を併記すること。
  悪い例: thumb_top「「終わったらケーキ」の罠」だけでは何の話か分からない
  良い例: title「ご褒美を用意すると集中力が消える理由」／
  thumb_top「集中力半減」＋thumb_bottom「実は逆効果」
- motif: サムネイル中央と動画画面に大きく描くテーマ固有イラストを次から1つ選ぶこと
cake（ケーキ・ご褒美）/ smartphone（スマホ）/ clock（目覚まし時計）/
brain（脳）/ money（お金）/ bed（ベッド・睡眠）/ coffee（コーヒー）/
game（ゲーム）/ book（本・勉強）/ timer（タイマー）/ mirror（鏡）/ scale（天秤）/ calendar（カレンダー）/ battery（電池）/ rocket（ロケット）/ plant（植物）/ magnet（磁石）/ trophy（トロフィー）
- 【最重要】分かりやすさを最優先すること。ただしサムネ文言は
  タイトルの言い換えにせず、合計10〜14文字のパワーワードに絞ること。
- design: 動画全体のカラーテーマを1つ選ぶこと
unified（統一パレット固定）
- sections: 必ず8つのブロック構成（下記8ブロックと1対1対応）。各部に title
  （10文字以内の短い章タイトル）と summary（内容要約80文字程度）。
  フェーズの順序を入れ替えたり、部を増減したりしないこと
- 【独自の視点は自然な会話に溶かす】他チャンネルでも言える一般論だけで
  終わらせないこと。unique_angle として独自の比喩・言い換えを1つ決めること。
  ただし「個人的には〜」「正直、私は〜」「私なら〜」等の定型フレーズは
  【禁止】。独自視点は、ダラけ君の実感のあるリアクションや体験談風の
  あるある、ハック博士の比喩として会話の流れの中で自然に出すこと。
  実際に実験・測定したとは言わないこと（感想・解釈として語る）。
- 【1テーマ完結・脱線禁止】解決策（ハック）は動画全体で【必ず1つだけ】。
  別のノウハウ・別の習慣・別のテーマを途中で混ぜないこと。
  第1の実験・データ（experiment）は【1つだけ】選び、説明は第2ブロックで
  1回だけ完結させること。後半で同じ実験を繰り返さないこと。
  第5ブロック用に、常識的なNG対策が逆効果になることを示す【別の】データ
  （ng_data）を1つだけ固定すること（experiment の再説明は禁止）。
  同じ比喩・同じ結論の言い回しも章を変えて2回以上繰り返さないこと
  （各ブロックで必ず新しい情報へ進める。水増し・ループ禁止）。
  experiment / ng_data / solution（唯一の解決策1つ）をここで固定し、
  全編それ以外を出さないこと。
- 【尺】完成動画は8分15秒以上（上限なし）。台本全体で約3,050文字以上に
  なる密度で企画すること（薄い内容を引き伸ばさない）。

- 【ブロックごとに完全に別の話題・別の実験】8分以上の尺は同じ結論の
  言い換え繰り返しではなく、各ブロック固有の話題・実験・データで確保すること。
  block_topics に8ブロック分の固有トピックを列挙し互いに重複させないこと。
  実験・データはブロックごとに別: 第2=experiment（第1の事実）、
  第4=mechanism_data（なぜ挫折するかの別の実験・メカニズム）、
  第5=ng_data（NG対策が逆効果になるさらに別のデータ）。
  同じ実験・同じ数字・同じ結論フレーズを複数ブロックで繰り返すことは禁止。
- 【核シミュレーションは1回だけ】タイトルの核となる換算（例「100回で
  300日」）は core_simulation として固定し、第3ブロックで最大60秒相当
  だけ使うこと。他ブロックではその数字・言い回しを繰り返さないこと
  （第8ブロックの締めで短く触れるのは可）。
- 【ファクトチェック制約】実在の心理学実験・論文を引用する際は、研究者名・
  年号・実験内容・数値を正確に一致させること（別の実験の内容や数値を
  混ぜない）。自信のない年号・数値は書かず、定性的に述べること。
  架空の「100人シミュレーション数値」等を実在の統計・実験結果のように
  断定表現しないこと。架空の例・試算を出す場合は、必ず
  「仮定のシミュレーション」「仮試算」「モデルケースで試算すると」と明記すること。
  「ブドウ糖が枯渇する」等の古い断定表現は使わず、「脳の注意資源
  （判断エネルギー）が消耗し、前頭前野のブレーキが効かなくなる」のように
  最新の知見に沿った表現にすること。

# ストーリー構成（8ブロック一本道を厳守。順序逆転・脱線・重複は禁止）
第1ブロック 結論先出し＆損失フック（0:00〜0:20 / 約130字）:
  挨拶・前置き禁止。視聴者の痛みを突く強烈な一言＋「脳のバグを5分で
  書き換える方法」を宣言し、結論を先出しする。あるある失敗コントもここ。
  【冒頭15秒フック必須】最初の15秒以内に悩みへの一言と解決策の結論を出す
第2ブロック 第1の事実（0:20〜1:35 / 約440字）: experiment 1つだけで
  直感を裏切る統計・心理実験を提示し、1回限りで完結させる。
  dynamic_chart で数値を大きく見せる前提で summary を書く
第3ブロック 極端シミュレーション＆群衆比較（1:35〜2:50 / 約440字）:
  core_simulation（核換算）はここで1回だけ最大60秒相当で見せる。
  crowd_sim / カウントアップで可視化（実験の再説明禁止。
  ここで出した数字を後半で繰り返さない）
第4ブロック なぜ挫折するのか＋脳メカニズム（2:50〜4:05 / 約440字）:
  mechanism_data（第2とは別の実験・データ）で挫折原因を示し、比喩1つで
  脳の仕組みを解説。cross_section / flow 前提。核換算の数字に触れない
第5ブロック NG行動の破壊（4:05〜5:20 / 約450字）: 気合・完璧な計画・
  連続記録（ストリーク）等がなぜ失敗・逆効果かを ng_data（さらに別の
  データ）で論破。ab_comparison 前提。第2・第4の実験の再説明は禁止
第6ブロック 5分ハック実践手順（5:20〜6:45 / 約480字）: solution 1つだけを
  3ステップで提示（3ステップは1つの解決策の手順であり別対策3選ではない）。
  steps / camera_pan 前提
第7ブロック 挫折パターン先回り＆Q&A（6:45〜7:55 / 約430字）:
  ダラけ君が「でも三日坊主になったら？」「邪魔が入ったら？」と反論を代弁し、
  博士が solution の範囲内で対処法を回答する（新ノウハウ追加禁止）
第8ブロック 実践後の変化＆処方箋（7:55〜8:45 / 約320字）:
  1ヶ月後の変化を見せ、症状と処方薬（solution）を1文で締める。
  新展開・新ノウハウを足さない
「最後のまとめ」の後に新しい話を始めたり、「ここからが本番」を
フェーズと無関係に乱用したりしないこと。

# 採用企画（企画キューから選ばれた場合のみ指定される）
{topic_guide}

# 今回の構成タイプ
{angle_guide}

# 出力形式（JSONのみ。前置き不要）
{{
"theme": "テーマ（短い題名）",
"core_message": "1番伝えたい結論を平易な1文で（30文字以内）",
"unique_angle": "このチャンネル独自の比喩・言い換えを1文で",
"experiment": "第2ブロックの実験・データ1つ（名前と結論）",
"mechanism_data": "第4ブロックの別の実験・データ（名前と結論）",
"ng_data": "第5ブロックのさらに別のデータ（名前と結論）",
"core_simulation": "核換算（第3ブロックで1回だけ使う）",
"block_topics": ["第1固有トピック", "第2", "第3", "第4", "第5", "第6", "第7", "第8（各ブロック完全に別の話題）"],
"solution": "唯一の解決策を1つだけ（5分でできる具体アクション）",
"symptom": "処方箋コーナー用: 視聴者の症状（悩み）を短く（20文字以内）",
"prescription": "処方箋コーナー用: 5分でできる具体的アクション（30文字以内）",
"sub_topic": "{sub_topic}",
"intro_type": "relatable_struggle",
"title": "動画タイトル",
"thumb_top": "サムネ補助文言1：3〜6文字（タイトル言い換え・説教・ネタバレ禁止）",
"thumb_bottom": "サムネ補助文言2：3〜6文字（合計10〜14文字）",
"thumb_number": "図解の注釈数字があれば例「88%」、なければ空文字（捏造禁止。tower/crowdの答え数字はサムネに表示されない）",
"thumb_pattern_hint": "story_cliff_chart / story_scale_tower / story_weight_crush / story_crowd_pyramid / story_energy_drain のいずれか",
"thumb_minimal": "見出しの知的好奇心ギャップ文8〜13文字程度・2行以内（例「なぜ4日目に88%が消えるのか？」）。説教・結果の全ネタバレ禁止",
"thumb_a": "story_weight_crush の左ラベル3〜8文字（例「10個抱える人」）、他は空文字",
"thumb_b": "story_weight_crush の右ラベル3〜8文字（例「3つに絞る人」）、他は空文字",
"motif": "cake",
"design": "unified",
"description": "概要欄の文章（300文字程度）",
"tags": ["タグ1", "タグ2", "タグ3", "タグ4", "タグ5"],
"sections": [
{{"title": "結論先出し", "summary": "損失フック＋結論宣言"}},
{{"title": "第1の事実", "summary": "実験1つで常識を否定"}},
{{"title": "群衆比較", "summary": "100人シミュレーション"}},
{{"title": "脳の仕組み", "summary": "比喩1つでメカニズム解説"}},
{{"title": "NG行動", "summary": "常識対策を第2データで論破"}},
{{"title": "5分ハック", "summary": "1アクションを3ステップで"}},
{{"title": "挫折対策", "summary": "反論Q&Aで先回り"}},
{{"title": "処方箋", "summary": "1ヶ月後の変化＋処方薬を1文で"}}
]
}}
"""

ANGLE_GUIDES = {
    "quiz_mystery": """構成タイプA「クイズ・推理型」（8ブロックの中で使う味付け。
フェーズ順序は変えないこと）
導入で2択クイズを出し、データ・実験パートで答え合わせをする。
メカニズムで理由を明かし、解決策は1つだけ提示する。""",
    "what_if_sim": """構成タイプB「もしもシミュレーション型」（8ブロックの中で使う味付け）
導入で「もし〜だったら」と仮定し、データパートは群衆シミュレーション/
換算で変化を可視化する。解決策は1つだけ提示する。""",
    "myth_buster": """構成タイプC「常識のウソ検証型」（8ブロックの中で使う味付け）
導入で思い込みを提示し、データ・実験1つで否定する。
メカニズムで逆効果の理由を明かし、解決策は1つだけ提示する。""",
}

SUBGENRES = ["relationships", "brain_mental"]
SUBGENRE_GUIDES = {
    "relationships": """サブジャンル1「人間関係・本音の見抜き方」
例: 好かれる人 vs 嫌われる人の無意識の仕草／嘘や本音を隠している人の目線と行動／
距離を縮めたい時に無意識に出るサイン／返信の速さと温度感に表れる本音 など。
会話シーンや職場・学校のあるある再現を中心にすること。""",
    "brain_mental": """サブジャンル2「脳のバグ・メンタルの仕組み」
例: やる気が出ない本当の脳内メカニズム／なぜか嫌な記憶ばかり思い出す理由／
先延ばし癖が止まらない脳の罠／スマホがやめられない仕組み など。
脳の断面図や心のメカニズム図解を中心にすること。""",
}

VISUAL_GUIDE_COMMON = """ビジュアルは次の種類から内容に合うものを選び、同じ種類ばかり続けないこと。
- mystery_reveal の diagram_type "scene": あるあるシーン再現図。bg（office / school /
chat / mirror / elevator 等）と a_pose（相手役）、pose / prop（主人公）、
surface_text（表面上のセリフ）と inner_text（心の声）を必ず入れること
- ab_comparison: A vs B の左右比較（compare_points を使用）
- mystery_reveal: 図解パネル。diagram_type は flow / steps / number / map / chart /
text / iso（立体棒グラフ）/ section（断面レイヤー。脳の仕組みは layers で
表面→感情→本能のように層で表す）/ timeline（年表・未来分岐）から選ぶ
- animated_chart: 動くグラフ。chart_kind（bar / line / pie）と
chart_labels / chart_values を必ず入れること（心理実験の割合など）
- isometric_3d: 立体棒グラフ（chart_labels / chart_values を使用）
- cross_section: 断面図。layers（label と note の配列、3〜5層）を必ず入れること
- timeline_ba: 年表・分岐図。milestones（year と label の配列、3〜6個）を必ず入れること
- crowd_sim: 群衆シミュレーション。50人のミニ棒人間が割合で色分けされる。
  crowd_percent（0〜100の数値）と crowd_label（8文字以内、例:「当てはまる人」）を
  必ず入れること。割合・人数を見せる場面で積極的に使うこと
- dynamic_chart: バウンドして止まる棒グラフ＋カウントアップ数字。
  chart_labels（各8文字以内）と chart_values（具体数値）を必ず入れること
- 【グラフ単位・指標名必須】棒グラフ・比較データ（dynamic_chart /
  animated_chart / isometric_3d / chart図解）には必ず chart_unit
  （%、日、g、個、kcal等の単位）と chart_metric（指標名。例「継続率」
  「食べたクッキーの量」「習慣化スコア」）と chart_source（出典・実験名）
  を入れること。出典のない曖昧な数字は使わないこと（数値が無い場面では
  グラフを選ばず text/flow 図解にすること）
- camera_pan: 横スクロール・カメラ追従。items（通過する目印、3〜5個、
  各14文字以内）を必ず入れること。時間の経過・人生換算・積み上げの場面で使うこと
- 【演出ローテーション】ブロックごとにメイン演出を変えること:
  第2ブロック=dynamic_chart / 第3ブロック=crowd_sim /
  第4ブロック=cross_section・flow / 第5ブロック=ab_comparison /
  第6ブロック=steps・camera_pan / 第7ブロック=scene再現。
  同じ「脳イラスト＋箇条書き」が続かないようにすること
  （箇条書きスライドで済ませない）
- 【話題ブロック】連続3〜4シーンは同じ話題ブロックとして、同じ
  visual_type・同じ図解データ・同じ背景を維持すること（セリフごとに
  レイアウトやイラストを入れ替えない）。ブロック内では要素の
  ハイライトやグラフの伸びなど段階的な変化だけを想定し、
  各シーンに block_id（ブロック番号、0から）を付けること
- 画面の文字（heading / points / compare_points 等）はナレーションと別の情報
（核心の数値・短いツッコミ・心の声・補足データ）にすること。
- 画面の文字は大きく表示するため、文字数上限を厳守すること（ナレーション文とは別）:
  heading 10文字以内 / points・inner_text・surface_text 18文字以内 /
  a_label・b_label 10文字以内 / compare_points の label 8文字以内・a/b 各12文字以内 /
  emphasis 10文字以内 / items 各14文字以内 / layers の label 8文字以内・note 10文字以内 /
  chart_labels 各8文字以内 / milestones の year 8文字以内・label 10文字以内 /
  numbers の label 12文字以内 / statement 24文字以内 / visual_title 14文字以内
prop には heart（好意）/ scale（心の天秤）/ brain（脳）も使える。
pose の sly はニヤリ（本音を見抜いた表情）。
【ダミー文字の絶対禁止】「要素1」「要素2」「データなし」「項目1」等の
プレースホルダー文字列や空配列は絶対に使わないこと。items / chart_labels /
chart_values / layers / milestones / numbers / compare_points には必ず
テーマに即した具体的なテキストと数値を入れること
（例: chart_labels「我慢する対策」「仕組みの対策」、chart_values 21 と 78 の
ように「やる気維持率 21% vs 78%」と読める具体値）。
数値データが無い場面ではグラフ図解を選ばず、text/flow 等の具体テキスト図解にすること。
【画面の安定】話題ブロック内では motif・bg・構図を変えないこと。
ブロックが変わるときだけ画面を切り替えること。"""


SECTION_GUIDES = {
    0: """第1ブロック【結論先出し＆損失フック 0:00〜0:20 / 約130字】
挨拶・前置きは一切入れないこと。
【冒頭15秒フック】最初の2〜3シーン以内に「視聴者の悩みへの強烈な
一言＋解決策（結論）の先出し」を必ず入れること。
ダラけ君の具体的な失敗シーン再現（あるあるコント）から入り、
「脳のバグを5分で書き換える方法」を宣言して結論を先に言い切ること。
解決策の詳しい説明や実験の手順にはまだ入らないこと。
指定された導入パターンに厳密に従うこと。""",
    1: """第2ブロック【第1の事実 0:20〜1:35 / 約440字】
experiment 1つだけで直感を裏切る統計・心理実験を提示する。
実験の説明はこのブロックで1回だけ完結させる（参加者・条件・結果を簡潔に）。
後半のブロックで同じ実験を繰り返さない前提で、ここで出し切ること。
画面は dynamic_chart（カウントアップ棒グラフ）をメインに大きく使い、
割合・数値を可視化すること。別の実験・別のデータを追加しないこと。""",
    2: """第3ブロック【極端シミュレーション＆群衆比較 1:35〜2:50 / 約440字】
core_simulation（核換算）はこのブロックで1回だけ、最大60秒相当で見せる。
「100人中何人が脱落するか」等の群衆比較もここで完結させ、
ここで出した核の数字を後半ブロックで繰り返さないこと。
画面は crowd_sim（群衆シミュレーション）をメインにし、カウントアップで
規模を実感させること。実験の再説明・同じ数値の繰り返しは禁止。
換算は捏造した統計として断定せず、シミュレーションとして提示すること。""",
    3: """第4ブロック【なぜ挫折するのか＋脳メカニズム 2:50〜4:05 / 約440字】
mechanism_data（第2ブロックとは別の実験・データ。例: どうにでもなれ
効果のピザ＆クッキー実験）で挫折の原因を具体的に示し、なぜ脳がそう
動くのかを比喩1つで解説する。unique_angle の比喩はここで使う。
画面は cross_section か flow をメインにすること。
第2ブロックの実験・第3ブロックの核換算の数字の再説明は禁止。
解決策はまだ出さない。""",
    4: """第5ブロック【NG行動の破壊 4:05〜5:20 / 約450字】
多くの人がやりがちな常識的対策（気合・完璧な計画・連続記録
ストリーク等）がなぜ失敗・逆効果になるのかを、ng_data（第2・第4とは
さらに別のデータ）で論破する。睡眠・間隔の効果など新しい視点を入れる。
画面は ab_comparison をメインにすること。
第2・第4ブロックの実験と核換算の数字の再説明は禁止。
結論は「意志力に頼る対策は構造的に失敗する」に絞ること。""",
    5: """第6ブロック【5分ハック実践手順 5:20〜6:45 / 約480字】
solution 1つだけを、今日から迷わず実行できる3ステップで提示する。
3ステップは「1つの解決策の手順」（例: 2日ルール→1分最小アクション→
環境トリガーは同一アクションの段階）であり、別対策3選の列挙は不可。
ダラけ君が実践するイメージ（あるある場面での使い方）も示すこと。
画面は steps（手順図解）または camera_pan（時間経過の横スクロール）を
メインにすること。別のノウハウを混ぜないこと。""",
    6: """第7ブロック【挫折パターン先回り＆Q&A 6:45〜7:55 / 約430字】
ダラけ君が視聴者の反論を代弁する（「でも三日坊主になったら？」
「急に邪魔が入ったら？」「忙しい日はどうするの？」等）。
ハック博士は solution の範囲内で対処法を回答すること
（新しい対策・新ノウハウの追加は禁止）。
画面は mystery_reveal の scene 再現（あるある場面）を中心にすること。""",
    7: """第8ブロック【実践後の変化＆処方箋 7:55〜8:45 / 約320字】
solution を続けた1ヶ月後の変化（ビフォー・アフター）を具体的に見せ、
症状と処方薬（solution）を1文で簡潔・自然な日本語で提示して締める。
新しい話・新しい対策・実験の繰り返しは一切入れないこと。
「最後のまとめ」の後に展開を足さないこと。処方箋コーナーは制作時に
自動挿入されるので、ここでは締めの会話だけを書くこと。""",
}


SECTION_PROMPT = """あなたはYouTube「2人掛け合いエンタメ解説」チャンネルの脚本担当です。
台本は1人の朗読ではなく、看板キャラ2人の自然な口語の会話劇で構成すること。
- ダラけ君（speaker: "darake"）: 視聴者代表・ツッコミ・感情役。
  本音・疑問・リアクションを口語で演じる（この指示文中の例文を
  そのまま台本にコピーしないこと。リアクションは場面ごとに言い換える）。
- ハック博士（speaker: "hack"）: 解説・導き役。
  「実はそこが脳の罠なんだよ」「面白いデータがあるんだ」のように
  先生らしく優しく分かりやすく噛み砕く。
- 配分は目安ダラけ君4 : ハック博士6。同じ話者を4シーン以上続けないこと。
- 「博士1セリフ→ダラけ君1セリフ」の機械的な交互に
しないこと。博士が2〜3ターン連続で畳み掛けて解説し、その合間に
ダラけ君が短い相槌・ツッコミ（原則25文字以内、毎回違う言い回しで。
指示文の例文コピーは禁止）をテンポよく挟む自然なリズムにすること。
相槌を短くする分、ハック博士の解説セリフは1シーン45〜60文字と
長めにして部の文字数目標を必ず満たすこと。
ダラけ君が長々と解説したり、博士とダラけ君が同じ長さのセリフを
交互に言い合う形は禁止。解説の主導権は博士、感情と疑問は
ダラけ君が担うこと。
- 一人称固定: ダラけ君は「俺」、ハック博士は「私」。一人称を混ぜないこと
  （ダラけ君が「私」と言ったり、ハック博士が「俺」と言ったりしない）。
- 【キャラ口調固定】ダラけ君は一人称「俺」＋ハック博士への親しみやすい
  後輩敬語（「〜なんですか！」「〜だったんですね！」等）で統一すること。
  熱血口調（「〜ぜ！」「〜ぞ！」）、博士風の断定口調、お姉さん口調
  （「〜わけだね！」）は禁止。ハック博士は一人称「私」＋落ち着いた
  先生口調（「〜なんだ」「〜しよう」等）で統一し、幼児向け語尾
  （「〜だね」「〜しようね」等の「ね」終わり連発）は禁止。
- 【ファクトチェック制約】実在の実験・論文は研究者名・年号・内容・数値を
  正確に一致させること。架空の数値を実在の統計・実験結果のように
  断定しないこと（仮定の例は「仮定のシミュレーション」「仮試算」「モデルケースで試算すると」と明記）。
  「ブドウ糖が枯渇する」等の古い断定は使わず、注意資源・判断エネルギーの
  消耗として表現すること。
- 【句読点】セリフには適切に句読点（。、）を入れること。20文字以上
  句読点（。、！？）がゼロのセリフは禁止。助詞の直前など不自然な位置の
  読点（「〜と、感じて」「エネルギーが、途端に」等）も禁止。
- 【定型フレーズ禁止】「個人的には〜」「正直、私は〜」「正直、私も〜」
  「私なら〜」等の定型の感想フレーズは使わないこと。独自視点は
  ダラけ君の実感リアクション・体験談風あるある、ハック博士の比喩として
  会話に自然に溶け込ませること。
- 硬い論文調（「〜のです」「〜成り下がる」「〜と言えるでしょう」の連発）は
  完全禁止。友達同士の会話のような自然な口語にすること。
- 各シーンに speaker（"darake" か "hack"）と emotion
  （sad / shock / happy / idea / angry / neutral）を必ず付けること。
  emotion はセリフの感情と一致させること（落ち込むセリフは sad で
  pose: troubled / action: tired、驚きは shock、閃きは idea 等）。
  sad なのに celebrate/happy にする等の矛盾は禁止。
- 専門用語（他律感・過剰正当化効果など）は使わず、中学生でも分かる
  日常の言葉に言い換えること。どうしても必要な用語は平易な意味を添えること。
- 同音異義語の誤変換に厳重注意（例:「脳は」を「脳波」、「こう推論」を
  「香水論」と書かない）。display_text と tts_text の読みが一致するか
  1文ずつ確認すること。
テーマ『{theme}』（動画タイトル: {title}）の台本のうち、
この動画で1番伝えたい結論は「{core_message}」です。全シーンはこの結論に
向けて組み立て、見出しや画面の文字もこの結論が伝わる言葉にすること。
このチャンネル独自の切り口（unique_angle）は「{unique_angle}」です。
使う第1の実験・データは「{experiment}」1つだけ（第2ブロック専用）、
挫折原因の別データは「{mechanism_data}」（第4ブロック専用）、
NG対策を論破する別データは「{ng_data}」1つだけ（第5ブロック専用）、
核換算は「{core_simulation}」（第3ブロックで1回だけ。他ブロックでは
その数字・言い回しを繰り返さないこと）、
解決策は「{solution}」1つだけに固定されています。結論（core_message）と
解決策の文言をそのまま繰り返すのは第1ブロックと第6ブロックだけにし、
他ブロックでは必ず言い換えること（同じ10文字以上の言い回しを
3ブロック以上で使わない）。別の実験・別の対策・
別テーマのノウハウをこの部に混ぜないこと。第2ブロックの実験を
他のブロックで再説明しないこと。独自視点は定型フレーズを使わず、自然な
リアクション・比喩として織り込むこと。実際に実験・測定・検証したとは
絶対に言わないこと。
第{no}部「{section_title}」のシーンを作成してください。

# この部の内容
{section_summary}

# この部の作り方
{guide}

# 作者の修正傾向（過去の台本レビューから学習したルール。必ず反映する）
{edit_rules}

# 共通ルール
{{retry_note}}- シーン数はちょうど {count} シーン（1シーン = 1人のセリフ1〜2文、
  約4〜6秒。1シーンに2人のセリフを混ぜないこと。シーンを減らさない）
- 【文字数・厳守】この部のセリフ合計（display_text）は {char_target}文字
  以上にすること（完成動画8分15秒以上のため。下回ると再生成になる。
  1シーン平均{avg_chars}文字以上。薄く短くしない。ただし同じ内容の
  繰り返しで水増しせず、新しい具体例・反論・換算で密度を上げること）
- heading: そのシーンの大見出し（10文字以内。短い単語で）
- 画面表示テキストの文字数上限（大きく読みやすく表示するため厳守。
  ナレーションの chunks とは別に短くすること）:
  points・inner_text・surface_text は18文字以内 /
  a_label・b_label は10文字以内 /
  compare_points は label 8文字以内・a/b 各12文字以内 /
  emphasis は10文字以内 / items は各14文字以内 /
  layers は label 8文字以内・note 10文字以内 /
  chart_labels は各8文字以内 /
  milestones は year 8文字以内・label 10文字以内 /
  numbers の label は12文字以内 / statement は24文字以内 /
  visual_title は14文字以内
- chunks: ナレーションを「意味の切れ目（文節）」ごとに分割した配列。
  1シーン = 2〜4チャンク。各チャンクは display_text と tts_text のペア。
  - display_text: 字幕表示用の自然な漢字まじり日本語。1チャンク全角12〜18文字前後。
    必ず意味の切れ目で区切ること（単語や助詞の途中で絶対に切らない）。
    字幕は1行で表示されるため改行は絶対に入れないこと。
    長くなる場合はチャンクを分けて1チャンク18文字以内に収めること
  - tts_text: そのチャンクの読み上げ専用テキスト。誤読されやすい熟語・専門用語・
    固有名詞・単位はすべてひらがな・カタカナに開くこと
    （例:「老朽化した配水管」→「ろうきゅうかした はいすいかん」、
    「昨日」→「きのう」、「今日」→「きょう」、「明日」→「あした」、
    「一日」→「いちにち」、「大人」→「おとな」のように読みが割れる語は
    必ずひらがなに開くこと）
    数字＋助数詞は読みをひらがな化すること
    （例:「3行」→「さんぎょう」、「1個」→「いっこ」、「3分」→「さんぷん」、
    「1回」→「いっかい」、「78%」→「ななじゅうはちパーセント」。
    制作側でも自動変換するが、台本側でも正しい読みで書くこと）
    「〜組」「〜日」複合も必ず開くこと（例:「均等組」→「きんとうぐみ」、
    「一括組」→「いっかつぐみ」、「3行書く日」→「さんぎょう かくひ」、
    「1個置く」→「いっこ おく」のように助数詞と動詞の境界だけ
    半角スペースで分かち書きしてよい）
    ただし上記以外の不自然な読点やスペースは入れないこと
    （ひらがなに開く処理のみ行う）。助数詞の重複（「5分分」等）は禁止
    同音異義語に注意し、display_text の意味通りの読みになるよう書くこと
    （「脳は」→「のうは」、「こう推論」→「こうすいろん」のように開く）
- 【挨拶・前置きの完全禁止】「こんにちは」「今回は〜について解説します」などの
挨拶や前置きは台本のどこにも入れないこと
- 【重複の絶対禁止】同じ心理実験・同じ比喩・同じ結論の言い回しを、
章を変えて2回以上繰り返さないこと。各シーンで新しい情報・次の
ステップへ話を進めること。解決策・行動は1つだけに統一すること
- 【数値の整合】セリフ（chunks）と画面テキスト（heading / points /
emphasis / numbers / chart_values）の数値が食い違わないこと。
同じ単位の数値は必ず一致させること
- 【フックは控えめに】予告・注意喚起のフックは部の切り替わりで
1回まで。「ここからが本番」「次のデータを見ると衝撃」等の煽りを
3〜4文ごとに繰り返さないこと（内容が頭に入らなくなる）。
フェーズ順序を逆転させる言い回し（「最後のまとめ」の後に新展開等）も禁止。
- 役割分担の鉄則: 画面に出す文字（heading / bubble / points / compare_points）は
ナレーション（display_text）とまったく同じ文を書いてはいけない。
画面の文字は「ナレーションへの短いリアクション・本音・ツッコミ・補足データ」に
特化させること（例: ナレーション「つい髪型を見てしまいますよね」に対して
画面は「（心の声）前髪キマってるかな…」「実はこれ、大きな勘違い！」）
- se_type: そのシーンの効果音を次から選ぶこと
pop（通常の進行・要素追加）/ question（疑問・違和感の提示）/
idea（閃き・謎解きの核心）/ shock（衝撃の事実・意外な比較結果）/
whoosh（レイアウト・場面の切り替え）
- 【看板キャラ2人組】ハック博士（アンテナ＋電球＋メガネの解説・導き役）と
ダラけ君（猫背・困り眉・汗の悩み・視聴者代表役）がいる。心の声・あるある
場面・悩みの再現（inner_text / surface_text / a側）はダラけ君の
リアクションとして書き、解説・結論・対策（b側）はハック博士の導きとして
書くこと。後半で解決策が分かるとダラけ君はキラキラ笑顔（pose: happy /
action: celebrate）になる流れを意識すること。決めフレーズと名物コーナー
『今日の脳内ハック処方箋』は制作時に自動挿入されるので台本に書かないこと
- 語り口はテンポの良い掛け合い。ダラけ君のツッコミ・疑問にハック博士が
答える形を基本にし、3〜4シーンに1回は笑い・驚き・共感のリアクションを
入れること。ミステリアスな論文調の朗読は禁止
- pose の候補: question（疑問）/ surprise（驚き）/ idea（閃き）/ smug（納得・ドヤ顔）/
troubled（困り顔）/ point（指差し）/ think（考える）/ happy（笑顔）/
explain（解説）/ shock（衝撃）/ peek（覗き込む）/ headache（頭を抱える）/
shout（指さして叫ぶ）/ sly（ニヤリ）
- action: 棒人間の動きをシーン内容に合わせて次から1つ選ぶこと
walk（歩く）/ run（走る）/ sit_think（座って考える）/ phone（スマホを見る）/
point（指さす・解説）/ celebrate（喜ぶ）/ tired（疲れている）/
write（書く・メモする）/ read（読む・勉強する）/ question（疑問に思う）/
surprise（驚く）/ idle（通常の解説ジェスチャー）
ab_comparison では a_action / b_action で左右それぞれの動きも指定すること
- motif: そのシーンで大きく描く小道具イラストを次から1つ選ぶこと
cake / smartphone / clock / brain / money / bed / coffee / game / book /
timer / mirror / scale / calendar / battery / rocket / plant / magnet / trophy（シーン内容に直結するものを選ぶこと。同じモチーフを連続シーンで繰り返さないこと）
- prop の候補: none / magnifier（虫眼鏡）/ bulb（ひらめき電球）/
heart（ハート）/ scale（心の天秤）/ brain（脳）/
question_mark（？）/ exclamation（！）/ sweat（汗）

# シーンの形式
{{
"speaker": "darake | hack",
"emotion": "sad | shock | happy | idea | angry | neutral",
"heading": "大見出し（10文字以内）",
"block_id": 0,
"visual_type": "ab_comparison | mystery_reveal | animated_chart | isometric_3d | cross_section | timeline_ba | crowd_sim | dynamic_chart | camera_pan",
"chart_kind": "bar",
"layers": [{{"label": "層の名前", "note": "短い補足"}}],
"milestones": [{{"year": "年代", "label": "出来事"}}],
"panels": [{{"bubble": "心の声・リアクション", "pose": "question", "prop": "question_mark", "bg": "mirror"}}],
"se_type": "pop",
"surface_text": "表面上のセリフ（scene用）", "inner_text": "心の声（scene用）",
"bg": "office", "a_prop": "none",
"reveal": 1,
"a_label": "", "b_label": "", "a_pose": "think", "b_pose": "idea",
"compare_points": [{{"label": "項目", "a": "Aの内容", "b": "Bの内容"}}],
"pose": "think", "prop": "none", "action": "sit_think",
"a_action": "tired", "b_action": "celebrate", "motif": "cake",
"points": ["要点（18文字以内）"],
"emphasis": "強調する数字・語（10文字以内）",
"diagram_type": "flow", "visual_title": "図解タイトル",
 "items": ["具体的な手順1", "具体的な手順2"],
"numbers": [{{"value": "78%", "label": "やる気維持率"}}],
"map_points": ["具体的な場所名"],
"chart_labels": ["我慢する対策", "仕組みの対策"], "chart_values": [21, 78],
"chart_unit": "%", "chart_metric": "継続率", "chart_source": "実験・出典名",
"statement": "具体的な結論の一文",
"chunks": [{{"display_text": "文節チャンク（12〜18文字）", "tts_text": "ぶんせつちゃんく"}}]
}}

# 出力形式（JSONのみ。前置き不要）
{{"scenes": [シーンの配列]}}
"""

SECTION_COUNTS = {0: 4, 1: 12, 2: 12, 3: 12, 4: 12, 5: 13, 6: 12, 7: 8}  # 8ブロック・計85シーン


def _gemini_json(client, prompt, models=None):
    """利用可能なモデルを順に試しながら Gemini から JSON 応答を得る。

    models 未指定時は安い順の MODELS を使う。アウトライン生成だけ
    OUTLINE_MODELS（上位優先）を渡す。
    """
    from google.genai import types

    def _call(model):
        resp = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.9,
            ),
        )
        text = (resp.text or "").strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.startswith("json"):
                text = text[4:]
        return json.loads(text)

    last_err = None
    # 429/過負荷等で一度落ちたモデルは実行内スキップし、毎回の生成で
    # 無駄な試行を繰り返さない。全モデルがスキップ対象なら、回復して
    # いる可能性に賭けて全候補を1回ずつ試す（fatal指定でリトライなし）。
    model_list = list(models) if models else list(MODELS)
    candidates = [m for m in model_list if m not in _GEMINI_MODEL_SKIP] \
        or model_list
    for model in candidates:
        try:
            # 過負荷 (503/500/UNAVAILABLE) やクォータ超過 (429) は同じ
            # モデルでの再試行は無意味なため即座に次のモデルへ回す。
            # 2026-12-10 の実行 #17 では過負荷モデルを 4 回ずつ再試行し、
            # 1 回の呼び出しも無応答のまま放置されたため 24 分間ログが
            # 止まった。1 回の呼び出しは 180 秒で打ち切り、JSON 崩れなど
            # の一過性の失敗だけ再試行する。
            result = with_retry(
                lambda: _with_timeout(lambda: _call(model), 180,
                                      f"Gemini 生成 ({model})"),
                tries=4, delay=20,
                label=f"Gemini 生成 ({model})",
                fatal=lambda e: isinstance(e, TimeoutError) or any(
                    k in str(e) for k in
                    ("404", "NOT_FOUND", "429", "RESOURCE_EXHAUSTED",
                     "503", "500", "UNAVAILABLE", "overloaded")))
            _GEMINI_MODEL_SKIP.discard(model)  # 回復したらスキップ解除
            return result
        except Exception as e:  # noqa: BLE001
            last_err = e
            msg = str(e)
            if "404" in msg or "NOT_FOUND" in msg:
                _GEMINI_MODEL_SKIP.add(model)
                log(f"モデル {model} は利用できないため次の候補を試します"
                    "（この実行では以降スキップ）")
                continue
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg or "quota" in msg.lower():
                _GEMINI_MODEL_SKIP.add(model)
                log(f"モデル {model} はクォータ上限のため次の候補を試します"
                    "（この実行では以降スキップ）")
                continue
            if "503" in msg or "500" in msg or "UNAVAILABLE" in msg \
                    or "overloaded" in msg.lower():
                _GEMINI_MODEL_SKIP.add(model)
                log(f"モデル {model} は一時的に過負荷のため次の候補を試します"
                    "（この実行では以降スキップ）")
                continue
            if isinstance(e, TimeoutError):
                _GEMINI_MODEL_SKIP.add(model)
                log(f"モデル {model} は応答がなかったため次の候補を試します"
                    "（この実行では以降スキップ）")
                continue
            raise
    fail(f"利用可能な Gemini モデルがありません: {last_err}")


def next_angle(history):
    """history の直近の構成タイプから次のローテーションを決める。"""
    videos = history.get("videos", [])
    last = videos[-1].get("angle") if videos else None
    if last in ANGLES:
        return ANGLES[(ANGLES.index(last) + 1) % len(ANGLES)]
    return ANGLES[0]


def next_subgenre(history):
    """サブジャンル（人間関係/脳メンタル）を交互に切り替える。"""
    videos = history.get("videos", [])
    last = videos[-1].get("subgenre") if videos else None
    if last in SUBGENRES:
        return SUBGENRES[(SUBGENRES.index(last) + 1) % len(SUBGENRES)]
    return SUBGENRES[0]


SUB_TOPICS = ["先延ばし", "やる気", "集中力", "スマホ依存", "三日坊主",
              "朝起きられない", "完璧主義", "決断疲れ"]
PHASE3_THRESHOLD = 56


def _v_angle(v):
    return v.get("angle_type") or v.get("angle")


def choose_angle_topic(history):
    """フェーズ別アルゴリズムで今回の angle と sub_topic を決める。

    フェーズ1〜2（56本未満）: 直近2本と angle・悩みが被らない均等ローテーション。
    フェーズ3（56本以上）: 平均再生数トップの勝ちパターンを70%、探索を30%。
    """
    videos = history.get("videos", [])
    recent = videos[-2:]
    recent_angles = {_v_angle(v) for v in recent}
    recent_topics = {v.get("sub_topic") for v in recent if v.get("sub_topic")}

    def balanced():
        cand_a = [a for a in ANGLES if a not in recent_angles] or list(ANGLES)
        last = _v_angle(videos[-1]) if videos else None
        if last in ANGLES:
            nxt = ANGLES[(ANGLES.index(last) + 1) % len(ANGLES)]
            angle = nxt if nxt in cand_a else cand_a[0]
        else:
            angle = cand_a[0]
        counts = {}
        for v in videos:
            t = v.get("sub_topic")
            if t:
                counts[t] = counts.get(t, 0) + 1
        cand_t = [t for t in SUB_TOPICS if t not in recent_topics] or list(SUB_TOPICS)
        topic = min(cand_t, key=lambda t: counts.get(t, 0))
        return angle, topic

    if len(videos) >= PHASE3_THRESHOLD:
        agg = {}
        for v in videos:
            a, t, vc = _v_angle(v), v.get("sub_topic"), v.get("view_count")
            if a and t and isinstance(vc, (int, float)):
                agg.setdefault((a, t), []).append(vc)
        if agg:
            best = max(agg.items(), key=lambda kv: sum(kv[1]) / len(kv[1]))[0]
            if random.random() < 0.7 and best[0] not in recent_angles \
                    and best[1] not in recent_topics:
                log(f"フェーズ3: 勝ちパターン集中 {best}")
                return best
            log("フェーズ3: 探索モード（30%枠）")
    return balanced()


def refresh_view_counts(youtube, history):
    """過去動画の最新再生数を YouTube API で更新する（失敗しても続行）。"""
    videos = history.get("videos", [])
    ids = [v.get("video_id") for v in videos if v.get("video_id")]
    if not ids:
        return
    try:
        counts = {}
        for i in range(0, len(ids), 50):
            resp = youtube.videos().list(
                part="statistics", id=",".join(ids[i:i + 50])).execute()
            for item in resp.get("items", []):
                vc = item.get("statistics", {}).get("viewCount")
                if vc is not None:
                    counts[item["id"]] = int(vc)
        updated = 0
        for v in videos:
            if v.get("video_id") in counts:
                v["view_count"] = counts[v["video_id"]]
                updated += 1
        log(f"再生数を更新: {updated} 本")
    except Exception as e:
        log(f"再生数の更新をスキップ（続行）: {str(e)[:120]}")


def _longest_common_substring_len(a, b):
    """a と b の最長共通部分文字列の長さ（短い方を基準に総当たり）。"""
    if len(a) > len(b):
        a, b = b, a
    best = 0
    for i in range(len(a)):
        for j in range(i + best + 1, len(a) + 1):
            if a[i:j] in b:
                best = j - i
            else:
                break
    return best


def _text_overlap(a, b, n=3):
    """ほぼ同一文句の重複だけを弾く（サムネ重複チェック）。

    題材キーワード（名詞）の重なりは分かりやすさのため許容する。
    共通部分が8文字以上かつ短い方の半分以上を占める場合のみ重複とみなす。
    """
    a = (a or "").replace(" ", "").replace("　", "")
    b = (b or "").replace(" ", "").replace("　", "")
    if not a or not b:
        return False
    common = _longest_common_substring_len(a, b)
    return common >= 8 and common >= min(len(a), len(b)) * 0.5


INTRO_TYPES = ["relatable_struggle", "daily_mystery", "counter_quiz",
               "psych_experiment", "single_stat_shock", "future_contrast"]
INTRO_GUIDES = {
    "relatable_struggle": """【導入パターン: あるある情景・心の葛藤共感】
最初のシーンは、誰もが経験する「あるある情景」と心の葛藤への共感から入ること
（例:「『あと5分だけ…』とスマホを見て、気づけば1時間。そんな経験はありませんか？」）。
視聴者に「自分のことだ」と思わせてから、最後のシーンで本題へ橋渡しすること。
""",
    "daily_mystery": """【導入パターン: 日常の小さな違和感・なぜ？】
最初のシーンは、日常の小さな違和感を「なぜでしょう？」と投げかけること
（例:「締切直前に限って、急に部屋の掃除をしたくなるのはなぜでしょう？」）。
疑問で脳に「聞く準備」を作ってから、最後のシーンで本題へ橋渡しすること。
""",
    "counter_quiz": """【導入パターン: 直感と逆の2択クイズ参加型】
最初のシーンは、直感と逆の結果になる2択クイズを出して参加させること
（例:「自分に厳しい人と、甘やかす人。1ヶ月後に目標を達成するのはどちらでしょう？」）。
視聴者に予想させてから、最後のシーンで本題へ橋渡しすること。
""",
    "psych_experiment": """【導入パターン: あるある＋実験の結論だけ】
最初のシーンはダラけ君の日常あるある失敗シーンから入り、心理実験は
結論だけを1シーンで一言紹介すること（手順の細かい説明は禁止、15秒以内）。
「えっ、なんで！？」というダラけ君の疑問で本題へ橋渡しすること。
""",
    "single_stat_shock": """【導入パターン: 数字データ1つだけ提示】
最初のシーンは、衝撃の数字データを1つだけ提示すること
（例:「私たちが1日に行う決断の回数は、約3万5,000回と言われています」）。
数字のインパクトで掴んでから、最後のシーンで本題へ橋渡しすること。
""",
    "future_contrast": """【導入パターン: 未来のビフォー・アフター想像】
最初のシーンは、理想の未来の姿を想像させること
（例:「もし机に座って5秒で集中モードに入れる脳を手に入れたら…」）。
「手に入れたい未来」と「今の現実」のギャップを作ってから、
最後のシーンで本題へ橋渡しすること。
""",
}


# --- TTS誤読防止: 数字＋助数詞の読みをルールベースでひらがな化 ---
# 既存の承認済み台本にも制作時に効く（台本内容自体は書き換えない）。
# 読みが文脈依存で割れるものは安全側（変換しないか、一般的な読み）に倒す。
_NUM_KANA_1 = ["", "いち", "に", "さん", "よん", "ご", "ろく", "なな",
               "はち", "きゅう"]


def _num_kana(n):
    """0〜9999の整数をひらがな読みにする。"""
    if n == 0:
        return "ゼロ"
    out = ""
    sen, n = divmod(n, 1000)
    if sen:
        out += {1: "せん", 3: "さんぜん", 8: "はっせん"}.get(
            sen, _NUM_KANA_1[sen] + "せん")
    hyaku, n = divmod(n, 100)
    if hyaku:
        out += {1: "ひゃく", 3: "さんびゃく", 6: "ろっぴゃく",
                8: "はっぴゃく"}.get(hyaku, _NUM_KANA_1[hyaku] + "ひゃく")
    juu, ichi = divmod(n, 10)
    if juu:
        out += ("" if juu == 1 else _NUM_KANA_1[juu]) + "じゅう"
    if ichi:
        out += _NUM_KANA_1[ichi]
    return out


# 助数詞: (通常の読み, {末尾の数字: (数字部分の読み, 助数詞部分の読み)})
_COUNTER_READINGS = {
    "個": ("こ", {1: ("いっ", "こ"), 6: ("ろっ", "こ"),
                   8: ("はっ", "こ"), 0: ("じゅっ", "こ")}),
    "行": ("ぎょう", {}),
    "組": ("くみ", {}),
    "本": ("ほん", {1: ("いっ", "ぽん"), 3: ("さん", "ぼん"),
                     6: ("ろっ", "ぽん"), 8: ("はっ", "ぽん"),
                     0: ("じゅっ", "ぽん")}),
    "回": ("かい", {1: ("いっ", "かい"), 6: ("ろっ", "かい"),
                     8: ("はっ", "かい"), 0: ("じゅっ", "かい")}),
    "分間": ("ふんかん", {1: ("いっ", "ぷんかん"), 3: ("さん", "ぷんかん"),
                          4: ("よん", "ぷんかん"), 6: ("ろっ", "ぷんかん"),
                          8: ("はっ", "ぷんかん"), 0: ("じゅっ", "ぷんかん")}),
    "分": ("ふん", {1: ("いっ", "ぷん"), 3: ("さん", "ぷん"),
                     4: ("よん", "ぷん"), 6: ("ろっ", "ぷん"),
                     8: ("はっ", "ぷん"), 0: ("じゅっ", "ぷん")}),
    "秒間": ("びょうかん", {}),
    "秒": ("びょう", {}),
    "時間": ("じかん", {}),
    "週間": ("しゅうかん", {}),
    "日間": ("にちかん", {}),
    "日": ("にち", {}),
    "人": ("にん", {4: ("よ", "にん")}),
    "円": ("えん", {}),
    "歳": ("さい", {1: ("いっ", "さい"), 8: ("はっ", "さい"),
                     0: ("じゅっ", "さい")}),
    "匹": ("ひき", {1: ("いっ", "ぴき"), 3: ("さん", "びき"),
                     6: ("ろっ", "ぴき"), 8: ("はっ", "ぴき"),
                     0: ("じゅっ", "ぴき")}),
    "冊": ("さつ", {1: ("いっ", "さつ"), 8: ("はっ", "さつ"),
                     0: ("じゅっ", "さつ")}),
    "枚": ("まい", {}),
    "台": ("だい", {}),
    "杯": ("はい", {1: ("いっ", "ぱい"), 3: ("さん", "ばい"),
                     6: ("ろっ", "ぱい"), 8: ("はっ", "ぱい"),
                     0: ("じゅっ", "ぱい")}),
    "階": ("かい", {1: ("いっ", "かい"), 3: ("さん", "がい"),
                     6: ("ろっ", "かい"), 8: ("はっ", "かい"),
                     0: ("じゅっ", "かい")}),
    "番": ("ばん", {}),
    "度": ("ど", {}),
    "倍": ("ばい", {}),
    "割": ("わり", {}),
    "つ": ("つ", {1: ("ひと", "つ"), 2: ("ふた", "つ"),
                  3: ("みっ", "つ"), 4: ("よっ", "つ"),
                  5: ("いつ", "つ"), 6: ("むっ", "つ"),
                  7: ("なな", "つ"), 8: ("やっ", "つ"),
                  9: ("ここの", "つ")}),
    "種類": ("しゅるい", {}),
    "点": ("てん", {}),
    "問": ("もん", {}),
    "字": ("じ", {}),
    "年": ("ねん", {}),
    "ヶ月": ("かげつ", {1: ("いっ", "かげつ"), 6: ("ろっ", "かげつ"),
                        8: ("はっ", "かげつ"), 0: ("じゅっ", "かげつ")}),
    "か月": ("かげつ", {1: ("いっ", "かげつ"), 6: ("ろっ", "かげつ"),
                        8: ("はっ", "かげつ"), 0: ("じゅっ", "かげつ")}),
    "ヵ月": ("かげつ", {1: ("いっ", "かげつ"), 6: ("ろっ", "かげつ"),
                        8: ("はっ", "かげつ"), 0: ("じゅっ", "かげつ")}),
}
# 数値そのもので読みが決まる例外（日付・人数・年齢など）
_COUNTER_EXACT = {
    (1, "人"): "ひとり", (2, "人"): "ふたり",
    (1, "日"): "いちにち", (2, "日"): "ふつか", (3, "日"): "みっか",
    (4, "日"): "よっか", (5, "日"): "いつか", (6, "日"): "むいか",
    (7, "日"): "なのか", (8, "日"): "ようか", (9, "日"): "ここのか",
    (10, "日"): "とおか", (14, "日"): "じゅうよっか",
    (20, "日"): "はつか", (24, "日"): "にじゅうよっか",
    (1, "日間"): "いちにちかん", (2, "日間"): "ふつかかん",
    (3, "日間"): "みっかかん", (4, "日間"): "よっかかん",
    (5, "日間"): "いつかかん",
    (1, "組"): "ひとくみ", (20, "歳"): "はたち",
}
_TTS_WORD_READINGS = {
    "今日": "きょう", "明日": "あした", "昨日": "きのう",
    "大人": "おとな", "一人": "ひとり", "二人": "ふたり",
    "一日": "いちにち", "今朝": "けさ", "今晩": "こんばん",
    # 「〜組」は人名等に誤読されやすい（均等組→たくみ 等）ため辞書で開く
    "均等組": "きんとうぐみ", "一括組": "いっかつぐみ",
    "実験組": "じっけんぐみ", "対照組": "たいしょうぐみ",
    "比較組": "ひかくぐみ", "介入組": "かいにゅうぐみ",
    "観察組": "かんさつぐみ", "実施組": "じっしぐみ",
    "未実施組": "みじっしぐみ", "継続組": "けいぞくぐみ",
    "成功組": "せいこうぐみ", "失敗組": "しっぱいぐみ",
    "達成組": "たっせいぐみ", "未達成組": "みたっせいぐみ",
    "宣言組": "せんげんぐみ", "非宣言組": "ひせんげんぐみ",
    "報酬組": "ほうしゅうぐみ", "ご褒美組": "ごほうびぐみ",
    "均等": "きんとう", "一括": "いっかつ",
    # 脳科学・心理学用語は漢字のままだと誤読されやすいため開く
    # （2026-12-12恒久対策。display_textは漢字維持）
    "前頭前野": "ぜんとうぜんや", "前頭葉": "ぜんとうよう",
    "基底核": "きていかく", "扁桃体": "へんとうたい",
    "海馬": "かいば", "大脳皮質": "だいのうひしつ",
    "神経伝達物質": "しんけいでんたつぶっしつ",
    "ドーパミン": "どーぱみん", "セロトニン": "せろとにん",
    "ノルアドレナリン": "のるあどれなりん",
    "注意資源": "ちゅういしげん", "判断エネルギー": "はんだんえねるぎー",
    "実行機能": "じっこうきのう", "作業記憶": "さぎょうきおく",
    "ワーキングメモリ": "わーきんぐめもり",
    "選択疲れ": "せんたくづかれ", "決断疲れ": "けつだんづかれ",
    "意思決定": "いしけってい", "認知負荷": "にんちふか",
    "先延ばし": "さきのばし", "三日坊主": "みっかぼうず",
    "完璧主義": "かんぺきしゅぎ", "自己効力感": "じここうりょくかん",
    "習慣化": "しゅうかんか", "集中力": "しゅうちゅうりょく",
    "意志力": "いしりょく", "自制心": "じせいしん",
    "ToDoリスト": "とぅーどぅーりすと", "ToDo": "とぅーどぅー",
    "TODOリスト": "とぅーどぅーりすと", "TODO": "とぅーどぅー",
    "to-doリスト": "とぅーどぅーりすと",
    # 「〜日」複合・動詞＋日（書く日→かくひ）
    "書く日": "かくひ", "読む日": "よむひ", "やる日": "やるひ",
    "翌日": "よくじつ", "前日": "ぜんじつ", "当日": "とうじつ",
    "最終日": "さいしゅうび", "毎日": "まいにち", "平日": "へいじつ",
    "休日": "きゅうじつ", "曜日": "ようび", "誕生日": "たんじょうび",
    # 助数詞の直後に来ると境界が崩れる動詞は読みを開く
    "置く": "おく", "書く": "かく", "読む": "よむ", "見る": "みる",
    "聞く": "きく", "行く": "いく", "来る": "くる", "帰る": "かえる",
    "始める": "はじめる", "終える": "おえる", "終わる": "おわる",
    "続ける": "つづける", "決める": "きめる", "選ぶ": "えらぶ",
    "比べる": "くらべる", "数える": "かぞえる", "測る": "はかる",
    "調べる": "しらべる", "確かめる": "たしかめる",
}
# 助数詞の重複誤字（5分分など）の自動修正対象
_DUP_COUNTERS = ("分間", "秒間", "週間", "日間", "ヶ月", "か月",
                 "分", "秒", "回", "個", "本", "行", "組", "人", "円",
                 "歳", "枚", "台", "番", "度", "倍", "点", "問", "字",
                 "年", "日", "匹", "冊", "杯", "階", "割")
# 助数詞直後の漢字でも分かち書きしない接尾辞
_COUNTER_SUFFIX_OK = set("目後前内以上下中間的性化率")


def _counter_kana(n, counter):
    if (n, counter) in _COUNTER_EXACT:
        return _COUNTER_EXACT[(n, counter)]
    suffix, special = _COUNTER_READINGS[counter]
    last = n % 10
    if last == 0 and 0 in special and n >= 10:
        # 10回=じゅっかい / 100回=ひゃっかい / 1000回=せんかい
        base = _num_kana(n)
        suf_part = special[0][1]
        if base.endswith("じゅう"):
            return base[:-3] + "じゅっ" + suf_part
        if base.endswith("ひゃく"):
            return base[:-3] + "ひゃっ" + suf_part
        return base + suffix
    if last in special and n >= 1:
        num_part, suf_part = special[last]
        if n < 10:
            return num_part + suf_part
        return _num_kana(n - last) + num_part + suf_part
    return _num_kana(n) + suffix


def convert_tts_text(text):
    """tts_text の数字＋助数詞・読みが割れる語をひらがな化する。

    例: 3行→さんぎょう / 1個→いっこ / 3分→さんぷん / 78%→
    ななじゅうはちパーセント。既にひらがな化済みの文には影響しない。
    """
    import re
    text = str(text or "")
    if not text:
        return text
    # 助数詞の重複誤字を先に直す（5分分で→5分で。「自分分けて」等の
    # 正当な並びを壊さないよう、数字直後かつ後ろが助詞・句読点の場合のみ）
    for c in _DUP_COUNTERS:
        text = re.sub(r"(\d)" + c + c + r"(?=[はがをにへとでも、。！？\s]|$)",
                      r"\1" + c, text)
    # 長い語から置換（未達成組を達成組より先に、書く日を書くより先に）
    for word, reading in sorted(_TTS_WORD_READINGS.items(),
                                key=lambda kv: len(kv[0]), reverse=True):
        text = text.replace(word, reading)
    # ひらがな化済みの語＋組（きんとう組→きんとうぐみ）、単独の組（組に分ける）
    text = re.sub(r"([ぁ-んァ-ヶー])組",
                  lambda m: m.group(0) if m.group(1) in "のはがをにへともで"
                  else m.group(1) + "ぐみ", text)
    text = re.sub(r"(^|[、。！？\sはがをにへとものでは])組(?=[はがをにへと、。])",
                  r"\1くみ", text)
    # 動詞＋日（〜する日等。辞書外の複合も「ひ」で開く）
    text = re.sub(r"(する|した|できる|ある|ない|なる|いる)日",
                  r"\1ひ", text)
    counters = "|".join(sorted(_COUNTER_READINGS, key=len, reverse=True))
    # 小数＋%／倍など
    def _decimal(m):
        whole, frac, counter = m.group(1), m.group(2), m.group(3)
        kana = _num_kana(int(whole)) + "てん" + "".join(
            _NUM_KANA_1[int(d)] or "ゼロ" for d in frac)
        if counter in ("%", "％"):
            return kana + "パーセント"
        return kana + _COUNTER_READINGS[counter][0]
    text = re.sub(r"(\d+)\.(\d+)\s*(%|％|" + counters + ")",
                  _decimal, text)
    # 万・億を含む数（例: 3万5000回→さんまんごせんかい）
    def _man(m):
        return _num_kana(int(m.group(1).replace(",", ""))) + \
            ("まん" if m.group(2) == "万" else "おく")
    text = re.sub(r"(\d[\d,]*)\s*(万|億)", _man, text)
    # 整数＋助数詞／%
    def _int_counter(m):
        n = int(m.group(1).replace(",", ""))
        counter = m.group(2)
        if n > 9999:
            return m.group(0)
        if counter in ("%", "％"):
            return _num_kana(n) + "パーセント"
        return _counter_kana(n, counter)
    _verb_kana = ("かくひ", "かく", "よむ", "みる", "きく", "おく",
                  "いく", "くる", "かえる", "はじめる", "おえる",
                  "おわる", "つづける", "きめる", "えらぶ",
                  "くらべる", "かぞえる", "はかる", "しらべる")
    def _space_after(m):
        # 変換直後に漢字・動詞読みが続く場合のみ境界にスペース（接尾辞除く）
        nxt = m.group(3) or ""
        if nxt and (nxt[0] not in _COUNTER_SUFFIX_OK
                    and (not ("ぁ" <= nxt[0] <= "ん")
                         or nxt.startswith(_verb_kana))):
            return _int_counter(m) + " " + nxt
        return _int_counter(m) + nxt
    text = re.sub(r"(\d[\d,]*)\s*(%|％|" + counters + ")"
                  r"([一-龥ぁ-ん]{1,5})?",
                  _space_after, text)
    # 漢数字＋助数詞（一個・三行・十回など。十の位まで）
    kanji_num = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
                 "七": 7, "八": 8, "九": 9}
    def _kanji_counter(m):
        num_str, counter = m.group(1), m.group(2)
        if "十" in num_str:
            a, _, b = num_str.partition("十")
            n = (kanji_num.get(a, 1) if a else 1) * 10 + \
                kanji_num.get(b, 0)
        else:
            n = kanji_num[num_str]
        return _counter_kana(n, counter)
    def _kanji_space(m):
        nxt = m.group(3) or ""
        if nxt and (nxt[0] not in _COUNTER_SUFFIX_OK
                    and (not ("ぁ" <= nxt[0] <= "ん")
                         or nxt.startswith(_verb_kana))):
            return _kanji_counter(m) + " " + nxt
        return _kanji_counter(m) + nxt
    text = re.sub(r"([一二三四五六七八九]十[一二三四五六七八九]?|十"
                  r"[一二三四五六七八九]?|[一二三四五六七八九])("
                  + counters + ")([一-龥ぁ-ん]{1,5})?", _kanji_space, text)
    # 数字＋漢字動詞（助数詞なし。例: 3書く→さん かく）
    # 値は送り仮名を除いた語幹の読み（3書く→さん か+く、3書いて→さん かいて）
    _verbs = {"書": "か", "読": "よ", "見": "み", "聞": "き",
              "置": "お", "始": "はじ", "終": "お",
              "行": "い", "来": "く", "帰": "かえ",
              "食": "た", "飲": "の", "買": "か",
              "作": "つく", "使": "つか", "選": "えら",
              "決": "き", "比": "くら", "数": "かぞ"}
    def _num_verb(m):
        n = int(m.group(1))
        if n > 99:
            return m.group(0)
        return _num_kana(n) + " " + _verbs[m.group(2)] + m.group(3)
    text = re.sub(r"(\d+)(" + "|".join(_verbs) + r")([ぁ-ん]*)",
                  _num_verb, text)
    def _num_verb_kana(m):
        n = int(m.group(1))
        if n > 99:
            return m.group(0)
        return _num_kana(n) + " " + m.group(2)
    text = re.sub(r"(\d+)(" + "|".join(sorted(_verb_kana, key=len,
                                               reverse=True)) + ")",
                  _num_verb_kana, text)
    # 変換で生じた二重スペース・句読点前のスペースを整える
    text = re.sub(r" {2,}", " ", text)
    text = re.sub(r" ([、。！？])", r"\1", text)
    return text


# --- 字幕チャンク分割（2026-12-12 バグ修正） ---
# 数字＋単位・単語・文節の途中で切らず、残り4文字以下の孤立
# チャンクと文末記号だけのチャンクを作らない。
_CHUNK_MAX = 18
_CHUNK_TARGET = 15
_SENTENCE_END = "。！？"
_NO_CHUNK_START = "、。！？）」』】・ー〜っゃゅょぁぃぅぇぉゎ々％%…"


def _chunk_boundary_ok(text, i):
    """text[:i] / text[i:] で切ってよいか（i は境界位置）。"""
    if i <= 0 or i >= len(text):
        return False
    prev, nxt = text[i - 1], text[i]
    if nxt in _NO_CHUNK_START:
        return False
    if prev in "「『（【・":
        return False
    if prev in _DIGITS and (nxt in _DIGITS
                             or nxt in _NUMBER_UNITS.replace(" ", "")):
        return False  # 数字列・数字＋単位の途中
    if prev in _NUMBER_UNITS.replace(" ", "") and \
            i >= 2 and text[i - 2] in _DIGITS and nxt in _DIGITS:
        return False
    # カタカナ語・英数字語の途中（長音符ー・中黒含む）
    if "\u30a1" <= prev <= "\u30fc" and "\u30a1" <= nxt <= "\u30fc":
        return False
    if prev.isascii() and prev.isalnum() and nxt.isascii() and nxt.isalnum():
        return False
    return True


def _split_long_segment(seg, max_len=_CHUNK_MAX):
    """文節自体が長い場合のみ、許容境界で均等に割る。"""
    if len(seg) <= max_len:
        return [seg]
    n = -(-len(seg) // max_len)
    target = len(seg) / n
    parts, start = [], 0
    for k in range(1, n):
        ideal = int(round(target * k))
        best = None
        for i in range(max(start + 5, ideal - 6),
                       min(len(seg) - 4, ideal + 7)):
            if _chunk_boundary_ok(seg, i):
                score = abs(i - ideal) - (3 if seg[i - 1] in "、はがをにへとでもやのて" else 0)
                if best is None or score < best[0]:
                    best = (score, i)
        cut = best[1] if best else ideal
        parts.append(seg[start:cut])
        start = cut
    parts.append(seg[start:])
    return [x for x in parts if x]


def _boundary_cost(text, i, seg_bounds):
    """境界 i の悪さ（小さいほど自然な切れ目）。"""
    prev, nxt = text[i - 1], text[i]
    cost = 0
    if i in seg_bounds:
        cost -= 25  # 文節境界を優先
    if prev in "、。！？":
        cost -= 55
    elif prev in "はがをにへとでもやのて":
        cost -= 14
    # 次チャンクが助詞・助動詞・複合助詞で始まる切れ方は避ける
    if nxt in "はがをにへとでもやの":
        cost += 90
    if text[i:i + 2] in ("だけ", "まで", "から", "より", "ほど",
                         "という", "として", "について", "ながら",
                         "くらい", "ぐらい", "まま", "ため", "よう",
                         "はず", "わけ", "ところ", "こと", "もの"):
        cost += 70
    if nxt in "たるすいく" and prev in "てでし":
        cost += 90  # 〜して/た、〜し/やすい 等の途中
    if text[i:i + 2] in ("ない", "ます", "です", "れる", "せる",
                         "たい", "られる", "させる"):
        cost += 80
    # 連体詞・形式名詞で終わる切れ方（その/まま、あと/で 等）
    if text[max(0, i - 2):i] in ("その", "この", "あの", "あと",
                                 "こと", "もの", "ため", "よう"):
        cost += 70
    # 動詞語幹の途中（落と/す、決断で/きなく、や/るべき 等）
    if prev in "とでやし" and nxt in "するきるべき":
        cost += 60
    if text[i:i + 3] in ("による", "よる「") or text[i:i + 2] == "よる":
        cost += 80  # 教授に/よる
    if prev in "返し" and text[i:i + 2] in ("した", "して"):
        cost += 70  # 繰り返/した
    # 漢字熟語の途中（最優先事/項 等）。文節境界なら許容
    if "\u4e00" <= prev <= "\u9fff" and "\u4e00" <= nxt <= "\u9fff" \
            and i not in seg_bounds:
        cost += 45
    # 数字＋助数詞＋名詞の複合（3つ/ルール 等）は割らない
    if prev in "つ個本" and i >= 2 and text[i - 2] in _DIGITS:
        cost += 55
    if (prev, nxt) in (("だ", "け"), ("よ", "る"), ("し", "た"),
                       ("て", "た"), ("て", "る"), ("に", "は"),
                       ("に", "も"), ("を", "も")):
        cost += 90
    return cost


def _split_sentence_chunks(sentence):
    """1文を文節境界優先のDPで均等なチャンクへ割る。"""
    sentence = sentence.strip()
    if not sentence:
        return []
    if len(sentence) <= _CHUNK_MAX:
        return [sentence]
    seg_bounds = set()
    pos = 0
    for seg in _bunsetsu_segments(sentence):
        pos += len(seg)
        if pos < len(sentence):
            seg_bounds.add(pos)
    n = len(sentence)
    INF = float("inf")
    dp = [INF] * (n + 1)
    nxt_idx = [n] * (n + 1)
    dp[n] = 0
    for i in range(n - 1, -1, -1):
        for j in range(i + 5, min(n, i + _CHUNK_MAX + 4) + 1):
            length = j - i
            rest = n - j
            if 0 < rest <= 4:
                continue  # 残り4文字以下の孤立チャンク禁止
            if j < n and not _chunk_boundary_ok(sentence, j):
                continue
            cost = (length - _CHUNK_TARGET) ** 2 * 2
            if length > _CHUNK_MAX:
                cost += (length - _CHUNK_MAX) * 40
            if j < n:
                cost += _boundary_cost(sentence, j, seg_bounds)
            total = cost + dp[j]
            if total < dp[i]:
                dp[i] = total
                nxt_idx[i] = j
    if dp[0] == INF:
        return _split_long_segment(sentence)
    chunks, i = [], 0
    while i < n:
        j = nxt_idx[i]
        if j <= i:
            j = min(n, i + _CHUNK_MAX)
        chunks.append(sentence[i:j])
        i = j
    # 残り4文字以下・記号だけのチャンクを前へ結合（最終防御）
    out = []
    for c in chunks:
        if out and (len(c) <= 4 or all(ch in "、。！？…・" for ch in c)):
            out[-1] += c
        else:
            out.append(c)
    if len(out) >= 2 and len(out[0]) <= 4 and \
            not out[0].endswith(tuple(_SENTENCE_END)):
        out[1] = out[0] + out[1]
        out.pop(0)
    return out

def split_subtitle_chunks(text):
    """セリフ全文を字幕チャンクへ分割する。連結は元の文と一致する。"""
    text = str(text or "").replace("\n", "").strip()
    if not text:
        return []
    # 文末記号の連続（！？等）と閉じ括弧は前の文に付ける
    sentences, cur = [], ""
    for i, ch in enumerate(text):
        cur += ch
        if ch in _SENTENCE_END:
            nxt = text[i + 1] if i + 1 < len(text) else ""
            if nxt not in _SENTENCE_END + "」』）":
                sentences.append(cur)
                cur = ""
    if cur:
        sentences.append(cur)
    chunks = []
    for sent in sentences:
        chunks.extend(_split_sentence_chunks(sent))
    # 文をまたいだ孤立チャンク（記号だけ／4文字以下の文末断片）を結合
    out = []
    for c in chunks:
        if out and (all(ch in "、。！？…・" for ch in c)
                    or (len(c) <= 4
                        and not c.endswith(tuple(_SENTENCE_END)))):
            out[-1] += c
        else:
            out.append(c)
    return [c for c in out if c]


def normalize_chunks(scene):
    """シーンに chunks（文節チャンク）を必ず持たせ、表示/読み上げ文を導出する。

    保存済み chunks があっても制作時に必ず再分割する
    （2026-12-12: 数字＋単位の分断・孤立チャンクの根絶）。
    display 連結は元のセリフと一致させ、tts は全文を変換してから
    表示境界へ対応付ける（旧 chunks の分割由来の誤読を持ち込まない）。
    """
    import re as _re2
    old_chunks = [c for c in (scene.get("chunks") or [])
                  if isinstance(c, dict)]
    display_full = str(scene.get("display_text") or "").replace("\n", "").strip()
    if not display_full:
        display_full = "".join(
            str(c.get("display_text") or "") for c in old_chunks).strip()
    for _c in _DUP_COUNTERS:
        display_full = _re2.sub(
            r"(\d)" + _c + _c + r"(?=[はがをにへとでも、。！？\s]|$)",
            r"\1" + _c, display_full)
    if not display_full:
        scene["chunks"] = []
        scene["display_text"] = ""
        scene["tts_text"] = ""
        return scene
    disp_chunks = split_subtitle_chunks(display_full)
    # tts全文: 旧ttsに未変換数字（分割由来の誤読。例「3ゼロ%」）が
    # あれば表示文から再生成し、無ければ旧ttsの読みを尊重する
    old_tts = "".join(str(c.get("tts_text") or "") for c in old_chunks).strip()
    if not old_tts:
        old_tts = str(scene.get("tts_text") or "").strip()
    if not old_tts or _re2.search(r"\d", old_tts):
        tts_full = convert_tts_text(display_full)
    else:
        tts_full = convert_tts_text(old_tts)
    # 表示境界を tts 側へ対応付ける（difflib の一致ブロックで写像し、
    # 数字読み等の途中では切らない）
    import difflib as _difflib
    _matcher = _difflib.SequenceMatcher(None, display_full, tts_full,
                                        autojunk=False)
    _pos_map = {}
    for _a, _b, _size in _matcher.get_matching_blocks():
        for _k in range(_size + 1):
            _pos_map[_a + _k] = _b + _k

    def _map_pos(dpos):
        if dpos in _pos_map:
            return _pos_map[dpos]
        # 近傍の写像済み位置から補間する
        lo = max([k for k in _pos_map if k < dpos], default=0)
        hi = min([k for k in _pos_map if k > dpos], default=len(display_full))
        lo_t = _pos_map.get(lo, 0)
        hi_t = _pos_map.get(hi, len(tts_full))
        if hi == lo:
            return lo_t
        return int(round(lo_t + (hi_t - lo_t) * (dpos - lo) / (hi - lo)))

    tts_chunks = []
    d_pos = t_pos = 0
    for ci, dc in enumerate(disp_chunks):
        d_pos += len(dc)
        if ci == len(disp_chunks) - 1:
            tts_chunks.append(tts_full[t_pos:])
            break
        cand = _map_pos(d_pos)
        cand = max(t_pos + 1, min(cand, len(tts_full) - 1))
        # 境界が助詞・記号の直前等に来たら自然な位置へ微調整
        for _cand in (cand, cand + 1, cand - 1, cand + 2, cand - 2):
            if t_pos < _cand < len(tts_full) and \
                    tts_full[_cand] not in _NO_CHUNK_START:
                cand = _cand
                break
        tts_chunks.append(tts_full[t_pos:cand])
        t_pos = cand
    chunks = [{"display_text": d, "tts_text": t}
              for d, t in zip(disp_chunks, tts_chunks) if d]
    scene["chunks"] = chunks
    scene["display_text"] = "".join(c["display_text"] for c in chunks)
    scene["tts_text"] = "".join(c["tts_text"] for c in chunks)
    return scene

def tts_qa_problems(scenes):
    """公開前QA: display/tts の欠損・文字数乖離・助数詞重複を検出する。

    未承認台本の自動進行でも投稿は止めない方針のため、検出のみ行い
    呼び出し側でログ＋自動修正（normalize_chunks）する。
    """
    problems = []
    for i, sc in enumerate(scenes):
        chunks = [c for c in (sc.get("chunks") or []) if isinstance(c, dict)]
        if not chunks:
            if not str(sc.get("display_text") or "").strip():
                problems.append(f"scene{i}: display_text欠損")
            if not str(sc.get("tts_text") or "").strip():
                problems.append(f"scene{i}: tts_text欠損")
            continue
        for j, c in enumerate(chunks):
            disp = str(c.get("display_text") or "").strip()
            tts = str(c.get("tts_text") or "").strip()
            if not disp:
                problems.append(f"scene{i} chunk{j}: display_text欠損")
            if not tts:
                problems.append(f"scene{i} chunk{j}: tts_text欠損")
            if disp and tts:
                ratio = len(tts) / max(1, len(disp))
                if ratio > 2.8 or ratio < 0.4:
                    problems.append(
                        f"scene{i} chunk{j}: 文字数乖離 "
                        f"display{len(disp)}字/tts{len(tts)}字")
            import re as _re3
            for _c in _DUP_COUNTERS:
                _pat = r"\d" + _c + _c + r"(?=[はがをにへとでも、。！？\s]|$)"
                if _re3.search(_pat, disp) or _re3.search(_pat, tts):
                    problems.append(
                        f"scene{i} chunk{j}: 助数詞重複「{_c}{_c}」")
                    break
    return problems


def run_tts_qa(scenes, label="制作前"):
    """QAを実行し、自動修正できるものは直してログに残す（投稿は止めない）。"""
    problems = tts_qa_problems(scenes)
    # 問題の有無にかかわらず正規化し、制作シーンのtts_textを変換済みにする
    for sc in scenes:
        normalize_chunks(sc)
    if problems:
        log(f"TTS QA（{label}）検出 {len(problems)}件: {problems[:8]}")
        rest = tts_qa_problems(scenes)
        if rest:
            log(f"TTS QA（{label}）自動修正後も残存 {len(rest)}件: "
                f"{rest[:8]}（投稿は止めず続行）")
        else:
            log(f"TTS QA（{label}）自動修正で解消")
    return scenes



# --- 台本品質チェック（2026-12-11改善: 脱線・重複・定型フレーズ禁止） ---
BANNED_SCRIPT_PHRASES = ["個人的には", "正直、私は", "正直、私も",
                         "正直私は", "私なら", "ここからが本番"]


def script_quality_problems(scenes, section_idx=None):
    """定型フレーズ・一人称混在・実験の繰り返し・フェーズ逆転を検出する。"""
    problems = []
    for i, sc in enumerate(scenes):
        text = str(sc.get("display_text") or "")
        if not text and sc.get("chunks"):
            text = "".join(str(c.get("display_text") or "")
                           for c in sc["chunks"] if isinstance(c, dict))
        for phrase in BANNED_SCRIPT_PHRASES:
            if phrase in text:
                problems.append(f"scene{i}: 定型フレーズ「{phrase}」")
        sp = str(sc.get("speaker") or "")
        if sp == "darake" and any(w in text for w in ("私は", "私も", "僕")):
            problems.append(f"scene{i}: ダラけ君の一人称が「俺」でない")
        if sp == "hack" and any(w in text for w in ("俺", "僕")):
            problems.append(f"scene{i}: ハック博士の一人称が「私」でない")
        if len(str(sc.get("heading") or "")) > 10:
            problems.append(f"scene{i}: 見出しが10文字超")
        # キャラ口調ブレ検出（2026-12-12恒久ルール）
        if sp == "darake" and any(w in text for w in
                                  ("だぜ", "するぜ", "行くぜ", "伸ばすぞ",
                                   "するぞ", "わけだね", "驚きだよ")):
            problems.append(f"scene{i}: ダラけ君の口調ブレ（熱血/博士風/お姉さん口調）")
        if sp == "hack" and any(w in text for w in
                                ("しようね", "進めようね", "なるんだね",
                                 "だよね", "なんだよね")):
            problems.append(f"scene{i}: ハック博士の幼児向け語尾")
        # 句読点QA: 長いのに句読点ゼロ／不自然な読点
        if len(text) >= 20 and not any(c in text for c in "。、！？"):
            problems.append(f"scene{i}: 20文字以上で句読点ゼロ")
        import re as _re_p
        if _re_p.search(r"(と|が|は|を|に|へ|で|も)、", text) and \
                _re_p.search(r"(と、感じ|が、途端|は、実は|を、)", text):
            problems.append(f"scene{i}: 不自然な読点の位置")
        # ファクト: 古い断定表現
        if "ブドウ糖が枯渇" in text or "ブドウ糖消費" in text:
            problems.append(f"scene{i}: 「ブドウ糖枯渇」等の古い断定表現")
        problems += [p for p in tts_qa_problems([sc])
                     if "助数詞重複" in p or "欠損" in p]
        sec = int(sc.get("section", section_idx or 0) or 0)
        if "最後のまとめ" in text and sec < 7:
            problems.append(f"scene{i}: 「最後のまとめ」が早すぎる（フェーズ逆転）")
        if sec == 0 and i < 3 and any(w in text for w in
                                      ("こんにちは", "こんばんは", "今回は",
                                       "解説します", "紹介します")):
            problems.append(f"scene{i}: 冒頭に挨拶・前置きがある")
        # セリフと画面テキストの数値矛盾（同じ単位で値が食い違う）
        import re as _re
        _units = "分|秒|時間|日|週間|ヶ月|回|個|本|人|円|%|％|倍|歳|行|組"
        _said = {}
        for _v, _u in _re.findall(r"(\d+(?:\.\d+)?)\s*(" + _units + ")",
                                  text):
            _said.setdefault(_u.replace("％", "%"), set()).add(float(_v))
        _screen = " ".join(
            [str(sc.get("heading") or ""), str(sc.get("emphasis") or ""),
             str(sc.get("statement") or "")]
            + [str(x) for x in (sc.get("points") or [])]
            + [str(x.get("value", "")) for x in (sc.get("numbers") or [])
               if isinstance(x, dict)])
        for _v, _u in _re.findall(r"(\d+(?:\.\d+)?)\s*(" + _units + ")",
                                  _screen):
            _u = _u.replace("％", "%")
            if _u in _said and float(_v) not in _said[_u]:
                problems.append(
                    f"scene{i}: 画面の数値{_v}{_u}がセリフと矛盾")
                break
    # 会話テンポ: 機械的な1問1答と連続ターン暴走、ダラけ君長台詞を検出
    _speakers = [str(sc.get('speaker') or '') for sc in scenes
                 if str(sc.get('speaker') or '') in ('darake', 'hack')]
    if len(_speakers) >= 8:
        _alt = sum(1 for a, b in zip(_speakers, _speakers[1:]) if a != b)
        _alt_rate = _alt / max(len(_speakers) - 1, 1)
        if _alt_rate > 0.9:
            problems.append(
                f'会話テンポ: 交互率{_alt_rate:.0%}で機械的な1問1答に'
                'なっている（博士2〜3連続＋短い相槌にすること）')
        _run_sp, _run_len = None, 0
        for _sp in _speakers:
            _run_len = _run_len + 1 if _sp == _run_sp else 1
            _run_sp = _sp
            if (_sp == 'hack' and _run_len > 3) or (_sp == 'darake' and _run_len > 2):
                problems.append(f'会話テンポ: {_sp}が{_run_len}ターン連続している')
                break
    _dara_lens = [len(str(sc.get('display_text') or '')) for sc in scenes
                  if str(sc.get('speaker') or '') == 'darake']
    if _dara_lens and sum(1 for n in _dara_lens if n > 45) > max(1, len(_dara_lens) // 3):
        problems.append('会話テンポ: ダラけ君の長台詞が多い（相槌・ツッコミは原則25文字以内）')
    # グラフ単位・指標名の必須化（出典のない曖昧な数字を弾く）
    for i, sc in enumerate(scenes):
        vt = str(sc.get("visual_type") or "").lower()
        dt = str(sc.get("diagram_type") or "").lower()
        if vt in ("dynamic_chart", "animated_chart", "isometric_3d") \
                or dt in ("chart", "iso"):
            if sc.get("chart_values") and not (
                    str(sc.get("chart_unit") or "").strip()
                    and str(sc.get("chart_metric") or "").strip()):
                problems.append(
                    f"scene{i}: グラフに単位・指標名（chart_unit/"
                    "chart_metric）が無い")
    if section_idx is None:
        # 同じ数字＋単位が3ブロック以上に出現したら核数字の繰り返し
        import re as _re2
        _tok_secs = {}
        for sc in scenes:
            _t = str(sc.get("display_text") or "").translate(
                str.maketrans("０１２３４５６７８９", "0123456789"))
            _sec = int(sc.get("section", 0) or 0)
            for _v, _u in _re2.findall(
                    r"(\d+(?:\.\d+)?)\s*(%|％|日|回|時間|分|個|人|倍|g|kcal)",
                    _t):
                _tok_secs.setdefault((_v, _u.replace("％", "%")),
                                     set()).add(_sec)
        for (_v, _u), _secs in sorted(_tok_secs.items()):
            if len(_secs) >= 3 and _v not in ("1", "3", "5"):
                problems.append(
                    f"核数字の繰り返し: {_v}{_u} が{len(_secs)}ブロックに出現")
        # 同じ言い回し（10文字）が3ブロック以上に出現したら結論ループ
        _sub_secs = {}
        for sc in scenes:
            _t = "".join(str(sc.get("display_text") or "").split())
            _sec = int(sc.get("section", 0) or 0)
            for _k in range(max(0, len(_t) - 9)):
                _sub_secs.setdefault(_t[_k:_k + 10], set()).add(_sec)
        _loop = [k for k, v in _sub_secs.items() if len(v) >= 3]
        if _loop:
            problems.append(
                f"結論フレーズの繰り返し疑い: 「{_loop[0]}」等"
                f"{len(_loop)}件が3ブロック以上に出現")
        # 第1実験の説明は第2ブロック（section=1）だけ。第5ブロック
        # （section=4）の ng_data 言及は許可し、それ以外で実験・研究に
        # 繰り返し言及していたら再説明の疑いとして問題にする
        # 第3ブロック（section=2）は核シミュレーション枠で、実在実験を
        # 核として使う場合は「実験」言及が正当なため対象外（2026-12-12）
        late = [i for i, sc in enumerate(scenes)
                if int(sc.get("section", 0) or 0) >= 3
                and int(sc.get("section", 0) or 0) != 4
                and ("実験" in str(sc.get("display_text") or "")
                     or "研究では" in str(sc.get("display_text") or ""))]
        if len(late) > 1:
            problems.append(f"実験の繰り返し疑い: 後半シーン{late}")
        # 比喩・結論の言い回しを章を変えて繰り返していないか
        _texts = [(int(sc.get("section", 0) or 0),
                   str(sc.get("display_text") or "")) for sc in scenes]
        for _a in range(len(_texts)):
            for _b in range(_a + 1, len(_texts)):
                if _texts[_a][0] == _texts[_b][0]:
                    continue
                if _longest_common_substring_len(
                        _texts[_a][1], _texts[_b][1]) >= 16:
                    problems.append(
                        f"比喩・結論の繰り返し疑い: scene{_a}とscene{_b}")
                    return problems
    return problems


def _proofread_scenes(client, scenes):
    """日本語文脈チェック（同音異義語・誤変換・定型フレーズの校正パス）。

    修正が必要なシーンだけ chunks ごと差し替える。失敗しても台本生成は
    止めない（元の台本のまま続行）。
    """
    lines = []
    for i, sc in enumerate(scenes):
        lines.append(f"{i} [{sc.get('speaker', '')}] "
                     f"{sc.get('display_text', '')}")
    prompt = (
        "以下はYouTube掛け合い台本のセリフ一覧です。日本語として"
        "不自然な誤変換・同音異義語ミス（文脈に合わない語）、"
        "定型フレーズ、一人称の混在（ダラけ君=俺、ハック博士=私）"
        "だけを修正してください。内容・構成・解決策は変えないこと。"
        "修正が不要なシーンは含めないこと。"
        '出力はJSONのみ: {"corrections": [{"index": 番号, '
        '"chunks": [{"display_text": "12〜18文字", '
        '"tts_text": "読み"}]}]}' + chr(10) + chr(10).join(lines))
    try:
        result = _gemini_json(client, prompt)
    except Exception as e:  # noqa: BLE001
        log(f"日本語校正パスをスキップ（続行）: {str(e)[:120]}")
        return scenes
    fixed = 0
    for corr in result.get("corrections") or []:
        try:
            idx = int(corr.get("index"))
        except (TypeError, ValueError):
            continue
        if not (0 <= idx < len(scenes)) or not corr.get("chunks"):
            continue
        scenes[idx]["chunks"] = corr["chunks"]
        normalize_chunks(scenes[idx])
        fixed += 1
    if fixed:
        log(f"日本語校正パス: {fixed}シーンを修正")
    return scenes


def generate_script(past_themes, angle, sub_topic, avoid_topics, avoid_intros,
                    topic=None):
    """企画（アウトライン）＋部ごとのシーン生成で台本を組み立てる。"""
    from google import genai

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        fail("環境変数 GEMINI_API_KEY が設定されていません")
    client = genai.Client(api_key=api_key)

    try:
        _rules = (load_history().get("edit_profile") or {}).get("rules") or []
    except Exception:  # noqa: BLE001
        _rules = []
    # 旧学習ルールの「一人称（正直、私は〜／個人的には〜）」は
    # 2026-12-11改善で禁止になったため、新仕様に読み替える
    _rules = [("独自視点は定型フレーズを使わず、自然なリアクション・"
               "比喩として会話に溶け込ませる。実際に実験・測定したとは言わない。"
               if "個人的には" in r or "正直、私は" in r else r)
              for r in _rules]
    edit_rules_text = ("\n".join(f"- {r}" for r in _rules)
                       if _rules else "（まだ学習したルールはありません）")

    past = "\n".join(f"- {t}" for t in past_themes) if past_themes else "（まだありません）"
    data = None
    for attempt in range(3):
        if topic:
            topic_guide = (
                f"企画#{int(topic.get('id') or 0):03d}「{topic.get('title', '')}」"
                f"（切り口: {topic.get('category', '')}）を採用企画として"
                "必ず台本化すること。\n"
                f"- 核データ: {topic.get('hook_data', '')}\n"
                f"- 演出案: {topic.get('visual_idea', '')}\n"
                "タイトルは採用企画の題材を活かしつつ26〜34文字に整えること。"
                "核データは捏造した統計として断定せず、換算・比較・"
                "シミュレーションとして見せること。")
        else:
            topic_guide = "（指定なし。テーマは自分で選ぶこと）"
        cand = _gemini_json(client, OUTLINE_PROMPT.format(
            past_themes=past, angle_guide=ANGLE_GUIDES.get(angle, ""),
            topic_guide=topic_guide,
            edit_rules=edit_rules_text,
            sub_topic=sub_topic,
            avoid_topics="、".join(avoid_topics) if avoid_topics else "なし",
            avoid_intros="、".join(avoid_intros) if avoid_intros else "なし"),
            models=OUTLINE_MODELS)
        title_len = len(cand.get("title") or "")
        top = cand.get("thumb_top") or ""
        bottom = cand.get("thumb_bottom") or ""
        overlap = (_text_overlap(cand.get("title", ""), top)
                   or _text_overlap(cand.get("title", ""), bottom)
                   or _text_overlap(top, bottom))
        topic_ng = bool(cand.get("sub_topic")) and cand["sub_topic"] in avoid_topics
        intro_ng = cand.get("intro_type") in avoid_intros
        # タイトルは26〜30文字が目安。分かりやすさ優先で22〜34文字を許容し、
        # core_message（1番伝えたい結論）が無い企画はリトライ対象にする。
        ok = (cand.get("title") and len(cand.get("sections") or []) >= 8
              and 22 <= title_len <= 34 and top and bottom and not overlap
              and bool(str(cand.get("core_message") or "").strip())
              and not topic_ng and not intro_ng)
        if ok:
            data = cand
            break
        log(f"企画リトライ {attempt + 1}: タイトル {title_len} 文字 / "
            f"サムネ重複 {'あり' if overlap else 'なし'}")
        data = cand
    sections = data.get("sections") or []
    if not data.get("title") or not sections:
        fail("Gemini の企画出力に title / sections が不足しています")
    if len(sections) < 8:
        # 8ブロックに満たない企画でも止めず、既定ブロックで補う
        _defaults = [
            {"title": "結論先出し", "summary": "損失フック＋結論宣言"},
            {"title": "第1の事実", "summary": "実験1つで常識を否定"},
            {"title": "群衆比較", "summary": "100人シミュレーション"},
            {"title": "脳の仕組み", "summary": "比喩1つでメカニズム解説"},
            {"title": "NG行動", "summary": "常識対策を第2データで論破"},
            {"title": "5分ハック", "summary": "1アクションを3ステップで"},
            {"title": "挫折対策", "summary": "反論Q&Aで先回り"},
            {"title": "処方箋", "summary": "1ヶ月後の変化＋処方薬を1文で"},
        ]
        log(f"警告: 企画sectionsが{len(sections)}件のため既定8ブロックで補います")
        sections = (sections + _defaults[len(sections):])[:8]
        data["sections"] = sections
    if not (22 <= len(data["title"]) <= 34):
        log(f"警告: タイトルが {len(data['title'])} 文字で目安（22〜34文字）から外れています")
    if not str(data.get("core_message") or "").strip():
        # 旧形式・生成漏れでも止まらないようテーマで補う
        data["core_message"] = str(data.get("theme") or data.get("title") or "")
        log("警告: core_message が無いためテーマで補いました")
    log(f"核心メッセージ: {data.get('core_message')}")
    log(f"独自の切り口: {data.get('unique_angle', '')}")
    log(f"企画完了: テーマ『{data.get('theme')}』 部 {len(sections)}")

    def _gen_section(i, sec, count, char_target, extra_note="",
                     prev_sp=None, base_index=0):
        """1ブロック分のシーンを生成する（品質チェック再生成つき）。"""
        prompt = SECTION_PROMPT.format(
            edit_rules=edit_rules_text,
            theme=data.get("theme", ""), title=data.get("title", ""),
            core_message=data.get("core_message", ""),
            unique_angle=data.get("unique_angle", "独自の比喩で語る"),
            experiment=data.get("experiment", "（企画で決めた実験1つ）"),
            mechanism_data=data.get("mechanism_data",
                                    "（企画で決めた別の実験・データ）"),
            ng_data=data.get("ng_data", "（企画で決めたNG論破データ1つ）"),
            core_simulation=data.get("core_simulation",
                                     "（企画で決めた核換算1つ）"),
            solution=data.get("solution")
            or data.get("prescription", "5分でできる1アクション"),
            no=i + 1, section_title=sec.get("title", ""),
            section_summary=sec.get("summary", ""),
            guide=(ANGLE_GUIDES.get(angle, "") + "\n\n"
                   + SECTION_GUIDES.get(i, SECTION_GUIDES[2]) + "\n"
                   + (INTRO_GUIDES.get(data.get("intro_type", ""), "")
                      if i == 0 else "")
                   + VISUAL_GUIDE_COMMON),
            count=count, char_target=char_target,
            avg_chars=max(30, int(char_target / max(count, 1))))
        got = []
        best = None  # (問題数, -文字数, scenes) 最良試行を保持
        retry_note = extra_note
        for attempt in range(3):
            # 2回目以降は上位モデルへ切り替える（liteが短く返す場合の
            # 対策。不足したブロックだけ費用が増える）
            _models = None if attempt == 0 else [
                "gemini-3.5-flash", "gemini-3.8-flash",
                "gemini-4-hydrogen", "gemini-3.5-flash-lite"]
            part = _gemini_json(
                client, prompt.replace("{retry_note}", retry_note),
                models=_models)
            got = part.get("scenes") or []
            problems = []
            for sc in got:
                problems += scene_placeholder_problems(sc)
            for sc in got:
                sc["section"] = i
                if not sc.get("display_text") and sc.get("chunks"):
                    sc["display_text"] = "".join(
                        str(c.get("display_text") or "")
                        for c in sc["chunks"] if isinstance(c, dict))
            problems += script_quality_problems(got, section_idx=i)
            # シーン数・文字数の不足も再生成対象にする（2026-12-12
            # stock-018が64シーン/2,243字になった主因は、モデルが
            # 指定より少ないシーン数を返しても素通りしていたこと）
            _chars = sum(len(str(sc.get("display_text") or ""))
                         for sc in got)
            if len(got) < count:
                problems.append(
                    f"シーン数不足: {len(got)}/{count}シーン"
                    f"（ちょうど{count}シーン必要）")
            if _chars < char_target * 0.92:
                problems.append(
                    f"文字数不足: {_chars}/{char_target}文字"
                    f"（{char_target}文字以上必要）")
            _score = (len(problems), -_chars)
            if best is None or _score < best[0]:
                best = (_score, list(got))
            if not problems:
                break
            log(f"第{i + 1}ブロック 品質問題検出（{attempt + 1}/3）: "
                f"{problems[:5]}")
            retry_note = (
                "# 【再生成・最重要】前回出力に問題がありました: "
                f"{problems[:8]}。"
                f"シーン数はちょうど{count}シーン、セリフ合計は"
                f"{char_target}文字以上にすること。"
                "ダミー文字・空データ・定型フレーズ（個人的には/正直、私は/"
                "私なら）を使わず、一人称（ダラけ君=俺、ハック博士=私）を"
                "守り、見出しは10文字以内で作り直してください。\n"
                + extra_note)
        if best is not None:
            got = best[1]
        out = []
        for sc in got:
            sc["section"] = i
            normalize_chunks(sc)
            sc = sanitize_scene_placeholders(sc, data)
            sc = normalize_scene_dialogue(
                sc, base_index + len(out), prev_sp)
            prev_sp = sc["speaker"]
            out.append(sc)
        return out

    def _section_chars(scene_list):
        per = {}
        for sc in scene_list:
            sec_no = int(sc.get("section", 0) or 0)
            per[sec_no] = per.get(sec_no, 0) + len(
                str(sc.get("display_text") or ""))
        return per

    scenes = []
    for i, sec in enumerate(sections[:8]):
        prev_sp = scenes[-1].get("speaker") if scenes else None
        # 既出ブロックの核数字を禁止リスト化し、結論ループを防ぐ
        import re as _re3
        _used_toks = sorted({
            f"{v}{u}" for sc in scenes
            for v, u in _re3.findall(
                r"(\d+(?:\.\d+)?)\s*(%|日|回|時間|人|倍)",
                str(sc.get("display_text") or "").translate(
                    str.maketrans("０１２３４５６７８９", "0123456789")))
            if v not in ("1", "3", "5")})
        _note = ""
        if _used_toks and i >= 3:
            _note = ("# 【繰り返し禁止】既出ブロックで使った数字 "
                     + "、".join(_used_toks[:12])
                     + " をこのブロックで繰り返さないこと。"
                     "新しい実験・データ・話題で進めること。\n")
        got = _gen_section(
            i, sec, SECTION_COUNTS.get(i, 12),
            SECTION_CHAR_TARGETS.get(i, 420), extra_note=_note,
            prev_sp=prev_sp, base_index=len(scenes))
        scenes.extend(got)
        log(f"第{i + 1}ブロック『{sec.get('title', '')}』: "
            f"{len(got)} シーン / "
            f"{sum(len(s.get('display_text', '')) for s in got)} 文字")

    # --- 生成時ガードレール（8分未満防止のみ。上限なし）---
    # 合計3,050字未満なら、目標に届いていないブロックを不足の大きい順に
    # 1つずつ目標文字数まで拡充再生成する（最大4ブロック）。
    # 旧方式は不足分全部を1ブロックに押し込み、増えなければ即終了して
    # いたため、複数ブロックが短い場合に効かなかった（stock-018）。
    _tried_secs = set()
    for _round in range(4):
        total_now = sum(len(s.get("display_text", "")) for s in scenes)
        if total_now >= SCRIPT_CHAR_TARGET_MIN:
            break
        per = _section_chars(scenes)
        order = sorted(
            (k for k in range(8) if k not in _tried_secs),
            key=lambda k: SECTION_CHAR_TARGETS.get(k, 420) - per.get(k, 0),
            reverse=True)
        if not order:
            break
        target_sec = order[0]
        _tried_secs.add(target_sec)
        cur_chars = per.get(target_sec, 0)
        # そのブロック本来の目標＋全体不足の上乗せ（上限+160字）
        deficit = SCRIPT_CHAR_TARGET_MIN - total_now
        new_target = (SECTION_CHAR_TARGETS.get(target_sec, 420)
                      + min(160, max(0, deficit)))
        new_count = max(
            SECTION_COUNTS.get(target_sec, 12),
            int(new_target / 36) + 1)
        log(f"文字数ガード: 合計{total_now}字（目標{SCRIPT_CHAR_TARGET_MIN}字"
            f"未満）のため第{target_sec + 1}ブロックを拡充再生成します"
            f"（現在{cur_chars}字→目標{new_target}字 / {new_count}シーン）")
        before = [s for s in scenes
                  if int(s.get("section", 0) or 0) < target_sec]
        prev_sp = before[-1].get("speaker") if before else None
        try:
            regen = _gen_section(
                target_sec, sections[target_sec], new_count, new_target,
                extra_note=(
                    "# 【拡充再生成】このブロックのセリフ合計を必ず"
                    f"{new_target}文字以上にしてください。新しい具体例・"
                    "反論・数値の換算を足して密度を上げ、同じ内容の"
                    "繰り返しで水増ししないこと。\n"),
                prev_sp=prev_sp, base_index=len(before))
        except Exception as e:  # noqa: BLE001
            log(f"拡充再生成に失敗（元のブロックを保持）: {str(e)[:120]}")
            continue
        if sum(len(s.get("display_text", "")) for s in regen) <= cur_chars:
            log("拡充再生成でも文字数が増えなかったため元のブロックを保持し、"
                "次の不足ブロックへ進みます")
            continue
        scenes = ([s for s in scenes
                   if int(s.get("section", 0) or 0) != target_sec]
                  + regen)
        scenes.sort(key=lambda s: int(s.get("section", 0) or 0))
    # 演出ローテーションの分布チェック（偏りは警告のみ）
    _visual_counts = {}
    for sc in scenes:
        vt = str(sc.get("visual_type") or "").lower()
        _visual_counts[vt] = _visual_counts.get(vt, 0) + 1
    log(f"演出分布: {_visual_counts}")
    for _need in ("dynamic_chart", "crowd_sim", "ab_comparison"):
        if not _visual_counts.get(_need):
            log(f"警告: 演出ローテーションに {_need} がありません")

    scenes = _proofread_scenes(client, scenes)
    quality = script_quality_problems(scenes)
    if quality:
        log(f"警告: 台本品質チェック残存問題: {quality[:8]}")
    _rep_ng = [q for q in quality
               if "繰り返し" in q or "単位・指標名" in q]
    if _rep_ng:
        # 結論ループ・単位なしグラフ台本は自動承認しない（本人レビュー必須）
        data["repetition_ng"] = True
        log(f"警告: 繰り返し/単位問題のため repetition_ng を付け、"
            f"自動承認対象から外します: {_rep_ng[:4]}")
    else:
        data.pop("repetition_ng", None)
    if topic:
        data["topic_id"] = int(topic.get("id") or 0)
        data["topic_title"] = topic.get("title", "")
    data["scenes"] = scenes
    total_chars = sum(len(s.get("display_text", "")) for s in scenes)
    data["script_chars"] = total_chars
    if total_chars < SCRIPT_CHAR_MIN:
        # 拡充しても下限に届かない台本は自動承認対象から外す
        # （短い動画の投稿を物理的に防ぐ。レビューで本人が承認すれば使える）
        data["length_ng"] = True
        log(f"警告: 台本{total_chars}字が下限{SCRIPT_CHAR_MIN}字未満のため"
            "length_ngを付け、自動承認対象から外します")
    else:
        data.pop("length_ng", None)
    log(f"台本生成完了: シーン {len(scenes)} / 表示テキスト合計 {total_chars} 文字"
        f"（目安{SCRIPT_CHAR_TARGET_MIN}字以上・上限なし）")
    if not (SCENE_MIN <= len(scenes) <= SCENE_MAX + 20):
        log(f"警告: シーン数が目安 ({SCENE_MIN}〜{SCENE_MAX}) から外れています")
    return data


# ---------------------------------------------------------------- 音声・動画
def _vv_post(path, params, data=None):
    """VOICEVOX Engine への POST（JSON応答 or バイナリ応答）。"""
    import urllib.parse
    url = VOICEVOX_URL.rstrip("/") + path + "?" + urllib.parse.urlencode(params)
    body = None
    headers = {}
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def voicevox_speaker_id(name, fallback):
    """エンジンの /speakers から話者名→ノーマルスタイルIDを引く。"""
    try:
        url = VOICEVOX_URL.rstrip("/") + "/speakers"
        with urllib.request.urlopen(url, timeout=30) as resp:
            speakers = json.loads(resp.read().decode("utf-8"))
        for sp in speakers:
            if sp.get("name") == name:
                for st in sp.get("styles", []):
                    if st.get("name") == "ノーマル":
                        return int(st["id"])
                if sp.get("styles"):
                    return int(sp["styles"][0]["id"])
    except Exception as e:  # noqa: BLE001
        log(f"警告: /speakers の取得に失敗（フォールバックID使用）: {e}")
    return fallback


def synthesize_voicevox(text, out_path, speaker_id=None, emotion="neutral"):
    """VOICEVOX Engine で1セリフをまるごと合成する（最終フォールバック用）。"""
    sid = int(speaker_id if speaker_id is not None else CUR_SPEAKER_ID)
    intonation = {"shock": 1.35, "angry": 1.30, "happy": 1.25,
                  "idea": 1.20, "sad": 0.90}.get(emotion, 1.15)
    def _run():
        raw = _vv_post("/audio_query", {"text": text, "speaker": sid})
        query = json.loads(raw.decode("utf-8"))
        query["speedScale"] = VV_SPEED
        query["intonationScale"] = intonation
        query["volumeScale"] = 1.0
        query["prePhonemeLength"] = 0.05
        query["postPhonemeLength"] = 0.05
        wav = _vv_post("/synthesis", {"speaker": sid}, data=query)
        with open(out_path, "wb") as f:
            f.write(wav)
    with_retry(_run, tries=3, delay=5, label="VOICEVOX 合成")


# 旧名（他所からの参照互換）
synthesize_tts = synthesize_voicevox


def _gemini_tts_body(text, metadata_key="speechMetadata", speaker="hack"):
    """Gemini TTS (generateContent) のリクエストbodyを作る。

    metadata_key は "speechMetadata" / "speech_metadata" / None。
    RESTでの正式なフィールド名が未確定なため、400の場合は
    呼び出し側で別表記・メタデータ無しの順に試す。
    """
    sp = DIALOGUE_SPEAKERS.get(speaker) or DIALOGUE_SPEAKERS["hack"]
    part = {"text": text}
    if metadata_key:
        part[metadata_key] = {"style": sp["style"]}
    return {
        "contents": [{"parts": [part]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {
                    "voiceName": sp["voice"]}},
                "languageCode": "ja-JP",
            },
        },
    }


def _pcm_to_wav(pcm, rate=24000, channels=1, sampwidth=2):
    """ヘッダー無しPCMにWAVヘッダーを付けてbytesで返す。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _decode_gemini_tts_response(payload):
    """generateContent応答から音声WAV bytesを取り出す。

    inlineData.data は base64。WAV（RIFF）ならそのまま、audio/L16 等の
    ヘッダー無しPCMなら mimeType の rate を読んでWAV化する。
    """
    candidates = payload.get("candidates") or []
    for cand in candidates:
        parts = (cand.get("content") or {}).get("parts") or []
        for part in parts:
            inline = part.get("inlineData") or part.get("inline_data") or {}
            data_b64 = inline.get("data")
            if not data_b64:
                continue
            raw = base64.b64decode(data_b64)
            if raw[:4] == b"RIFF":
                return raw
            mime = str(inline.get("mimeType")
                       or inline.get("mime_type") or "")
            rate = 24000
            for token in mime.replace(";", " ").split():
                token = token.strip().lower()
                if token.startswith("rate="):
                    try:
                        rate = int(token.split("=", 1)[1])
                    except ValueError:
                        pass
            return _pcm_to_wav(raw, rate=rate)
    raise RuntimeError("Gemini TTS 応答に音声データがありません: "
                       + json.dumps(payload, ensure_ascii=False)[:300])


def _gemini_tts_request(model, body, api_key):
    """Gemini TTS generateContent を1回呼んでWAV bytesを返す。"""
    TTS_STATS["requests"] += 1
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:generateContent")
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json",
                 "x-goog-api-key": api_key})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="ignore")[:300]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(
            f"Gemini TTS {model} HTTP {e.code}: {detail}") from e
    return _decode_gemini_tts_response(payload)


def _gemini_tts_multi_body(lines):
    """マルチスピーカーTTSのリクエストbodyを作る。

    lines は [(speakerキー, tts_text), ...]。話者ラベル付き台本と
    話者ごとのボイス設定（ダラけ君=Puck / ハック博士=Algieba）を渡す。
    セリフ間に無音を入れさせる指示で、後段の無音検出による
    セリフ単位の切り分けを安定させる。
    """
    transcript = "\n".join(
        f"{DIALOGUE_SPEAKERS[sp]['label']}: {text}"
        for sp, text in lines)
    prompt = (
        "次の会話を2人の話者で読み上げてください。"
        "ハック博士は落ち着いた解説ナレーションで、はっきり聞き取りやすく、"
        "標準より少しだけ速め（1.05倍程度）のペースで優しく分かりやすく。"
        "ダラけ君は明るく感情豊かな若い声で、少し速めで元気な口調、"
        "驚きやツッコミは感情を込めてはっきりと。"
        "各セリフの間には約0.6秒の無音を入れてください。"
        "話者名やこの指示は読み上げないでください。\n\n" + transcript)
    return {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "multiSpeakerVoiceConfig": {
                    "speakerVoiceConfigs": [
                        {"speaker": sp["label"],
                         "voiceConfig": {"prebuiltVoiceConfig": {
                             "voiceName": sp["voice"]}}}
                        for sp in (DIALOGUE_SPEAKERS["hack"],
                                   DIALOGUE_SPEAKERS["darake"])
                    ],
                },
                "languageCode": "ja-JP",
            },
        },
    }


def _is_quota_error(msg):
    """429/クォータ超過エラーかどうか。"""
    return "429" in msg or "RESOURCE_EXHAUSTED" in msg \
        or "quota" in msg.lower()


def _quota_kind(msg):
    """429の種別を返す: "daily"（RPD上限）/ "minute"（RPM/TPM）/ "unknown"。

    1日上限（RPD 100）に当たった場合はリトライしても回復しないため
    速やかに次モデル→フォールバックへ切り替える。分単位の制限は
    バックオフ待機で回復するため粘る（2026-12-12恒久対策）。
    """
    low = msg.lower()
    if any(k in low for k in ("per day", "perday", "daily", "rpd",
                              "requests per day", "quota exceeded for metric")) \
            and "per minute" not in low:
        # metric名だけでは判別できないため、明示的なdaily表記を優先
        if any(k in low for k in ("per day", "perday", "daily", "rpd")):
            return "daily"
    if any(k in low for k in ("per minute", "perminute", "rpm", "tpm",
                              "rate limit", "too many requests")):
        return "minute"
    return "unknown"


def _retry_delay_hint(msg):
    """429レスポンス中の retryDelay（例: "retryDelay": "37s"）を秒で返す。"""
    import re as _re_rd
    m = _re_rd.search(r"retry_?delay[^0-9]{0,12}(\d+(?:\.\d+)?)\s*s",
                      msg, _re_rd.IGNORECASE)
    if m:
        return min(120.0, float(m.group(1)))
    return None


def _run_gemini_tts_models(call_once, out_path):
    """モデル候補を順に試してWAVを out_path に書く。使ったモデル名を返す。

    完走率優先（2026-12-12恒久対策）: 一過性エラー（500/503/タイム
    アウト）と分単位の429はエクスポネンシャルバックオフ＋ジッターで
    粘ってリトライし、安易にVOICEVOXへフォールバックしない。
    1日上限（RPD）の429だけは回復しないため即座に次候補へ切り替え、
    そのモデルはこの実行内では以降スキップする。種別不明の429は
    1回だけ待機リトライしてから次候補へ回す。
    """
    import random as _random
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("環境変数 GEMINI_API_KEY が未設定")
    last_err = None

    def _backoff(attempt, hint=None):
        wait = hint if hint else min(60.0, 4.0 * (2 ** attempt))
        wait += _random.uniform(0, 2.0)  # ジッター
        log(f"Gemini TTS バックオフ待機 {wait:.0f}秒")
        time.sleep(wait)

    def _try_model(model):
        """1モデルで合成を試みる。成功したらモデル名、失敗したらNone。"""
        nonlocal last_err
        unknown_429_retried = False
        for attempt in range(5):
            try:
                wav = call_once(model, api_key)
                with open(out_path, "wb") as f:
                    f.write(wav)
                _GEMINI_TTS_MODEL_SKIP.discard(model)  # 回復したら解除
                return model
            except Exception as e:  # noqa: BLE001
                last_err = e
                msg = str(e)
                if _is_quota_error(msg):
                    kind = _quota_kind(msg)
                    if kind == "daily":
                        _GEMINI_TTS_MODEL_SKIP.add(model)
                        log(f"Gemini TTS {model} は1日上限（RPD）のため"
                            "リトライせず次の候補へ回します"
                            "（この実行では以降スキップ）")
                        return None
                    if kind == "minute" and attempt < 4:
                        log(f"Gemini TTS {model} 分単位の制限（429）、"
                            "バックオフして再試行します")
                        _backoff(attempt, _retry_delay_hint(msg))
                        continue
                    if kind == "unknown" and not unknown_429_retried \
                            and attempt < 4:
                        unknown_429_retried = True
                        log(f"Gemini TTS {model} 429（種別不明）、"
                            "1回だけ待機リトライします")
                        _backoff(attempt, _retry_delay_hint(msg) or 20.0)
                        continue
                    _GEMINI_TTS_MODEL_SKIP.add(model)
                    log(f"Gemini TTS {model} はクォータ上限（429）のため"
                        "次の候補へ回します（この実行では以降スキップ）")
                    return None
                transient = any(k in msg for k in
                                ("500", "502", "503", "504", "UNAVAILABLE",
                                 "overloaded", "timed out", "Timeout",
                                 "Connection", "RemoteDisconnected")) \
                    or isinstance(e, (TimeoutError, urllib.error.URLError))
                log(f"Gemini TTS {model} 失敗 ({attempt + 1}/5): "
                    f"{msg[:160]}")
                if not transient:
                    return None  # 400/403/404等は同じモデルで粘らない
                if attempt < 4:
                    _backoff(attempt)
        log(f"Gemini TTS {model} が使えないため次の候補へ回します")
        return None

    candidates = [m for m in GEMINI_TTS_MODELS
                  if m not in _GEMINI_TTS_MODEL_SKIP]
    for model in candidates:
        used = _try_model(model)
        if used:
            return used
    # 入口時点で全モデルがスキップ済み（1日上限確定）の場合は待たずに
    # 即諦めてフォールバックへ進む。候補を試した上で全滅した場合は、
    # 一過性の可能性に賭けて待機リトライを1巡だけ行う。
    if candidates and not all(m in _GEMINI_TTS_MODEL_SKIP
                              for m in GEMINI_TTS_MODELS):
        _backoff(2)
        for model in GEMINI_TTS_MODELS:
            if model in _GEMINI_TTS_MODEL_SKIP:
                continue
            used = _try_model(model)
            if used:
                return used
    raise RuntimeError("Gemini TTS 全モデル失敗: "
                       f"{last_err or '全モデルが1日上限でスキップ中'}")


def synthesize_gemini_tts(text, out_path, speaker="hack"):
    """Gemini TTS（話者ごとにAlgieba/Puck）で1セリフを合成する。

    バッチ合成が失敗したセリフのフォールバック用。使ったモデル名を返す。
    """
    TTS_STATS["single_requests"] += 1

    def _once(model, api_key):
        # styleメタデータのフィールド名表記違いで全滅しないよう、
        # HTTP 400 の場合のみ表記を変えて再試行する。
        last_err = None
        for metadata_key in ("speechMetadata", "speech_metadata", None):
            try:
                return _gemini_tts_request(
                    model, _gemini_tts_body(text, metadata_key, speaker),
                    api_key)
            except RuntimeError as e:
                last_err = e
                if "HTTP 400" not in str(e):
                    raise
                log(f"Gemini TTS {model} HTTP 400 "
                    f"(metadata={metadata_key})、表記を変えて再試行")
        raise last_err

    return _run_gemini_tts_models(_once, out_path)


def synthesize_gemini_tts_batch(lines, out_path):
    """複数セリフをマルチスピーカーTTSで1リクエスト合成する。

    lines は [(speakerキー, tts_text), ...]。使ったモデル名を返す。
    """
    body = _gemini_tts_multi_body(lines)
    return _run_gemini_tts_models(
        lambda model, api_key: _gemini_tts_request(model, body, api_key),
        out_path)


def allocate_chunk_durations(chunks, total_dur):
    """シーン音声の実測尺をチャンク文字数比で配分する。

    字幕描画は「チャンク尺 + CHUNK_PAUSE」ずつ進む前提のため、
    sum(chunk_durs) + CHUNK_PAUSE*(n-1) == total_dur になるよう
    ポーズ分を差し引いた残りを配分する。
    """
    n = len(chunks)
    if n == 0:
        return []
    if n == 1:
        return [total_dur]
    weights = [max(1, len(str(c.get("display_text")
                               or c.get("tts_text") or "")))
               for c in chunks]
    available = total_dur - CHUNK_PAUSE * (n - 1)
    if available <= 0:
        # 音声が極端に短い場合の保険（字幕が末尾の間に少し食い込む）
        available = total_dur
    total_w = sum(weights)
    durs = [available * w / total_w for w in weights]
    durs[-1] = available - sum(durs[:-1])  # 合計を厳密に合わせる
    return durs


def split_sentences(text):
    """文末（。！？）で文に分割する。"""
    parts, cur = [], ""
    for ch in text:
        cur += ch
        if ch in "。！？":
            parts.append(cur)
            cur = ""
    if cur:
        parts.append(cur)
    return [p for p in (p.strip() for p in parts) if p]


def _make_scene_audio_voicevox(chunks, out_wav, workdir, idx,
                               speaker="hack", emotion="neutral"):
    """最終フォールバック: 1セリフをまるごと1本VOICEVOX合成する。

    チャンク別合成は語尾がブツ切りになるため廃止。字幕チャンクは
    音声総時間を文字数比率で割り振る（Gemini経路と同じ方式）。
    """
    text = convert_tts_text("".join(
        str(c.get("tts_text") or c.get("display_text") or "")
        for c in chunks).strip())
    raw_wav = os.path.join(workdir, f"tts_vv_{idx:04d}.wav")
    sid = DIALOGUE_SPEAKER_IDS.get(speaker, CUR_SPEAKER_ID)
    synthesize_voicevox(text, raw_wav, speaker_id=sid, emotion=emotion)
    run_cmd(["ffmpeg", "-y", "-i", raw_wav, "-ar", "48000", "-ac", "1",
             out_wav], label="VOICEVOX 音声変換")
    total = audio_duration(out_wav)
    return allocate_chunk_durations(chunks, total)


def make_scene_audio(chunks, out_wav, workdir, idx, scene=None):
    """シーン音声を作り、各チャンクの字幕表示秒数リストを返す。

    1シーン=1セリフを、話者（ハック博士=Algieba / ダラけ君=Puck）で
    まるごと1本 Gemini TTS 合成し、実測尺をチャンク文字数比で配分する
    （セリフ単位合成で自然な抑揚を保つ）。Gemini が全滅したシーンだけ
    VOICEVOX（話者対応）へ最終フォールバックする。
    """
    global VOICEVOX_FALLBACK_USED
    scene = scene or {}
    speaker = infer_speaker(scene, idx)
    emotion = infer_emotion(scene)
    sp = DIALOGUE_SPEAKERS[speaker]
    text = convert_tts_text("".join(
        str(c.get("tts_text") or c.get("display_text") or "")
        for c in chunks).strip())
    if text:
        raw_wav = os.path.join(workdir, f"tts_gemini_{idx:04d}.wav")
        try:
            model = synthesize_gemini_tts(text, raw_wav, speaker)
            run_cmd(["ffmpeg", "-y", "-i", raw_wav,
                     "-ar", "48000", "-ac", "1", out_wav],
                    label="Gemini TTS 音声変換")
            total = audio_duration(out_wav)
            log(f"シーン{idx + 1} 音声: {sp['label']} Gemini TTS "
                f"{model} / {sp['voice']} ({total:.2f}秒)")
            return allocate_chunk_durations(chunks, total)
        except Exception as e:  # noqa: BLE001
            log(f"シーン{idx + 1} Gemini TTS 失敗のため VOICEVOX へ"
                f"フォールバック: {str(e)[:160]}")
    VOICEVOX_FALLBACK_USED = True
    if sp["vv_name"] not in VOICEVOX_FALLBACK_SPEAKERS:
        VOICEVOX_FALLBACK_SPEAKERS.append(sp["vv_name"])
    log(f"シーン{idx + 1} 音声: {sp['label']} VOICEVOX:{sp['vv_name']}"
        "（最終フォールバック）")
    return _make_scene_audio_voicevox(chunks, out_wav, workdir, idx,
                                      speaker, emotion)




# バッチ合成が連続失敗したら以降は従来方式に倒す（リクエスト浪費防止）
_TTS_BATCH_STATE = {"success": 0, "failures": 0, "disabled": False}


def _read_wav_mono16(path, workdir, tag):
    """WAVを24kHzモノラル16bitに変換して (rate, samples array) を返す。"""
    import array as _array
    conv = os.path.join(workdir, f"tts_batch_{tag}_24k.wav")
    run_cmd(["ffmpeg", "-y", "-i", path, "-ar", "24000", "-ac", "1",
             "-sample_fmt", "s16", conv], label="バッチ音声変換")
    with wave.open(conv, "rb") as wf:
        rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())
    samples = _array.array("h")
    samples.frombytes(frames[:len(frames) - (len(frames) % 2)])
    if sys.byteorder == "big":
        samples.byteswap()
    return rate, samples


def _frame_rms(samples, rate, frame_sec=0.01):
    """10msフレームごとのRMSリストを返す。"""
    step = max(1, int(rate * frame_sec))
    out = []
    for i in range(0, len(samples) - step + 1, step):
        acc = 0
        for v in samples[i:i + step]:
            acc += v * v
        out.append(math.sqrt(acc / step))
    return out


def _silence_runs(rms, frame_sec=0.01, min_sec=0.15):
    """無音区間 [(開始秒, 終了秒), ...] を返す。"""
    if not rms:
        return [], 0.0
    peak = max(rms)
    threshold = max(150.0, peak * 0.03)
    runs = []
    start = None
    for i, v in enumerate(rms):
        if v < threshold:
            if start is None:
                start = i
        elif start is not None:
            if (i - start) * frame_sec >= min_sec:
                runs.append((start * frame_sec, i * frame_sec))
            start = None
    if start is not None and (len(rms) - start) * frame_sec >= min_sec:
        runs.append((start * frame_sec, len(rms) * frame_sec))
    return runs, threshold


def split_batch_audio(wav_path, texts, workdir, tag):
    """バッチ合成音声をセリフ単位に切り分けてWAVパスリストを返す。

    無音区間の中点を切り分け候補とし、文字数比から期待される
    セリフ尺とのずれが最小になる境界をDPで選ぶ。境界が無音に
    乗らない・尺比が異常な場合は ValueError を投げ、呼び出し側で
    そのバッチだけ従来の1セリフ1リクエストにフォールバックする。
    """
    n = len(texts)
    rate, samples = _read_wav_mono16(wav_path, workdir, tag)
    total = len(samples) / rate
    rms = _frame_rms(samples, rate)
    runs, threshold = _silence_runs(rms)
    # 発話区間（前後の無音を除く）
    voiced = [i for i, v in enumerate(rms) if v >= threshold]
    if not voiced:
        raise ValueError("バッチ音声に発話がありません")
    span_start = voiced[0] * 0.01
    span_end = min(total, (voiced[-1] + 1) * 0.01)
    span = span_end - span_start
    weights = [max(4, len(t)) for t in texts]
    # セリフ間の無音（約0.6秒指示）を差し引いた発話尺で期待値を出す
    speech = max(1.0, span - 0.5 * (n - 1))
    expected = [speech * w / sum(weights) + 0.5 for w in weights]
    expected[-1] = span - sum(expected[:-1])
    if min(expected) <= 0.2:
        raise ValueError("期待尺が不正です")
    # 候補境界: 無音中点（ボーナス付き）＋期待位置（ボーナス無し）
    cand = {}
    for s, e in runs:
        mid = (s + e) / 2
        if span_start + 0.2 < mid < span_end - 0.2:
            cand[round(mid, 3)] = min(e - s, 0.8)
    acc = span_start
    for exp in expected[:-1]:
        acc += exp
        cand.setdefault(round(acc, 3), 0.0)
    points = [span_start] + sorted(cand) + [span_end]
    bonus = [0.0] + [cand[p] for p in sorted(cand)] + [0.0]
    # DP: i番目セリフまでを points[j] で終える最小コスト
    INF = float("inf")
    dp = [[INF] * len(points) for _ in range(n + 1)]
    prev = [[-1] * len(points) for _ in range(n + 1)]
    dp[0][0] = 0.0
    for i in range(1, n + 1):
        for j in range(1, len(points)):
            if i == n and j != len(points) - 1:
                continue
            if i < n and j == len(points) - 1:
                continue
            for k in range(j):
                if dp[i - 1][k] == INF:
                    continue
                dur = points[j] - points[k]
                ratio = dur / expected[i - 1]
                if dur < 0.25 or not (0.35 <= ratio <= 2.5):
                    continue
                cost = dp[i - 1][k] + ((ratio - 1.0) ** 2) * 2.0
                if i < n:
                    cost -= bonus[j] * 1.5  # 無音境界を優遇
                if cost < dp[i][j]:
                    dp[i][j] = cost
                    prev[i][j] = k
    if dp[n][len(points) - 1] == INF:
        raise ValueError("切り分け境界が見つかりません")
    cuts = []
    j = len(points) - 1
    for i in range(n, 0, -1):
        cuts.append(points[j])
        j = prev[i][j]
    cuts.append(span_start)
    cuts.reverse()
    # 検証: 境界の大半が無音に乗っているか、各セリフ尺比が妥当か
    silent_bounds = sum(
        1 for c in cuts[1:-1]
        if any(s - 0.02 <= c <= e + 0.02 for s, e in runs))
    ratios = [(cuts[i + 1] - cuts[i]) / expected[i] for i in range(n)]
    if n > 1 and silent_bounds < (n - 1) / 2 and \
            not all(0.6 <= r <= 1.6 for r in ratios):
        raise ValueError(
            f"切り分け信頼度不足（無音境界{silent_bounds}/{n - 1}、"
            f"尺比{[round(r, 2) for r in ratios]}）")
    if not all(0.4 <= r <= 2.2 for r in ratios):
        raise ValueError(
            f"切り分け尺比が異常（{[round(r, 2) for r in ratios]}）")
    # セグメント書き出し（前後の無音を詰めて0.04秒だけ残す）
    paths = []
    for i in range(n):
        seg_rms_start = int(cuts[i] / 0.01)
        seg_rms_end = int(cuts[i + 1] / 0.01)
        voiced_idx = [k for k in range(seg_rms_start,
                                       min(seg_rms_end, len(rms)))
                      if rms[k] >= threshold]
        if voiced_idx:
            s_sec = max(cuts[i], voiced_idx[0] * 0.01 - 0.04)
            e_sec = min(cuts[i + 1], (voiced_idx[-1] + 1) * 0.01 + 0.04)
        else:
            s_sec, e_sec = cuts[i], cuts[i + 1]
        s_idx = int(s_sec * rate)
        e_idx = int(e_sec * rate)
        if e_idx - s_idx < rate * 0.15:
            raise ValueError(f"セリフ{i + 1}の切り分け尺が短すぎます")
        seg_path = os.path.join(workdir, f"tts_batch_{tag}_{i:02d}.wav")
        with wave.open(seg_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(samples[s_idx:e_idx].tobytes())
        paths.append(seg_path)
    return paths


def make_batch_scene_audios(items, workdir):
    """複数シーンの音声をバッチTTSでまとめて作る。

    items は [(idx, scene, out_wav), ...]。
    戻り値は {idx: (out_wav, chunk_durs, duration)}。
    バッチ合成・切り分けに失敗したバッチは、そのバッチだけ従来の
    1セリフ1リクエスト（make_scene_audio、最終的にはVOICEVOX）に
    フォールバックし、投稿を止めない。
    """
    results = {}
    entries = []
    for idx, scene, out_wav in items:
        chunks = scene.get("chunks") or [
            {"display_text": scene.get("display_text", ""),
             "tts_text": scene.get("tts_text", "")}]
        text = convert_tts_text("".join(
            str(c.get("tts_text") or c.get("display_text") or "")
            for c in chunks).strip())
        entries.append({"idx": idx, "scene": scene, "out_wav": out_wav,
                        "chunks": chunks, "text": text,
                        "speaker": infer_speaker(scene, idx)})

    def _individual(entry):
        chunk_durs = make_scene_audio(
            entry["chunks"], entry["out_wav"], workdir, entry["idx"],
            scene=entry["scene"])
        dur = audio_duration(entry["out_wav"])
        results[entry["idx"]] = (entry["out_wav"], chunk_durs, dur)

    # バッチ分割（空テキストは個別処理へ）
    batches = []
    cur, cur_chars = [], 0
    for entry in entries:
        if not entry["text"]:
            if cur:
                batches.append(cur)
                cur, cur_chars = [], 0
            batches.append([entry])
            continue
        if cur and (len(cur) >= TTS_BATCH_SIZE
                    or cur_chars + len(entry["text"])
                    > TTS_BATCH_MAX_CHARS):
            batches.append(cur)
            cur, cur_chars = [], 0
        cur.append(entry)
        cur_chars += len(entry["text"])
    if cur:
        batches.append(cur)

    for b_no, batch in enumerate(batches):
        if len(batch) == 1 or _TTS_BATCH_STATE["disabled"]:
            for entry in batch:
                _individual(entry)
            continue
        TTS_STATS["batches"] += 1
        tag = f"{batch[0]['idx']:04d}"
        batch_wav = os.path.join(workdir, f"tts_batch_{tag}.wav")
        try:
            model = synthesize_gemini_tts_batch(
                [(e["speaker"], e["text"]) for e in batch], batch_wav)
            seg_paths = split_batch_audio(
                batch_wav, [e["text"] for e in batch], workdir, tag)
            if len(seg_paths) != len(batch):
                raise ValueError("切り分け数がセリフ数と一致しません")
            for entry, seg in zip(batch, seg_paths):
                run_cmd(["ffmpeg", "-y", "-i", seg, "-ar", "48000",
                         "-ac", "1", entry["out_wav"]],
                        label="バッチ音声変換")
                dur = audio_duration(entry["out_wav"])
                chunk_durs = allocate_chunk_durations(
                    entry["chunks"], dur)
                results[entry["idx"]] = (entry["out_wav"], chunk_durs, dur)
                sp = DIALOGUE_SPEAKERS[entry["speaker"]]
                log(f"シーン{entry['idx'] + 1} 音声: {sp['label']} "
                    f"Gemini TTS {model} / {sp['voice']} "
                    f"（バッチ{b_no + 1}、{dur:.2f}秒）")
            _TTS_BATCH_STATE["success"] += 1
            log(f"バッチTTS {b_no + 1}/{len(batches)}: "
                f"{len(batch)}セリフを1リクエストで合成・切り分け成功"
                f"（{model}）")
        except Exception as e:  # noqa: BLE001
            TTS_STATS["batch_fallbacks"] += 1
            _TTS_BATCH_STATE["failures"] += 1
            log(f"バッチTTS {b_no + 1}/{len(batches)} 失敗のため"
                f"従来方式へフォールバック: {str(e)[:200]}")
            if _TTS_BATCH_STATE["success"] == 0 and \
                    _TTS_BATCH_STATE["failures"] >= 3:
                _TTS_BATCH_STATE["disabled"] = True
                log("バッチTTSが連続失敗したため、この実行では"
                    "従来の1セリフ1リクエスト方式に切り替えます")
            for entry in batch:
                _individual(entry)
    log(f"TTS統計: リクエスト{TTS_STATS['requests']}回 / "
        f"バッチ{TTS_STATS['batches']}回 / "
        f"バッチフォールバック{TTS_STATS['batch_fallbacks']}回 / "
        f"単独合成{TTS_STATS['single_requests']}回")
    return results


def current_speaker_label():
    """history / クレジット用の話者名（実態に合わせる）。"""
    base = "Gemini TTS Algieba（ハック博士）/ Puck（ダラけ君）"
    if VOICEVOX_FALLBACK_SPEAKERS:
        return base + " / VOICEVOX:" + "・".join(VOICEVOX_FALLBACK_SPEAKERS)
    return base



def audio_duration(path):
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, text=True)
    if proc.returncode != 0:
        fail(f"ffprobe で長さを取得できませんでした: {path}")
    return float(proc.stdout.strip())


def make_se_files(workdir):
    """効果音5種をFFmpeg合成で作り分ける。"""
    out = {}

    pop = os.path.join(workdir, "se_pop.wav")
    run_cmd(["ffmpeg", "-y",
             "-f", "lavfi", "-i", "sine=frequency=1318.51:duration=0.05",
             "-f", "lavfi", "-i", "sine=frequency=1760.00:duration=0.09",
             "-filter_complex",
             "[0:a][1:a]concat=n=2:v=0:a=1,volume=0.5,afade=t=out:st=0.05:d=0.09[a]",
             "-map", "[a]", "-ar", "48000", pop], label="SE pop 生成")
    out["pop"] = pop

    question = os.path.join(workdir, "se_question.wav")
    run_cmd(["ffmpeg", "-y", "-f", "lavfi",
             "-i", "aevalsrc=sin(2*PI*(520*t+820*t*t)):d=0.30:s=48000",
             "-filter_complex", "[0:a]volume=0.42,afade=t=out:st=0.18:d=0.12[a]",
             "-map", "[a]", "-ar", "48000", question], label="SE question 生成")
    out["question"] = question

    idea = os.path.join(workdir, "se_idea.wav")
    run_cmd(["ffmpeg", "-y",
             "-f", "lavfi", "-i", "sine=frequency=1046.50:duration=0.42",
             "-f", "lavfi", "-i", "sine=frequency=1318.51:duration=0.35",
             "-f", "lavfi", "-i", "sine=frequency=1567.98:duration=0.28",
             "-filter_complex",
             "[1:a]adelay=70[d1];[2:a]adelay=140[d2];"
             "[0:a][d1][d2]amix=inputs=3:duration=longest:normalize=0,"
             "volume=0.5,afade=t=out:st=0.25:d=0.3[a]",
             "-map", "[a]", "-ar", "48000", idea], label="SE idea 生成")
    out["idea"] = idea

    shock = os.path.join(workdir, "se_shock.wav")
    run_cmd(["ffmpeg", "-y",
             "-f", "lavfi", "-i", "sine=frequency=68:duration=0.55",
             "-f", "lavfi", "-i", "anoisesrc=duration=0.18:color=white",
             "-filter_complex",
             "[0:a]volume='0.9*exp(-5*t)':eval=frame[low];"
             "[1:a]lowpass=f=320,volume='0.5*exp(-14*t)':eval=frame[noi];"
             "[low][noi]amix=inputs=2:duration=longest:normalize=0[a]",
             "-map", "[a]", "-ar", "48000", shock], label="SE shock 生成")
    out["shock"] = shock

    whoosh = os.path.join(workdir, "se_whoosh.wav")
    run_cmd(["ffmpeg", "-y", "-f", "lavfi", "-i", "anoisesrc=duration=0.32:color=white",
             "-filter_complex",
             "[0:a]highpass=f=700,lowpass=f=3800,volume=0.4,"
             "afade=t=in:st=0:d=0.10,afade=t=out:st=0.16:d=0.16[a]",
             "-map", "[a]", "-ar", "48000", whoosh], label="SE whoosh 生成")
    out["whoosh"] = whoosh

    # 処方箋コーナー専用ジングル（idea系の明るい3音メロディ）
    prescription = os.path.join(workdir, "se_prescription.wav")
    run_cmd(["ffmpeg", "-y",
             "-f", "lavfi", "-i", "sine=frequency=1318.51:duration=0.16",
             "-f", "lavfi", "-i", "sine=frequency=1567.98:duration=0.16",
             "-f", "lavfi", "-i", "sine=frequency=2093.00:duration=0.34",
             "-filter_complex",
             "[0:a][1:a][2:a]concat=n=3:v=0:a=1,volume=0.5,"
             "afade=t=out:st=0.42:d=0.24[a]",
             "-map", "[a]", "-ar", "48000", prescription],
            label="SE prescription 生成")
    out["prescription"] = prescription

    # カウントアップ中のカタカタ（短いクリックを等間隔に並べる）
    count_tick = os.path.join(workdir, "se_count_tick.wav")
    cmd = ["ffmpeg", "-y"]
    for _ in range(10):
        cmd += ["-f", "lavfi", "-i",
                "sine=frequency=2093.00:duration=0.035"]
    parts, labels = [], []
    for i in range(10):
        parts.append(f"[{i}:a]volume='0.55*exp(-60*t)':eval=frame,"
                     f"adelay={i * 190}[t{i}]")
        labels.append(f"[t{i}]")
    filt = ";".join(parts) + ";" + "".join(labels) + \
        "amix=inputs=10:duration=longest:normalize=0," \
        "apad=whole_dur=2.0[a]"
    cmd += ["-filter_complex", filt, "-map", "[a]", "-ar", "48000",
            count_tick]
    run_cmd(cmd, label="SE count_tick 生成")
    out["count_tick"] = count_tick

    # カウント到達時のドン！（低音＋倍音の減衰）
    count_done = os.path.join(workdir, "se_count_done.wav")
    run_cmd(["ffmpeg", "-y",
             "-f", "lavfi", "-i", "sine=frequency=98:duration=0.6",
             "-f", "lavfi", "-i", "sine=frequency=196:duration=0.6",
             "-f", "lavfi", "-i", "sine=frequency=392:duration=0.45",
             "-filter_complex",
             "[0:a]volume='1.25*exp(-6*t)':eval=frame[a0];"
             "[1:a]volume='0.70*exp(-8*t)':eval=frame[a1];"
             "[2:a]volume='0.45*exp(-10*t)':eval=frame[a2];"
             "[a0][a1][a2]amix=inputs=3:duration=longest:normalize=0,"
             "alimiter=limit=0.95[a]",
             "-map", "[a]", "-ar", "48000", count_done],
            label="SE count_done 生成")
    out["count_done"] = count_done

    # 棒グラフが伸びきった瞬間のポン！
    chart_pop = os.path.join(workdir, "se_chart_pop.wav")
    run_cmd(["ffmpeg", "-y", "-f", "lavfi",
             "-i", "aevalsrc=sin(2*PI*(620*t-900*t*t)):d=0.22:s=48000",
             "-filter_complex",
             "[0:a]volume='0.7*exp(-14*t)':eval=frame[a]",
             "-map", "[a]", "-ar", "48000", chart_pop],
            label="SE chart_pop 生成")
    out["chart_pop"] = chart_pop

    # 挫折・失敗のガーン！（下降する不協和音）
    fail_se = os.path.join(workdir, "se_fail.wav")
    run_cmd(["ffmpeg", "-y",
             "-f", "lavfi",
             "-i", "aevalsrc=sin(2*PI*(392*t-260*t*t)):d=0.7:s=48000",
             "-f", "lavfi",
             "-i", "aevalsrc=sin(2*PI*(370*t-245*t*t)):d=0.7:s=48000",
             "-filter_complex",
             "[0:a]volume='0.42*exp(-3.5*t)':eval=frame[a0];"
             "[1:a]volume='0.42*exp(-3.5*t)':eval=frame[a1];"
             "[a0][a1]amix=inputs=2:duration=longest:normalize=0[a]",
             "-map", "[a]", "-ar", "48000", fail_se],
            label="SE fail 生成")
    out["fail"] = fail_se
    return out

def make_segment(slide_png, audio_mp3, out_path, se_path=None):
    """静止スライド＋音声（＋任意で冒頭に効果音）のセグメント。"""
    duration = audio_duration(audio_mp3)
    total = duration + SCENE_PAD
    cmd = ["ffmpeg", "-y", "-loop", "1", "-i", slide_png, "-i", audio_mp3]
    if se_path:
        cmd += ["-i", se_path]
        filt = (f"[1:a]apad=pad_dur={SCENE_PAD}[n];[2:a]volume=0.5[se];"
                "[n][se]amix=inputs=2:duration=first:dropout_transition=0[a]")
    else:
        filt = f"[1:a]apad=pad_dur={SCENE_PAD}[a]"
    cmd += ["-filter_complex", filt, "-map", "0:v", "-map", "[a]",
            "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
            "-t", f"{total:.3f}", out_path]
    run_cmd(cmd, label="ffmpeg セグメント生成")
    return duration



def render_chart_frames(scene, idx, total, theme, section_title, workdir,
                        n_frames=48):
    """animated_chart 用の連番フレームと最終フレーム（ホールド用）を描く。"""
    frames_dir = os.path.join(workdir, f"frames_{idx:04d}")
    os.makedirs(frames_dir, exist_ok=True)
    for fi in range(n_frames):
        p = (fi + 1) / n_frames
        path = os.path.join(frames_dir, f"frame{fi:03d}.png")
        render_slide(scene, idx, total, theme, section_title, path, workdir,
                     chart_progress=p)
    hold = os.path.join(workdir, f"hold_{idx:04d}.png")
    render_slide(scene, idx, total, theme, section_title, hold, workdir,
                 chart_progress=1.0)
    return frames_dir, hold


def make_anim_segment(frames_dir, n_frames, hold_png, audio_path, out_path,
                      se_path=None, fps=15):
    """連番フレーム（約3.2秒）＋ホールド画像＋音声のセグメント。"""
    duration = audio_duration(audio_path)
    total = duration + SCENE_PAD
    anim_dur = n_frames / fps
    hold_dur = max(total - anim_dur, 0.1)
    cmd = ["ffmpeg", "-y", "-framerate", str(fps), "-i",
           os.path.join(frames_dir, "frame%03d.png"),
           "-loop", "1", "-i", hold_png, "-i", audio_path]
    filt = (f"[0:v]fps={FPS},format=yuv420p[v0];"
            f"[1:v]fps={FPS},trim=0:{hold_dur:.3f},format=yuv420p[v1];"
            "[v0][v1]concat=n=2:v=1:a=0[v];")
    if se_path:
        cmd += ["-i", se_path]
        filt += (f"[2:a]apad=pad_dur={SCENE_PAD}[n];[3:a]volume=0.5[se];"
                 "[n][se]amix=inputs=2:duration=first:dropout_transition=0[a]")
    else:
        filt += f"[2:a]apad=pad_dur={SCENE_PAD}[a]"
    cmd += ["-filter_complex", filt, "-map", "[v]", "-map", "[a]",
            "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
            "-t", f"{total:.3f}", out_path]
    run_cmd(cmd, label="アニメセグメント生成")
    return duration

# ---------------------------------------------------------------- フレーム単位レンダリング
def _heading_suppressed(scene, comp):
    """中央巨大文字・2分割見出しと左上小タイトルが衝突する構図では
    左上タイトルを出さない（2026-12-12 衝突バグ修正）。"""
    if comp in ("split", "prescription"):
        return True
    dtype = str(scene.get("diagram_type") or "").lower()
    if dtype in ("statement", "text") and (
            scene.get("statement") or scene.get("emphasis")):
        return True
    if comp == "closeup" and _closeup_variant(scene, 0) == "statement":
        return True
    # 中央大文字（statement/emphasis）に見出しが含まれる場合は
    # 左上タイトルを出さない（大見出し＋小タイトルの二重表示防止）
    heading = str(scene.get("heading") or "").strip()
    if heading:
        for key in ("statement", "emphasis"):
            big = str(scene.get(key) or "").strip()
            if big and (heading in big or big in heading):
                return True
    if scene.get("brand"):
        return True
    return False


def _draw_heading_for_comp(draw, scene, comp):
    if _heading_suppressed(scene, comp):
        return
    _draw_heading(draw, scene)


def render_scene_frame(base_img, scene, index, total, section_title, t,
                       duration, subtitle_text, theme="", workdir=".",
                       block_t=None, block_duration=None,
                       reveal_progress=None, overlay=True):
    """4レイアウトの全画面フレーム＋1行字幕を返す。

    話題ブロック内では代表シーンのキャンバス（図解・背景・モチーフ・
    見出し・構図）を維持し、block_t（ブロック開始からの秒数）で図解
    アニメーションだけを段階的に進める。話者・感情・吹き出し文は現在
    シーンのものを使うため、発話同期は崩れない。
    配色は統一パレット。強調・シリアス場面のみダークネイビー反転。
    overlay=False では見出し・字幕を描かず、カメラワーク後に呼び出し側
    が固定表示する（ズームで文字が切れないため）。
    """
    from PIL import Image, ImageDraw
    FRAME_TEXT_BOXES.clear()
    FRAME_TEXT_META.clear()
    FRAME_FIGURE_BOXES.clear()
    if scene.get("_block_canvas"):
        canvas = scene["_block_canvas"]
        merged = dict(scene)
        for k, v in canvas.items():
            merged[k] = v
        merged["heading"] = scene.get("_block_heading") or scene.get("heading")
        # 吹き出し文・強調は現在シーンのもの（発話者と同期させる）。
        # 数値・要点・ラベルも現在シーン指定があればそちらを優先する:
        # ブロック代表の古い値（例: 購入率3%）が後続シーン（30%）を
        # 上書きしてカウントアップが遅れるバグの修正。
        for k in ("inner_text", "surface_text", "emphasis", "speaker",
                  "emotion", "pose", "action", "prop", "statement",
                  "points", "items", "crowd_percent", "crowd_label",
                  "layers", "milestones", "chart_labels", "chart_values",
                  "chart_unit", "chart_metric", "chart_kind",
                  "compare_points", "a_label", "b_label", "numbers",
                  "map_points", "panels", "_timeline_alt"):
            if scene.get(k) not in (None, "", []):
                merged[k] = scene[k]
        scene = merged
    # 統一パレット／シリアス場面のみダークネイビー反転
    comp_pre = scene_composition(scene, index)
    try:
        apply_theme("dark_navy" if scene.get("_dark_scene")
                    and comp_pre not in ("split", "crowd", "prescription")
                    else "unified", quiet=True)
    except Exception:
        pass
    vt = t if block_t is None else block_t
    vdur = duration if block_duration is None else block_duration
    scene["_reveal_t"] = vt
    scene["_reveal_dur"] = vdur
    scene["_scene_t"] = t
    scene["_scene_dur"] = duration
    if reveal_progress is not None:
        scene["_reveal_progress"] = reveal_progress
    else:
        scene.pop("_reveal_progress", None)
    block_id = int(scene.get("_block_id", index))
    intro_phase = int(t // 2.5) % 2 if scene.get("_intro_cut") else 0
    scene["_intro_phase"] = intro_phase
    decor_seed = (block_id + 1 + VIDEO_VISUAL_SEED * 31
                  + (intro_phase * 17 if scene.get("_intro_cut") else 0))
    comp = scene_composition(scene, index)

    def _base_image():
        img0 = bg_image().convert("RGBA")
        if comp != "split":
            _pat = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
            draw_bg_pattern(ImageDraw.Draw(_pat, "RGBA"), block_id,
                            intro_phase)
            img0 = Image.alpha_composite(img0, _pat)
        return img0
    img = _base_image()
    draw = ImageDraw.Draw(img, "RGBA")
    try:
        if comp == "prescription":
            # カルテ側にタイトルがあるため見出しは二重表示しない
            pass
            _comp_prescription(img, draw, scene, index, vt)
            draw = ImageDraw.Draw(img, "RGBA")
        elif comp == "split":
            _comp_split(img, draw, scene, index, vt)
            if overlay:
                _draw_heading_for_comp(draw, scene, comp)
        else:
            if overlay:
                _draw_heading_for_comp(draw, scene, comp)
            _comp_variety(img, draw, scene, index, vt, vdur, workdir,
                          theme, comp)
            draw = ImageDraw.Draw(img, "RGBA")
    except Exception as e:  # noqa: BLE001
        # 描画例外でも投稿を止めない: data_hero→closeup の順で描き直す
        log(f"警告: レイアウト {comp} の描画に失敗したため"
            f"フォールバックします: {str(e)[:160]}")
        FRAME_TEXT_BOXES.clear()
        FRAME_TEXT_META.clear()
        FRAME_FIGURE_BOXES.clear()
        comp = "data_hero"
        img = _base_image()
        draw = ImageDraw.Draw(img, "RGBA")
        if overlay:
            _draw_heading_for_comp(draw, scene, comp)
        try:
            _comp_variety(img, draw, scene, index, vt, vdur, workdir,
                          theme, comp)
        except Exception:
            img = _base_image()
            draw = ImageDraw.Draw(img, "RGBA")
            comp = "closeup"
            if overlay:
                _draw_heading_for_comp(draw, scene, comp)
            _comp_variety(img, draw, scene, index, vt, vdur, workdir,
                          theme, comp)
        scene["_composition"] = comp
    if overlay:
        draw_subtitle(draw, subtitle_text)
    return img


def _camera_transform(img, zoom, focus_x=0.5, focus_y=0.48,
                      shake=(0, 0)):
    """ズーム＋フォーカス寄せ＋シェイクのカメラワーク（切り出し→拡大）。

    見出し・字幕は変換後に描くため、文字は切れず鮮明なまま。
    パンチズーム用に上限は1.28倍。シェイクは切り出し中心を
    数pxずらすだけなので画面端に空白は出ない。
    """
    from PIL import Image
    zoom = max(1.0, min(1.28, float(zoom)))
    if zoom <= 1.001 and not any(shake):
        return img
    if zoom <= 1.001:
        zoom = 1.02  # シェイク用の切り出し余白
    cw, ch = int(WIDTH / zoom), int(HEIGHT / zoom)
    cx = max(cw / 2, min(WIDTH - cw / 2,
                         focus_x * WIDTH + shake[0]))
    cy = max(ch / 2, min(HEIGHT - ch / 2,
                         focus_y * HEIGHT + shake[1]))
    box = (int(cx - cw / 2), int(cy - ch / 2),
           int(cx - cw / 2) + cw, int(cy - ch / 2) + ch)
    return img.crop(box).resize((WIDTH, HEIGHT), Image.BICUBIC)


def _pipe_frames_to_ffmpeg(frame_iter, n_frames, audio_path, se_path,
                           total_dur, out_path, label, ken_burns=0,
                           se_volume=0.55, pad_dur=None, se_events=None):
    """フレーム列（RGBA）を ffmpeg へパイプして音声付きセグメントにする。"""
    cmd = ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgba",
           "-s", f"{WIDTH}x{HEIGHT}", "-r", str(ANIM_FPS), "-i", "-",
           "-i", audio_path]
    # Ken Burns: ズームイン/アウト（約12%）。拡大してから
    # zoompanで切り出すため文字の鮮明さを保つ。
    # シーン本体はPillow側カメラワーク（字幕固定）を使うため通常は未使用。
    if ken_burns:
        total_out = max(2, int(total_dur * 24))
        if ken_burns > 0:
            zexpr = f"min(1.12,1+0.12*on/{total_out})"
        else:
            zexpr = f"max(1.0,1.12-0.12*on/{total_out})"
        vchain = (f"[0:v]fps=24,scale=2304:1296:flags=bicubic,"
                  f"zoompan=z='{zexpr}':x='iw/2-(iw/zoom/2)':"
                  f"y='ih/2-(ih/zoom/2)':d=1:s={WIDTH}x{HEIGHT}:fps=24,"
                  "format=yuv420p,settb=AVTB[v];")
    else:
        vchain = "[0:v]fps=24,format=yuv420p,settb=AVTB[v];"
    pad = SCENE_PAD if pad_dur is None else pad_dur
    # タイミング指定SE（カウントアップ到達・グラフ完成等）を
    # adelay で任意の時刻に重ねる。セリフを邪魔しない音量で渡すこと。
    events = [(pth, float(dly), float(vol))
              for pth, dly, vol in (se_events or [])
              if pth and os.path.exists(pth)]
    if se_path or events:
        labels = ["[n]"]
        parts = [f"[1:a]apad=pad_dur={pad}[n]"]
        input_idx = 2
        if se_path:
            cmd += ["-i", se_path]
            parts.append(f"[{input_idx}:a]volume={se_volume}[se]")
            labels.append("[se]")
            input_idx += 1
        for ei, (pth, dly, vol) in enumerate(events):
            cmd += ["-i", pth]
            delay_ms = max(0, int(dly * 1000))
            parts.append(
                f"[{input_idx}:a]adelay={delay_ms}|{delay_ms},"
                f"volume={vol}[ev{ei}]")
            labels.append(f"[ev{ei}]")
            input_idx += 1
        filt = (vchain + ";".join(parts) + ";" + "".join(labels) +
                f"amix=inputs={len(labels)}:duration=first:"
                "dropout_transition=0[a]")
    else:
        filt = (vchain + f"[1:a]apad=pad_dur={pad}[a]")
    cmd += ["-filter_complex", filt, "-map", "[v]", "-map", "[a]",
            "-r", "24", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "20",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
            "-t", f"{total_dur:.3f}", out_path]
    err_path = out_path + ".ffmpeg.log"
    with open(err_path, "wb") as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=err,
                                stderr=err)
        try:
            for img in frame_iter:
                proc.stdin.write(img.tobytes())
        except BrokenPipeError:
            pass
        finally:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
        proc.wait()
    if proc.returncode != 0:
        tail = ""
        try:
            with open(err_path, encoding="utf-8", errors="ignore") as f:
                tail = f.read()[-3000:]
        except OSError:
            pass
        fail(f"{label}が失敗しました:\n{tail}")
    try:
        os.remove(err_path)
    except OSError:
        pass


def make_anim_scene_segment(scene, idx, total, theme, section_title, workdir,
                            audio_path, chunks, chunk_durs, out_path,
                            se_path=None, pause_after=None,
                            se_volume_override=None):
    """1シーン分のアニメーション＋1行字幕＋音声セグメントを生成する。

    pause_after はセリフ後の無音（間）。同話者継続0.4秒・話者交代0.6秒を
    呼び出し側が指定する。字幕は音声区間内だけに表示し、間の間は
    最後の字幕を保持する。
    """
    duration = audio_duration(audio_path)
    pause = SCENE_PAUSE_SAME if pause_after is None else pause_after
    total_dur = duration + pause
    base = render_slide(scene, idx, total, theme, section_title, None,
                        workdir, anim_base=True)
    # 字幕チャンクの表示区間（音声実測に同期）
    spans = []
    t = 0.0
    for ci, chunk in enumerate(chunks):
        c_dur = chunk_durs[ci] if ci < len(chunk_durs) else 0.0
        disp = str(chunk.get("display_text") or "").replace("\n", "").strip()
        spans.append((t, t + c_dur + CHUNK_PAUSE, disp))
        t += c_dur + (CHUNK_PAUSE if ci < len(chunks) - 1 else 0)

    def subtitle_at(ft):
        cur = ""
        for start, end, disp in spans:
            if start <= ft < end:
                return disp
            if ft >= end and disp:
                cur = disp
        return cur

    n_frames = max(1, int(math.ceil(total_dur * ANIM_FPS)))

    block_offset = float(scene.get("_block_offset") or 0.0)
    block_dur = float(scene.get("_block_duration_est") or 0.0) or None

    # カメラワーク: ブロック単位で寄り/引き（10〜12%ズーム、
    # 下部セーフゾーンへ内容が入らない範囲）。
    # フォーカスは話者側（データ図解は中央）へ寄せ、見出し・字幕は
    # 変換後に固定表示して文字が切れないようにする。
    _bid = int(scene.get("_block_id", idx))
    _zoom_amt = 0.10 + ((_bid + VIDEO_VISUAL_SEED) % 3) * 0.01
    _push_in = ((_bid + VIDEO_VISUAL_SEED) % 2 == 0)
    _comp_now = scene_composition(scene, idx)
    _speaker_now = infer_speaker(scene, idx)
    # パンチズーム/シェイク判定: 叫び・ツッコミ・重要断言・衝撃データ
    _emo_now = infer_emotion(scene)
    _text_now = str(scene.get("display_text") or "")
    _punch = (_emo_now in ("shock", "angry")
              or any(w in _text_now for w in
                     ("ここが本番", "ここが重要", "結論", "実は逆",
                      "まさか", "えっ、ちょっと待って", "！？")))
    _shake = (_emo_now in ("shock", "angry", "sad")
              and any(w in _text_now for w in
                      ("絶望", "自己嫌悪", "衝撃", "最悪", "まさか",
                       "逆効果", "崩壊")))
    # トランジション: ブロック先頭（冒頭以外）は0.28秒スライドイン
    _transition = (int(scene.get("_block_index", 0)) == 0 and idx > 0
                   and not scene.get("brand"))
    # タイミングSE: カウントアップ/グラフ完成/失敗を演出時刻に合わせる
    _se_events = []
    _se_dir = workdir
    def _se_file(name):
        path = os.path.join(_se_dir, f"se_{name}.wav")
        return path if os.path.exists(path) else None
    _vtype_now = str(scene.get("visual_type") or "").lower()
    _dtype_now = str(scene.get("diagram_type") or "").lower()
    if int(scene.get("_block_index", 0)) == 0 and (
            _comp_now == "crowd" or _vtype_now in
            ("crowd_sim", "dynamic_chart", "animated_chart")
            or _dtype_now in ("chart", "number")):
        tick = _se_file("count_tick")
        done = _se_file("count_done")
        if tick:
            _se_events.append((tick, 0.12, 0.30))
        if done:
            _se_events.append(
                (done, max(0.5, min(duration - 0.25, 2.1)), 0.9))  # 到達アクセント強化
    if _dtype_now == "chart" or _vtype_now == "dynamic_chart":
        pop_done = _se_file("chart_pop")
        if pop_done and int(scene.get("_block_index", 0)) == 0:
            _se_events.append(
                (pop_done, max(0.5, min(duration - 0.2, 2.35)), 0.45))
    if _emo_now == "sad" and any(w in _text_now for w in
                                  ("挫折", "失敗", "絶望", "寝落ち",
                                   "やめてしま", "続かなかった")):
        fail_se = _se_file("fail")
        if fail_se:
            _se_events.append((fail_se, 0.08, 0.5))
    if _comp_now in ("data_hero", "crowd", "prescription"):
        _focus_target = 0.5
    elif _speaker_now == "darake":
        _focus_target = 0.47
    else:
        _focus_target = 0.53

    def frames():
        from PIL import ImageDraw
        for fi in range(n_frames):
            ft = fi / ANIM_FPS
            img = render_scene_frame(
                base, scene, idx, total, section_title,
                ft, duration, "", theme, workdir,
                block_t=block_offset + ft, block_duration=block_dur,
                overlay=False)
            if block_dur:
                prog = max(0.0, min(1.0, (block_offset + ft) / block_dur))
            else:
                prog = max(0.0, min(1.0, ft / max(total_dur, 0.1)))
            prog = prog * prog * (3 - 2 * prog)  # smoothstep
            zoom = 1.0 + _zoom_amt * (prog if _push_in else 1.0 - prog)
            if _punch:
                # 0.35秒で1.20倍まで寄り、1.1秒かけて1.08倍へ戻す
                if ft < 0.35:
                    pp = ft / 0.35
                    punch_zoom = 1.0 + 0.20 * (pp * pp * (3 - 2 * pp))
                elif ft < 1.45:
                    punch_zoom = 1.20 - 0.12 * ((ft - 0.35) / 1.1)
                else:
                    punch_zoom = 1.08
                zoom = max(zoom, punch_zoom)
            focus_x = 0.5 + (_focus_target - 0.5) * min(1.0, ft / 1.2)
            shake = (0, 0)
            if _shake and fi < 3:
                shake = [(14, -8), (-16, 7), (9, 4)][fi]
            img = _camera_transform(img, zoom, focus_x, 0.51,
                                    shake=shake)
            if _transition and ft < 0.28:
                # 右からスライドイン（見出し・字幕は後描きで固定）
                from PIL import Image as _PILImage
                pp = ft / 0.28
                ease = 1.0 - (1.0 - pp) ** 3
                dx = int((1.0 - ease) * 260)
                if dx > 0:
                    canvas = _PILImage.new("RGBA", (WIDTH, HEIGHT),
                                           BG_TOP + (255,))
                    canvas.paste(img, (dx, 0))
                    img = canvas
            draw = ImageDraw.Draw(img, "RGBA")
            heading_scene = dict(
                scene,
                heading=scene.get("_block_heading")
                or scene.get("heading"))
            heading_scene["_reveal_t"] = block_offset + ft
            heading_scene["_reveal_dur"] = block_dur or duration
            _draw_heading_for_comp(draw, heading_scene, _comp_now)
            draw_subtitle(draw, subtitle_at(ft))
            yield img

    emotion = infer_emotion(scene)
    se_volume = 0.85 if emotion in ("shock", "angry") else 0.55
    if se_volume_override is not None:
        se_volume = se_volume_override
    _pipe_frames_to_ffmpeg(frames(), n_frames, audio_path, se_path,
                           total_dur, out_path, "アニメセグメント生成",
                           ken_burns=0,
                           se_volume=se_volume, pad_dur=pause,
                           se_events=_se_events)
    return duration


def make_anim_chapter_segment(section_no, section_title, out_path, workdir):
    """章カードも棒人間アニメ＋装飾で動かす（1.5秒）。"""
    from PIL import ImageDraw
    base, (cx, ground, h, pose) = render_chapter_card(
        section_no, section_title, None, anim_base=True)
    se_path = os.path.join(workdir, "se_chapter.wav")
    if not os.path.exists(se_path):
        tmp_png = os.path.join(workdir, "_card_tmp.png")
        base.save(tmp_png)
        make_chapter_segment(tmp_png, os.path.join(workdir, "_card_tmp.mp4"),
                             workdir)  # 効果音ファイル生成を兼ねる
    _whoosh = os.path.join(workdir, "se_whoosh.wav")
    _chapter_events = [(_whoosh, 0.0, 0.4)] if os.path.exists(_whoosh) \
        else []
    action = _POSE_TO_ACTION.get(pose, "idle")
    n_frames = max(1, int(math.ceil(CARD_SECONDS * ANIM_FPS)))

    def frames():
        for fi in range(n_frames):
            ft = fi / ANIM_FPS
            from PIL import Image
            img = base.convert("RGBA")
            layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
            draw_bg_decorations(ImageDraw.Draw(layer, "RGBA"), ft,
                                section_no * 31)
            img = Image.alpha_composite(img, layer)
            draw = ImageDraw.Draw(img, "RGBA")
            draw_stick_anim(draw, cx - 300, ground, h, "question", ft,
                            flip=1, character="dara", face="question")
            draw_stick_anim(draw, cx + 300, ground, h, "point", ft,
                            flip=-1, character="hack", face="normal",
                            speaking=True)
            if ft < 0.30:
                # 章切替は下からスライドイン（0.3秒）
                pp = ft / 0.30
                ease = 1.0 - (1.0 - pp) ** 3
                dy = int((1.0 - ease) * 220)
                if dy > 0:
                    canvas = Image.new("RGBA", (WIDTH, HEIGHT),
                                       BG_TOP + (255,))
                    canvas.paste(img, (0, dy))
                    img = canvas
            yield img

    _pipe_frames_to_ffmpeg(frames(), n_frames, se_path, None,
                           CARD_SECONDS, out_path, "章カード生成",
                           se_events=_chapter_events)


def make_chapter_segment(card_png, out_path, workdir):
    """章タイトルカード (1.5秒) ＋切り替え効果音のセグメント。"""
    se_path = os.path.join(workdir, "se_chapter.wav")
    if not os.path.exists(se_path):
        run_cmd(["ffmpeg", "-y",
                 "-f", "lavfi", "-i", "sine=frequency=987.77:duration=0.12",
                 "-f", "lavfi", "-i", "sine=frequency=1318.51:duration=0.30",
                 "-filter_complex",
                 "[0:a][1:a]concat=n=2:v=0:a=1,volume=0.22,apad=pad_dur=2[a]",
                 "-map", "[a]", "-ar", "48000", "-t", str(CARD_SECONDS), se_path],
                label="章効果音生成")
    run_cmd(["ffmpeg", "-y", "-loop", "1", "-i", card_png, "-i", se_path,
             "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "20", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
             "-t", str(CARD_SECONDS), out_path], label="章カード生成")


def make_bgm_loop(out_path, workdir, mood="hope"):
    """16秒ループBGMを生成する（合成音源のみ・著作権問題なし）。

    mood="tense": 導入・問題提起用のマイナー調で疎らなプラック。
    mood="hope":  解決策・希望用のメジャー調で軽快なプラック。
    """
    if mood == "tense":
        chords = [
            [110.00, 220.00, 261.63, 329.63],   # Am
            [82.41, 164.81, 246.94, 329.63],    # Em
            [87.31, 174.61, 220.00, 261.63],    # F
            [82.41, 164.81, 207.65, 246.94],    # E
        ]
    else:
        chords = [
            [130.81, 261.63, 329.63, 392.00],   # C
            [98.00, 196.00, 246.94, 293.66],    # G
            [110.00, 220.00, 261.63, 329.63],   # Am
            [87.31, 174.61, 220.00, 349.23],    # F
        ]
    chord_files = []
    for ci, freqs in enumerate(chords):
        path = os.path.join(workdir, f"chord_{mood}_{ci}.wav")
        cmd = ["ffmpeg", "-y"]
        for f in freqs:
            cmd += ["-f", "lavfi", "-i", f"sine=frequency={f}:duration=4"]
        filt = ("[0:a][1:a][2:a][3:a]amix=inputs=4:duration=longest:normalize=0,"
                f"lowpass=f={900 if mood == 'hope' else 550},volume=0.55,"
                "afade=t=in:st=0:d=0.5,afade=t=out:st=3.5:d=0.5[a]")
        cmd += ["-filter_complex", filt, "-map", "[a]", "-ar", "48000", path]
        run_cmd(cmd, label=f"BGMコード{ci}生成")
        chord_files.append(path)
    pad = os.path.join(workdir, f"bgm_pad_{mood}.wav")
    cmd = ["ffmpeg", "-y"]
    for p in chord_files:
        cmd += ["-i", p]
    cmd += ["-filter_complex",
            "[0:a][1:a][2:a][3:a]concat=n=4:v=0:a=1[a]",
            "-map", "[a]", "-ar", "48000", pad]
    run_cmd(cmd, label="BGMパッド結合")

    if mood == "tense":
        # 疎らで低いプラック（緊迫・ミステリアス、2秒間隔）
        notes = [329.63, 0, 392.00, 0, 349.23, 0, 329.63, 246.94]
        step_ms, vol = 2000, 0.20
    else:
        # 前向き: 高い音域・1秒間隔で倍の密度＋音量増。切り替わりが
        # 聞き取れるよう tense と明確に差をつける（2026-12-12）。
        notes = [523.25, 659.25, 783.99, 1046.50,
                 987.77, 783.99, 659.25, 783.99,
                 587.33, 739.99, 880.00, 1174.66,
                 1046.50, 880.00, 783.99, 659.25]
        step_ms, vol = 1000, 0.26
    notes = [n if n else 55.0 for n in notes]
    cmd = ["ffmpeg", "-y"]
    for f in notes:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={f}:duration=0.6"]
    parts, labels = [], []
    for i in range(len(notes)):
        parts.append(f"[{i}:a]volume='{vol}*exp(-4*t)':eval=frame,"
                     f"adelay={i * step_ms}[p{i}]")
        labels.append(f"[p{i}]")
    filt = ";".join(parts) + ";" + "".join(labels) + \
        f"amix=inputs={len(notes)}:duration=longest:normalize=0,apad=whole_dur=16[pl]"
    cmd += ["-filter_complex", filt, "-map", "[pl]", "-ar", "48000",
            os.path.join(workdir, f"bgm_pluck_{mood}.wav")]
    run_cmd(cmd, label="BGMプラック生成")

    run_cmd(["ffmpeg", "-y", "-i", pad,
             "-i", os.path.join(workdir, f"bgm_pluck_{mood}.wav"),
             "-filter_complex",
             "[0:a][1:a]amix=inputs=2:duration=first:normalize=0[a]",
             "-map", "[a]", "-ar", "48000", "-t", "16", out_path],
            label="BGMループ完成")

def bgm_mood_for_section(section_no):
    """セクション→BGMムード。解決策（第6ブロック=section5）以降は希望側。"""
    return "hope" if int(section_no or 0) >= 5 else "tense"


def make_bgm_timeline(out_path, workdir, spans, total_dur):
    """セクション区間ごとにBGMを切り替え、2秒クロスフェードでつなぐ。

    spans: [(開始秒, 長さ秒, section_no), ...]（時系列順）。
    連続する同ムード区間はまとめる。失敗時は単一ループに落とす。
    """
    merged = []
    for start, dur, sec_no in spans:
        mood = bgm_mood_for_section(sec_no)
        if merged and merged[-1][2] == mood:
            merged[-1] = (merged[-1][0],
                          merged[-1][1] + dur, mood)
        else:
            merged.append((start, dur, mood))
    if not merged:
        merged = [(0.0, total_dur, "tense")]
    log("BGMムード区間: " + " / ".join(
        f"{start:.0f}s〜{start + dur:.0f}s {mood}"
        for start, dur, mood in merged))
    loops = {}
    for mood in {m for _, _, m in merged}:
        path = os.path.join(workdir, f"bgm_loop_{mood}.wav")
        make_bgm_loop(path, workdir, mood=mood)
        loops[mood] = path
    if len(merged) == 1:
        run_cmd(["ffmpeg", "-y", "-stream_loop", "-1", "-i",
                 loops[merged[0][2]], "-t", f"{total_dur:.3f}",
                 "-ar", "48000", out_path], label="BGMタイムライン生成")
        return out_path
    cross = 2.0
    cmd = ["ffmpeg", "-y"]
    for _, _, mood in merged:
        cmd += ["-stream_loop", "-1", "-i", loops[mood]]
    parts = []
    for i, (_, dur, _) in enumerate(merged):
        seg_dur = dur + (cross if i < len(merged) - 1 else 0)
        parts.append(f"[{i}:a]atrim=0:{seg_dur:.3f},"
                     f"asetpts=PTS-STARTPTS[s{i}]")
    filt = ";".join(parts)
    prev = "s0"
    for i in range(1, len(merged)):
        out_label = "bgm" if i == len(merged) - 1 else f"x{i}"
        filt += (f";[{prev}][s{i}]acrossfade=d={cross}:c1=tri:c2=tri"
                 f"[{out_label}]")
        prev = out_label
    cmd += ["-filter_complex", filt, "-map", "[bgm]",
            "-t", f"{total_dur:.3f}", "-ar", "48000", out_path]
    run_cmd(cmd, label="BGMタイムライン生成（クロスフェード）")
    return out_path


# ---------------------------------------------------------------- 字幕 (SRT)
def split_phrases(text, max_len=20):
    """字幕用フレーズ分割（文節・数字＋単位を割らない共通ロジック）。"""
    return split_subtitle_chunks(text)

def srt_time(sec):
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"



# ---------------------------------------------------------------- OAuth期限切れ対策
class OAuthReauthRequired(RuntimeError):
    """refresh token失効（invalid_grant等）で再認証が必要な失敗。

    通常のアップロード失敗と区別するための専用例外。
    """


OAUTH_REAUTH_INSTRUCTIONS = (
    "OAuthトークン期限切れのため再認証が必要です。\n"
    "OAuth同意画面がテストモードの場合、refresh tokenは約7日で失効します。\n"
    "再認証手順:\n"
    "1. https://developers.google.com/oauthplayground/ を開く\n"
    "2. 右上の歯車から「Use your own OAuth credentials」を有効にし、"
    "GitHub Secretsの YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET と同じ値を入力\n"
    "3. スコープに https://www.googleapis.com/auth/youtube.upload を指定して"
    "チャンネル所有アカウントで認可する\n"
    "4. 「Exchange authorization code for tokens」でrefresh tokenを取得する\n"
    "5. GitHubリポジトリの Settings > Secrets and variables > Actions で"
    " YOUTUBE_REFRESH_TOKEN を新しい値に更新する\n"
    "6. Actionsからワークフローを手動実行して投稿が再開するか確認する\n"
    "恒久対策: Google Cloud ConsoleのOAuth同意画面を「本番（In production）」に"
    "公開すると7日失効は起きなくなります。"
)


def is_oauth_reauth_error(error):
    """invalid_grant等の「再認証が必要」な失敗かどうかを判定する。"""
    text = str(error).lower()
    return any(k in text for k in (
        "invalid_grant",
        "token has been expired or revoked",
        "token has been revoked",
        "refresh token is expired",
        "refresh token expired",
    ))


def report_oauth_reauth_required(context, error, history=None):
    """再認証が必要な旨をログ・Actionsサマリ・historyエラー記録に出す。"""
    msg = (f"【要対応】OAuthトークン期限切れのため再認証が必要です"
           f"（{context}）: {error}\n{OAUTH_REAUTH_INSTRUCTIONS}")
    log(msg)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as f:
                f.write("## ⚠️ OAuthトークン期限切れのため再認証が必要です\n\n")
                f.write(f"- 発生箇所: {context}\n- エラー: `{error}`\n\n")
                f.write(OAUTH_REAUTH_INSTRUCTIONS.replace("\n", "  \n") + "\n")
        except Exception as e:  # noqa: BLE001
            log(f"ジョブサマリへの書き込みをスキップ: {str(e)[:120]}")
    if history is not None:
        history.setdefault("errors", []).append({
            "at": datetime.now(timezone.utc).isoformat(),
            "type": "oauth_reauth_required",
            "context": context,
            "error": str(error)[:500],
            "action": "OAuth Playgroundでyoutube.uploadスコープのrefresh tokenを"
                      "再取得し、GitHub SecretsのYOUTUBE_REFRESH_TOKENを更新",
        })
    return msg


# ---------------------------------------------------------------- YouTube投稿
def build_youtube():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    client_id = os.environ.get("YOUTUBE_CLIENT_ID")
    client_secret = os.environ.get("YOUTUBE_" + "CLIENT_SECRET")
    refresh_token = os.environ.get("YOUTUBE_" + "REFRESH_TOKEN")
    if not (client_id and client_secret and refresh_token):
        fail("YouTube 認証情報 (CLIENT_ID / CLIENT_SECRET / REFRESH_TOKEN) が不足しています")
    creds = Credentials(token=None, refresh_token=refresh_token,
                        token_uri="https://oauth2.googleapis.com/token",
                        client_id=client_id, client_secret=client_secret,
                        scopes=["https://www.googleapis.com/auth/youtube.upload"])
    # アップロード前に必ず一度リフレッシュを走らせ、期限切れ
    # （テストモードの7日失効等）を制作前に検知する。token=None のため
    # ここで確実にリフレッシュが実行される。
    try:
        from google.auth.transport.requests import Request
        creds.refresh(Request())
        log("YouTube OAuthトークンのリフレッシュに成功しました")
    except Exception as e:  # noqa: BLE001
        if is_oauth_reauth_error(e):
            raise OAuthReauthRequired(
                f"OAuthトークン期限切れのため再認証が必要です: {e}\n"
                + OAUTH_REAUTH_INSTRUCTIONS) from e
        # 一時的なネットワークエラー等は、API呼び出し時の自動リフレッシュに
        # 委ねて続行する（再認証が必要な失敗とは区別する）。
        log(f"OAuth事前リフレッシュに失敗（API呼び出し時に再試行されます）: "
            f"{str(e)[:160]}")
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload_video(video_path, thumb_path, data):
    from googleapiclient.http import MediaFileUpload

    youtube = build_youtube()

    def _do_upload(with_synthetic_flag):
        status_obj = {"privacyStatus": UPLOAD_PRIVACY,
                      "selfDeclaredMadeForKids": False}
        if UPLOAD_PUBLISH_AT:
            # 予約投稿: private のまま指定時刻（ISO8601）に自動公開
            status_obj["publishAt"] = UPLOAD_PUBLISH_AT
        if with_synthetic_flag:
            # AI合成メディアであることの自動開示
            status_obj["containsSyntheticMedia"] = True
        body = {
            "snippet": {
                "title": data.get("title", ""),
                "description": data.get("description", ""),
                "tags": data.get("tags", []),
                "categoryId": "27",
            },
            "status": status_obj,
        }
        media = MediaFileUpload(video_path, mimetype="video/mp4",
                                chunksize=8 * 1024 * 1024, resumable=True)
        request = youtube.videos().insert(part="snippet,status", body=body,
                                          media_body=media)

        def _upload():
            response = None
            while response is None:
                st, response = request.next_chunk()
                if st:
                    log(f"アップロード中: {int(st.progress() * 100)}%")
            return response

        return with_retry(_upload, tries=3, delay=15,
                          label="YouTube アップロード",
                          fatal=is_oauth_reauth_error)

    try:
        response = _do_upload(True)
    except OAuthReauthRequired:
        raise
    except Exception as e:
        if is_oauth_reauth_error(e):
            raise OAuthReauthRequired(
                f"OAuthトークン期限切れのため再認証が必要です: {e}\n"
                + OAUTH_REAUTH_INSTRUCTIONS) from e
        if "containsSyntheticMedia" in str(e):
            log("containsSyntheticMedia が受理されなかったため、"
                "フラグなしで再試行します")
            response = _do_upload(False)
        elif UPLOAD_PUBLISH_AT and "publishAt" in str(e):
            # 予約投稿が受理されない場合は private のまま上げ、
            # 明朝の手動公開切替に回す（公開時刻前に出さない）
            log("publishAt が受理されなかったため、private のまま"
                "アップロードします（明朝に手動で公開切替が必要）")
            globals()["UPLOAD_PUBLISH_AT"] = None
            response = _do_upload(True)
        else:
            raise
    video_id = response.get("id")
    log(f"アップロード完了: video_id={video_id}")

    if thumb_path and os.path.exists(thumb_path):
        def _thumb():
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(thumb_path, mimetype="image/png"),
            ).execute()
        with_retry(_thumb, tries=3, delay=10, label="サムネイル設定")
        log("サムネイルを設定しました")
    return video_id



# ---------------------------------------------------------------- 実尺ガード（8分未満防止）
def _pause_after_scene(scenes, idx):
    """シーン後の間（話者交代0.6秒 / 同話者継続0.4秒）。制作ループと共通。"""
    scene = scenes[idx]
    next_scene = scenes[idx + 1] if idx + 1 < len(scenes) else None
    if next_scene is not None and int(
            next_scene.get("section", 0) or 0) == int(
            scene.get("section", 0) or 0) and \
            infer_speaker(next_scene, idx + 1) != infer_speaker(scene, idx):
        return SCENE_PAUSE_CHANGE
    return SCENE_PAUSE_SAME


def _total_video_seconds(scenes, audio_durs):
    """音声実測＋間＋章カードの総尺（秒）。audio_durs は id(scene)->秒。"""
    sections_seen = []
    for s in scenes:
        sec_no = s.get("section", 0)
        if sec_no not in sections_seen:
            sections_seen.append(sec_no)
    total = max(0, len(sections_seen) - 1) * CARD_SECONDS
    for idx, scene in enumerate(scenes):
        total += audio_durs.get(id(scene), 0.0)
        total += _pause_after_scene(scenes, idx)
    return total


def _chunk_display_text(text, size=16):
    """補足セリフを字幕チャンク（文節目安16字）に割る。"""
    chunks = []
    for sent in split_sentences(text) or [text]:
        rest = sent
        while len(rest) > size:
            cut = size
            for sep in "、・":
                pos = rest.rfind(sep, 6, size + 1)
                if pos >= 6:
                    cut = pos + 1
                    break
            chunks.append(rest[:cut])
            rest = rest[cut:]
        if rest:
            chunks.append(rest)
    return [{"display_text": c, "tts_text": c} for c in chunks if c]


_SUPPLEMENT_QA = [
    ("でも俺、三日坊主になったらどうするんですか？",
     "大丈夫。途切れた日は失敗じゃなくて、脳が新しい回路を作っている"
     "途中の証拠だよ。大事なのは翌日に同じ5分をもう一度やること。"
     "完璧な連続記録より、戻ってくる回数の方が脳には効くんだ。"),
    ("急に邪魔が入って5分取れなかったら？",
     "その日は1分だけでもいい。ゼロと1分は脳にとって全然違う。"
     "始める合図を守ることが目的だから、短くても実行した事実が"
     "次の日のハードルを下げてくれるよ。"),
    ("忙しくて疲れてる日は、正直やりたくないです…",
     "そういう日こそ仕組みの出番だよ。気合で乗り切ろうとすると"
     "脳は全力で抵抗する。でも5分だけ、と決まっていれば"
     "抵抗する理由がなくなる。疲れた日用に小さく始めるのがコツだね。"),
    ("やっても効果を感じなかったら、やめたくなりそうです",
     "効果は最初の1週間は見えにくいものだよ。脳の回路が変わる前に"
     "諦めるのが一番もったいない。まずは2週間、やったかどうかだけを"
     "記録して。変化は後からまとめてやってくるから。"),
    ("周りに宣言した方が続くんじゃないですか？",
     "宣言で満足してしまうと、脳はもう達成した気分になってしまう。"
     "だから静かに5分だけやって、終わった事実を自分で確認する方が"
     "長続きするんだよ。"),
    ("完璧にできない日があると、全部ダメな気がします",
     "完璧主義は脳のバグそのものだね。60点の日も記録に残せば、"
     "1ヶ月後には大きな差になる。ゼロの日を作らないことが"
     "一番の近道だよ。"),
]


def _supplement_template_scenes(data, need_chars, start_pair=0):
    """Gemini補足生成が使えない場合の定型Q&A掛け合い（解決策の範囲内）。"""
    solution = str(data.get("prescription") or data.get("solution")
                   or "5分だけ環境を変える")
    scenes = []
    total = 0
    pair_idx = start_pair
    while total < need_chars and len(scenes) < 16:
        q, a = _SUPPLEMENT_QA[pair_idx % len(_SUPPLEMENT_QA)]
        pair_idx += 1
        if pair_idx == start_pair + 1:
            a = a + f"今日の処方は「{solution}」。まずはそれだけでいいんだ。"
        for speaker, text, emotion, heading in (
                ("darake", q, "sad", "でも心配…"),
                ("hack", a, "idea", "大丈夫な理由")):
            scenes.append({
                "speaker": speaker, "emotion": emotion,
                "heading": heading, "visual_type": "mystery_reveal",
                "diagram_type": "text", "statement": heading,
                "points": [solution[:18]],
                "se_type": "question" if speaker == "darake" else "idea",
                "pose": "troubled" if speaker == "darake" else "idea",
                "action": "tired" if speaker == "darake" else "point",
                "prop": "sweat" if speaker == "darake" else "bulb",
                "motif": data.get("motif") or "brain",
                "supplement": True,
                "chunks": _chunk_display_text(text),
            })
            total += len(text)
    return scenes


def _make_supplement_scenes(data, need_chars, round_no=0):
    """不足尺を埋める補足Q&A掛け合いを生成する（B7形式）。

    既存の解決策の範囲内のみ。新ノウハウ・新実験は禁止。
    Gemini生成に失敗・不足した場合は定型Q&Aで補う。
    """
    solution = str(data.get("solution") or data.get("prescription")
                   or "5分でできる1アクション")
    scenes = []
    try:
        api_key = os.environ.get("GEMINI_API_KEY")
        if api_key:
            from google import genai
            client = genai.Client(api_key=api_key)
            prompt = (
                "YouTube掛け合い台本の補足シーンを作ってください。\n"
                f"テーマ: {data.get('theme', '')} / 結論: "
                f"{data.get('core_message', '')}\n"
                f"唯一の解決策: {solution}\n"
                "ダラけ君（視聴者代表、1人称は俺）が挫折への不安・反論を"
                "代弁し、ハック博士（1人称は私）が解決策の範囲内で"
                "対処法を答えるQ&A掛け合いを書くこと。"
                "新しい対策・新しい実験・新しいデータは絶対に追加しないこと。"
                "定型フレーズ（個人的には/正直、私は/私なら）は禁止。"
                f"セリフ合計は約{need_chars}文字、"
                f"{max(2, int(need_chars / 40))}シーン前後。"
                "各シーンは speaker（博士2〜3連続の解説にダラけ君の"
"短い相槌・ツッコミを挟む自然なリズム。機械的な交互は"
"禁止）、emotion、"
                "heading（10文字以内）、chunks（display_text 12〜18文字と"
                "tts_text 読みのペア）を持つこと。\n"
                '出力はJSONのみ: {"scenes": [...]}')
            result = _gemini_json(client, prompt)
            for sc in result.get("scenes") or []:
                if not isinstance(sc, dict):
                    continue
                sc.setdefault("visual_type", "mystery_reveal")
                sc.setdefault("diagram_type", "text")
                sc.setdefault("statement",
                              str(sc.get("heading") or "挫折対策")[:24])
                sc.setdefault("points", [solution[:18]])
                sc.setdefault("se_type", "pop")
                sc.setdefault("pose", "think")
                sc.setdefault("action", "idle")
                sc.setdefault("prop", "none")
                sc.setdefault("motif", data.get("motif") or "brain")
                sc["supplement"] = True
                normalize_chunks(sc)
                if sc.get("display_text"):
                    scenes.append(sc)
    except Exception as e:  # noqa: BLE001
        log(f"補足掛け合いのGemini生成に失敗（定型で補います）: "
            f"{str(e)[:120]}")
        scenes = []
    got_chars = sum(len(s.get("display_text", "")) for s in scenes)
    if got_chars < need_chars:
        scenes.extend(_supplement_template_scenes(
            data, need_chars - got_chars, start_pair=round_no * 2))
    return scenes


# ---------------------------------------------------------------- 台本ストック選択
def _oldest_stock(stock, status):
    """指定statusの台本のうち一番古いもの（created_at順、同点は登録順）。"""
    cands = [(i, e) for i, e in enumerate(stock) if e.get("status") == status]
    if not cands:
        return None
    cands.sort(key=lambda t: (str(t[1].get("created_at") or ""), t[0]))
    return cands[0][1]


def select_stock_entry(stock):
    """今回動画化する台本を選ぶ。(entry, auto_approved) を返す。

    1. 承認済み（approved）があれば一番古いものを優先（従来通り）。
    2. approved が0本でレビュー待ち（draft）があれば、一番古いdraftを
       自動承認扱いで使う（2026-12-11 ユーザー指示の安全フォールバック。
       投稿を止めないため）。entryに auto_approved を記録し status も
       approved に進めるので、制作が失敗しても次回同じ台本で再試行され、
       台本レビュー側との状態ずれも history を正として追える。
    3. どちらも無ければ (None, False)（呼び出し側で新規ドラフト生成）。
    """
    entry = _oldest_stock(stock, "approved")
    if entry is not None:
        return entry, False
    # length_ng（文字数下限未満）台本は自動承認しない（8分未満防止）。
    # 本人がレビューで承認した場合は approved として通常通り使われる。
    _drafts = [e for e in stock
               if e.get("status") == "draft"
               and not e.get("length_ng")
               and not (e.get("data") or {}).get("length_ng")
               and not e.get("repetition_ng")
               and not (e.get("data") or {}).get("repetition_ng")]
    entry = _oldest_stock(_drafts, "draft")
    if entry is not None:
        entry["status"] = "approved"
        entry["auto_approved"] = True
        entry["auto_approved_at"] = datetime.now(timezone.utc).isoformat()
        entry["auto_approved_reason"] = (
            "承認済み台本が0本のため、レビュー待ち最古台本を自動承認")
        log(f"承認済み台本が0本のため、レビュー待ち最古台本を"
            f"自動承認して投稿します: {entry.get('theme', '')}")
        return entry, True
    return None, False


def draft_stock_count(stock):
    return sum(1 for e in stock if e.get("status") == "draft")


def bulk_draft_capacity(stock, requested):
    """一括生成で実際に生成してよい本数（draft上限14本を超えない）。"""
    room = max(0, DRAFT_STOCK_LIMIT - draft_stock_count(stock))
    return min(max(0, int(requested or 0)), room)


def next_stock_id(stock, history=None):
    """新しい台本ID。既存＋削除済みIDの最大番号+1（削除したIDを再利用しない）。"""
    nums = []
    entries = list(stock) + list((history or {}).get("removed_stock") or [])
    for e in entries:
        m = re.fullmatch(r"stock-(\d+)", str(e.get("id") or ""))
        if m:
            nums.append(int(m.group(1)))
    return f"stock-{(max(nums) + 1) if nums else 1:03d}"


# ---------------------------------------------------------------- 音声クレジット
def strip_voice_credit(description):
    """概要欄から古い音声クレジット行（音声:… / VOICEVOX含む行）を除く。"""
    lines = [ln for ln in (description or "").splitlines()
             if not ln.strip().startswith("音声:")
             and "VOICEVOX" not in ln]
    return "\n".join(lines).rstrip()


def apply_voice_credit(description, fallback_speakers=None):
    """概要欄の音声クレジットを実際の音声エンジンに合わせて付ける。

    Gemini TTS（Puck/Algieba）で全セリフ生成できた場合はVOICEVOX
    クレジットを入れない。VOICEVOXフォールバックを1シーンでも使った
    場合のみ、実際に使ったキャラクター名のクレジットを末尾に追記する。
    """
    desc = strip_voice_credit(description)
    speakers = list(dict.fromkeys(fallback_speakers or []))
    if speakers:
        credit = "音声: VOICEVOX:" + "、".join(speakers)
        desc = (desc + "\n\n" + credit) if desc else credit
    return desc


# ---------------------------------------------------------------- メイン
def main():
    global CUR_SPEAKER_ID
    log("=== auto-kaisetsu-youtube v8 開始 ===")
    log(f"プライバシー設定: {VIDEO_PRIVACY} / 音声: Gemini TTS "
        "Algieba（ハック博士）× Puck（ダラけ君）掛け合い"
        "（失敗時 VOICEVOX）")

    history = load_history()
    # 一回限りスキップ（2026-12-12朝の定期実行のみ。ユーザー指示
    # 2026-12-11 18:29 JST）。台本生成専用モード（未処理
    # stock_request あり）は投稿ではないのでスキップしない。
    pending_count, _pending_id = pending_stock_request(history)
    if pending_count <= 0 and should_skip_one_off_morning():
        _now_jst = datetime.now(timezone.utc).astimezone(JST)
        _slot = "evening" if _now_jst.hour >= 12 else "morning"
        log(f"=== ユーザーの指示で一回限りスキップ: 2026-12-12"
            f"{'夜' if _slot == 'evening' else '朝'}の定期実行のため、"
            "動画制作・投稿を行わず終了します ===")
        skips = history.setdefault("scheduled_skips", [])
        if not any(isinstance(x, dict) and x.get("date") == "2026-12-12"
                   and x.get("slot") == _slot for x in skips):
            skips.append({
                "date": "2026-12-12",
                "slot": _slot,
                "reason": ("ユーザーの指示で今夜は20:00開始に変更"
                           "（2026-12-12 17:41 JST）"
                           if _slot == "evening" else
                           "ユーザーの指示で明朝のみ自動投稿なし"
                           "（2026-12-11 18:29 JST）"),
                "skipped_at": datetime.now(timezone.utc).isoformat(),
            })
            try:
                save_history(history)
            except Exception as e:  # noqa: BLE001
                log(f"スキップ記録の保存に失敗（終了は継続）: "
                    f"{str(e)[:120]}")
        return

    workdir = tempfile.mkdtemp(prefix="kaisetsu_")
    log(f"作業ディレクトリ: {workdir}")
    setup_fonts(workdir)
    se_files = make_se_files(workdir)
    # 企画キュー: historyスナップショットとファイルの新しい方を正とし、
    # approved残数が10本以下なら未選定pendingを破棄して新規100本に入れ替える
    # （失敗しても本処理は止めない。結果はhistoryに記録される）
    try:
        _queue = resolve_topics_queue(history)
        maybe_refill_topics(history, queue=_queue)
        save_history(history)
    except Exception as e:  # noqa: BLE001
        log(f"企画キュー解決/リセットをスキップ（続行）: {str(e)[:160]}")
    past_themes = [v.get("theme", "") for v in history.get("videos", [])]
    log(f"過去テーマ数: {len(past_themes)}")

    # 過去動画の再生数を最新化（失敗しても続行）
    try:
        refresh_view_counts(build_youtube(), history)
    except OAuthReauthRequired as e:
        # トークン失効時は動画を作っても投稿できないため、制作前に
        # 分かりやすく止めて再認証手順を通知する。
        report_oauth_reauth_required("再生数更新前のOAuth確認", e, history)
        save_history(history)
        raise
    except Exception as e:
        log(f"再生数更新をスキップ（続行）: {str(e)[:120]}")

    # --- 台本ストック方式 ---
    # 承認済みストックがあればそれを本番化する。承認済みが0本でも
    # レビュー待ち（draft）があれば最古draftを自動承認して投稿を止めない。
    # どちらも無い回だけ台本を1本生成してストックに積む。
    # レビュー待ち上限は14本（7日分）。一括生成も上限を超えない。
    stock = history.setdefault("stock", [])
    recent = list(history.get("videos", [])) + [
        {"sub_topic": s.get("sub_topic"), "intro_type": s.get("intro_type"),
         "theme": s.get("theme", "")}
        for s in stock if s.get("status") in ("draft", "approved")]
    avoid_topics = [v.get("sub_topic") for v in recent[-2:]
                    if v.get("sub_topic")]
    avoid_intros = [v.get("intro_type") for v in recent[-3:]
                    if v.get("intro_type")]
    all_themes = past_themes + [s.get("theme", "") for s in stock
                                if s.get("status") in ("draft", "approved")]

    # --- ストック一括生成モード ---
    # history.json に "stock_request": N がある回、または未処理の
    # stock_request.json（{"id": ..., "count": N}）がある回は、動画生成を
    # せず台本ドラフトをN本生成してストックに積んで終了する。
    # stock_request.json は処理済みIDを history に記録して二重実行を防ぐ。
    stock_request, stock_request_id = pending_stock_request(history)
    # 未処理の stock_request がある回は生成専用モード: 承認済み台本が
    # あっても動画化・投稿はせず、台本ドラフト生成だけ行って終了する
    # （2026-12-11 ユーザー指示。今夜19:00の承認済み台本を前倒し投稿
    # せずに、レビュー待ちストックを14本まで事前生成するため）。
    # stock_request は手動生成専用。定期実行（07:00/19:00）で未処理の
    # まま残っていた場合もこの回は生成のみになる点に注意（処理済みIDを
    # history に記録するので次回以降は通常動作に戻る）。
    has_approved = any(s.get("status") == "approved" for s in stock)
    if isinstance(stock_request, int) and stock_request > 0:
        log("=== 台本生成専用モード（stock_request未処理）: "
            "今回は動画化・投稿しません"
            + ("。承認済み台本は次回実行用に保持します" if has_approved
               else "") + " ===")
        capacity = bulk_draft_capacity(stock, stock_request)
        if capacity < stock_request:
            log(f"レビュー待ち上限{DRAFT_STOCK_LIMIT}本のため、一括生成を"
                f"{stock_request}本→{capacity}本に制限します"
                f"（現在のレビュー待ち {draft_stock_count(stock)}本）")
        stock_request = capacity
        log(f"ストック一括生成モード: {stock_request}本生成します")
        for i in range(stock_request):
            recent = list(history.get("videos", [])) + [
                {"sub_topic": s.get("sub_topic"),
                 "intro_type": s.get("intro_type"),
                 "angle_type": s.get("angle_type"),
                 "theme": s.get("theme", "")}
                for s in stock if s.get("status") in ("draft", "approved")]
            avoid_topics = [v.get("sub_topic") for v in recent[-2:]
                            if v.get("sub_topic")]
            avoid_intros = [v.get("intro_type") for v in recent[-3:]
                            if v.get("intro_type")]
            avoid_angles = [v.get("angle_type") for v in recent[-2:]
                            if v.get("angle_type")]
            all_themes = past_themes + [
                s.get("theme", "") for s in stock
                if s.get("status") in ("draft", "approved")]
            angle, sub_topic = choose_angle_topic(history)
            if angle in avoid_angles:
                cand = [a for a in ANGLES if a not in avoid_angles]
                if cand:
                    angle = cand[0]
            if sub_topic in avoid_topics:
                cand = [t for t in SUB_TOPICS if t not in avoid_topics]
                if cand:
                    sub_topic = cand[0]
            topic = pick_topic(history)
            if topic and topic.get("sub_topic") in SUB_TOPICS:
                sub_topic = topic["sub_topic"]
            log(f"ストック生成 {i + 1}/{stock_request}: {angle} / "
                f"悩みテーマ: {sub_topic} / 企画: "
                f"{topic.get('label', '') if topic else 'なし'} "
                f"{topic.get('title', '') if topic else ''}")
            new_data = generate_script(all_themes, angle, sub_topic,
                                       avoid_topics, avoid_intros,
                                       topic=topic)
            mark_topic_used(history, topic)
            stock.append({
                "id": next_stock_id(stock, history),
                "status": "draft",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "angle_type": angle,
                "sub_topic": sub_topic,
                "intro_type": new_data.get("intro_type", ""),
                "theme": new_data.get("theme", ""),
                "title": new_data.get("title", ""),
                "topic_id": new_data.get("topic_id"),
                "length_ng": bool(new_data.get("length_ng")),
                "data": new_data,
            })
            save_history(history)
            log(f"台本をストックに追加: {new_data.get('theme', '')}")
        history.pop("stock_request", None)
        if stock_request_id:
            history["stock_request_done"] = stock_request_id
        save_history(history)
        log("ストック一括生成が完了しました（今回は動画生成しません）")
        return

    stock_entry, auto_approved = select_stock_entry(stock)
    # 一回限り予約投稿フラグ: 対象stock_idが一致し未処理のときだけ
    # private＋publishAt にする（通常実行は public のまま）
    global UPLOAD_PRIVACY, UPLOAD_PUBLISH_AT, PUBLISH_REQUEST_ID
    if stock_entry is not None and os.path.exists("publish_request.json"):
        try:
            with open("publish_request.json", encoding="utf-8") as _f:
                _preq = json.load(_f)
            if (_preq.get("stock_id") == stock_entry.get("id")
                    and _preq.get("id")
                    and _preq["id"] != history.get("publish_request_done")
                    and _preq.get("publish_at")):
                UPLOAD_PRIVACY = "private"
                UPLOAD_PUBLISH_AT = _preq["publish_at"]
                PUBLISH_REQUEST_ID = _preq["id"]
                log(f"予約投稿モード: private でアップロードし "
                    f"{UPLOAD_PUBLISH_AT} に自動公開します"
                    f"（対象 {stock_entry.get('id')}）")
        except Exception as e:  # noqa: BLE001
            log(f"publish_request.json の読み込みをスキップ: {str(e)[:120]}")
    if stock_entry is not None:
        if auto_approved:
            # 自動承認を先に永続化（制作失敗時も次回同じ台本で再試行）
            save_history(history)
        angle = stock_entry.get("angle_type", "")
        sub_topic = stock_entry.get("sub_topic", "")
        data = stock_entry["data"]
        log(f"{'自動承認したレビュー待ち' if auto_approved else '承認済み'}"
            f"ストックを使用: {stock_entry.get('theme', '')}")
    else:
        # approved も draft も無い回だけ新規ドラフトを1本生成する
        if draft_stock_count(stock) >= DRAFT_STOCK_LIMIT:
            log(f"レビュー待ちの台本が{DRAFT_STOCK_LIMIT}本あるため、"
                "今回は生成をスキップします")
            save_history(history)
            return
        angle, sub_topic = choose_angle_topic(history)
        topic = pick_topic(history)
        if topic and topic.get("sub_topic") in SUB_TOPICS:
            sub_topic = topic["sub_topic"]
        log(f"台本ストック生成: {angle} / 悩みテーマ: {sub_topic} / "
            f"企画: {topic.get('label', '') if topic else 'なし'} "
            f"{topic.get('title', '') if topic else ''} / "
            "音声: Gemini TTS Algieba/Puck 掛け合い")
        new_data = generate_script(all_themes, angle, sub_topic,
                                   avoid_topics, avoid_intros, topic=topic)
        mark_topic_used(history, topic)
        stock.append({
            "id": next_stock_id(stock, history),
            "status": "draft",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "angle_type": angle,
            "sub_topic": sub_topic,
            "intro_type": new_data.get("intro_type", ""),
            "theme": new_data.get("theme", ""),
            "title": new_data.get("title", ""),
            "topic_id": new_data.get("topic_id"),
            "length_ng": bool(new_data.get("length_ng")),
            "data": new_data,
        })
        save_history(history)
        log(f"台本をストックに追加: {new_data.get('theme', '')}"
            "（レビュー待ちのため今回は動画生成しません）")
        return

    log(f"今回の構成: {angle} / 悩みテーマ: {sub_topic} / "
        "音声: Gemini TTS Algieba（ハック博士）× Puck（ダラけ君）")
    # VOICEVOX最終フォールバック用の話者IDをエンジンで確認する
    for key, sp in DIALOGUE_SPEAKERS.items():
        DIALOGUE_SPEAKER_IDS[key] = voicevox_speaker_id(
            sp["vv_name"], sp["vv_id"])
    global VIDEO_VISUAL_SEED, VIDEO_START_THEME
    VIDEO_VISUAL_SEED = (len(history.get("videos") or []) * 7
                         + sum(str(data.get("title") or "").encode("utf-8"))
                         % 13)
    log(f"視覚シード: {VIDEO_VISUAL_SEED}")
    VIDEO_START_THEME = choose_design(data, history)
    apply_theme(VIDEO_START_THEME)
    log("配色: 統一パレット（オフホワイト＋方眼、シリアス場面のみダークネイビー反転）")
    # 概要欄の古いVOICEVOXクレジットは除く。Gemini TTS合成なら
    # クレジットは付けず、VOICEVOXフォールバックを使った場合のみ
    # アップロード直前に付け直す（下記）。
    data["description"] = strip_voice_credit(data.get("description", ""))
    scenes = insert_brand_scenes(data)
    scenes = prepare_scenes_for_production(scenes, data)
    n_darake = sum(1 for sc in scenes if sc.get("speaker") == "darake")
    log(f"ブランド要素挿入後シーン数: {len(scenes)}"
        f"（元 {len(data.get('scenes') or [])}）/ 話者配分 "
        f"ダラけ君{n_darake} : ハック博士{len(scenes) - n_darake}")
    sections = data.get("sections") or []
    theme = data.get("theme", "")

    # --- TTS先行2パス＋実尺ガード（8分15秒未満防止）---
    # 全シーンの音声を先に合成して総尺を確定し、495秒未満なら
    # 補足Q&A掛け合いを処方箋・締めフレーズの前に追加合成する。
    # 承認済み台本自体は書き換えない（ブランドシーンと同じ制作時挿入）。
    audio_cache = {}   # id(scene) -> (wav_path, chunk_durs, duration)
    audio_durs = {}    # id(scene) -> duration

    def _synth_scenes(pairs):
        """[(idx, scene), ...] の音声をバッチTTSでまとめて合成する。

        TTS上限（各モデルRPD 100回/日）対策で複数セリフを
        1リクエストにまとめる。失敗バッチは従来方式へ
        フォールバックする（make_batch_scene_audios 内）。
        """
        items = [(idx, scene,
                  os.path.join(workdir, f"audio_{idx:04d}.wav"))
                 for idx, scene in pairs]
        results = make_batch_scene_audios(items, workdir)
        for idx, scene in pairs:
            audio_wav, chunk_durs, dur = results[idx]
            audio_cache[id(scene)] = (audio_wav, chunk_durs, dur)
            audio_durs[id(scene)] = dur

    _synth_scenes(list(enumerate(scenes)))
    total_seconds = _total_video_seconds(scenes, audio_durs)
    script_chars = sum(len(str(s.get("display_text") or ""))
                       for s in scenes)
    chars_per_second = (script_chars / total_seconds
                        if total_seconds > 0 else 5.9)
    supplement_count = 0
    log(f"実尺チェック: 総尺 {total_seconds:.1f} 秒 / {script_chars} 文字"
        f"（{chars_per_second:.2f} 字/秒、下限{VIDEO_MIN_SECONDS:.0f}秒）")
    for _round in range(2):
        if total_seconds >= VIDEO_MIN_SECONDS:
            break
        need_seconds = VIDEO_MIN_SECONDS - total_seconds + 5.0
        need_chars = int(need_seconds * chars_per_second) + 40
        log(f"実尺ガード: {need_seconds:.1f}秒不足のため補足掛け合いを"
            f"追加します（約{need_chars}文字、{_round + 1}/2ラウンド）")
        supp = _make_supplement_scenes(data, need_chars, round_no=_round)
        if not supp:
            log("警告: 補足シーンを生成できませんでした（続行）")
            break
        # 挿入位置: 処方箋コーナーの直前（無ければ締めフレーズ直前、無ければ末尾）
        insert_pos = len(scenes)
        for _i, _s in enumerate(scenes):
            if str(_s.get("visual_type") or "").lower() == "prescription":
                insert_pos = _i
                break
        else:
            for _i in range(len(scenes) - 1, -1, -1):
                if scenes[_i].get("brand"):
                    insert_pos = _i
                    break
        section_no = (scenes[insert_pos].get("section", 0)
                      if insert_pos < len(scenes)
                      else scenes[-1].get("section", 0))
        prev_sp = (scenes[insert_pos - 1].get("speaker")
                   if insert_pos > 0 else None)
        prepared = []
        for _j, _sc in enumerate(supp):
            _sc["section"] = section_no
            normalize_chunks(_sc)
            _sc = sanitize_scene_placeholders(_sc, data)
            _sc = normalize_scene_dialogue(
                _sc, insert_pos + _j, prev_sp)
            prev_sp = _sc["speaker"]
            _sc["heading"] = str(_sc.get("heading") or "")[:10]
            prepared.append(_sc)
        scenes[insert_pos:insert_pos] = prepared
        assign_visual_blocks(scenes)
        _synth_scenes([(10000 + _round * 100 + _j, _sc)
                       for _j, _sc in enumerate(prepared)])
        supplement_count += len(prepared)
        total_seconds = _total_video_seconds(scenes, audio_durs)
        script_chars = sum(len(str(s.get("display_text") or ""))
                           for s in scenes)
        chars_per_second = (script_chars / total_seconds
                            if total_seconds > 0 else chars_per_second)
        log(f"実尺ガード: 補足{len(prepared)}シーン追加後の総尺 "
            f"{total_seconds:.1f} 秒")
    if total_seconds < VIDEO_MIN_SECONDS:
        log(f"警告: 補足後も総尺{total_seconds:.1f}秒で下限"
            f"{VIDEO_MIN_SECONDS:.0f}秒未満です（投稿は続行）")
    # 尺の上限はなし（2026-12-12 ユーザー指示）。長尺でも警告しない。
    prod_stats = {
        "duration_seconds": round(total_seconds, 1),
        "script_chars": script_chars,
        "chars_per_second": round(chars_per_second, 3),
        "supplement_scenes": supplement_count,
    }

    segments = []
    timeline = 0.0
    seg_idx = 0
    bgm_spans = []  # (開始秒, 長さ秒, section) BGM切替用

    section_order = []
    for s in scenes:
        if s.get("section", 0) not in section_order:
            section_order.append(s.get("section", 0))

    first_section = section_order[0] if section_order else None
    prev_vtype = None
    block_elapsed = {}  # block_id -> ブロック内経過秒（図解アニメ進行用）
    for sec_no in section_order:
        sec_title = (sections[sec_no].get("title", "")
                     if sec_no < len(sections) else "")
        # 冒頭はタイトルカードで止めない（1秒目から本編開始）。カードは第2部以降のみ
        if sec_no != first_section:
            apply_theme(theme_for_section(sec_no), quiet=True)
            card_seg = os.path.join(workdir, f"seg_{seg_idx:04d}.mp4")
            seg_idx += 1
            make_anim_chapter_segment(sec_no + 1, sec_title, card_seg, workdir)
            segments.append(card_seg)
            bgm_spans.append((timeline, CARD_SECONDS, sec_no))
            timeline += CARD_SECONDS

        for scene in [s for s in scenes if s.get("section", 0) == sec_no]:
            idx = scenes.index(scene)
            audio_wav, chunk_durs, _audio_dur = audio_cache[id(scene)]
            vtype = (scene.get("visual_type") or "").lower()
            st = (scene.get("se_type") or "").lower()
            emo = infer_emotion(scene)
            if emo in ("shock", "angry"):
                st = "shock"
            elif emo == "idea" and st == "pop":
                st = "idea"
            elif scene.get("speaker") == "darake" and emo == "sad" \
                    and st == "pop":
                st = "question"
            # 効果音: ブロック開始・強い感情は通常音量、ブロック内の
            # シーン切替（新要素の出現）では控えめなpopで停滞を防ぐ
            se_vol = None
            if int(scene.get("_block_index", 0)) == 0 or emo in ("shock", "idea"):
                se = se_files.get(st) or se_files["pop"]
            elif not scene.get("brand"):
                se = se_files["pop"]
                se_vol = 0.16
            else:
                se = None
            prev_vtype = vtype
            seg_path = os.path.join(workdir, f"seg_{seg_idx:04d}.mp4")
            seg_idx += 1
            # フレーム単位アニメーション＋チャンク同期の1行字幕を焼き込む
            if not scene.get("motif") and data.get("motif"):
                scene = dict(scene, motif=data["motif"])
            chunks = scene.get("chunks") or [
                {"display_text": scene.get("display_text", "")}]
            # セリフ後の間: 話者交代0.6秒 / 同話者継続0.4秒
            pause_after = _pause_after_scene(scenes, idx)
            bid = int(scene.get("_block_id", idx))
            scene["_block_offset"] = block_elapsed.get(bid, 0.0)
            remaining = max(int(scene.get("_block_size", 1))
                            - int(scene.get("_block_index", 0)) - 1, 0)
            scene["_block_duration_est"] = (
                scene["_block_offset"] + _audio_dur
                + pause_after + remaining * 4.5)
            dur = make_anim_scene_segment(
                scene, idx, len(scenes), theme, sec_title, workdir,
                audio_wav, chunks, chunk_durs, seg_path, se,
                pause_after=pause_after, se_volume_override=se_vol)
            block_elapsed[bid] = scene["_block_offset"] + dur + pause_after
            segments.append(seg_path)
            bgm_spans.append((timeline, dur + pause_after, sec_no))
            timeline += dur + pause_after
            if idx % 20 == 0:
                log(f"シーン処理中: {idx + 1} / {len(scenes)}")

    log(f"全セグメント生成完了: {len(segments)} 本 / 総尺 {timeline:.1f} 秒")

    list_path = os.path.join(workdir, "concat.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for seg in segments:
            f.write(f"file '{seg}'\n")
    joined = os.path.join(workdir, "joined.mp4")
    run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_path,
             "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
             joined], label="ffmpeg 結合")

    bgm_path = os.path.join(workdir, "bgm_timeline.wav")
    try:
        make_bgm_timeline(bgm_path, workdir, bgm_spans, timeline)
    except Exception as e:  # noqa: BLE001
        log(f"警告: BGMタイムライン生成に失敗、単一ループへ: {str(e)[:120]}")
        make_bgm_loop(bgm_path, workdir, mood="tense")
    mixed = os.path.join(workdir, "mixed.mp4")
    run_cmd(["ffmpeg", "-y", "-i", joined, "-stream_loop", "-1", "-i", bgm_path,
             "-filter_complex",
             f"[1:a]volume={BGM_VOLUME}[bg];"
             "[0:a][bg]amix=inputs=2:duration=first:dropout_transition=0[a]",
             "-map", "0:v", "-map", "[a]", "-c:v", "copy",
             "-c:a", "aac", "-b:a", "160k", "-ar", "48000", mixed], label="BGM合成")

    # 字幕は各フレームに1行で焼き込み済みのため、SRT焼き付けは行わない
    final_path = mixed

    thumb_path = os.path.join(workdir, "thumbnail.png")
    apply_theme(VIDEO_START_THEME, quiet=True)
    thumb_pattern = render_thumbnail(data, thumb_path, workdir, history=history)

    # Gemini TTSのみならVOICEVOXクレジットなし。フォールバックを
    # 使った場合のみ、実際に使ったキャラ名のクレジットを末尾に追記。
    data["description"] = apply_voice_credit(
        data.get("description", ""), VOICEVOX_FALLBACK_SPEAKERS)
    log(f"音声合成方式: {current_speaker_label()}")
    try:
        video_id = upload_video(final_path, thumb_path, data)
    except OAuthReauthRequired as e:
        report_oauth_reauth_required("YouTubeアップロード", e, history)
        save_history(history)
        raise
    except Exception as e:
        if is_oauth_reauth_error(e):
            report_oauth_reauth_required("YouTubeアップロード", e, history)
            save_history(history)
            raise OAuthReauthRequired(
                f"OAuthトークン期限切れのため再認証が必要です: {e}\n"
                + OAUTH_REAUTH_INSTRUCTIONS) from e
        raise
    url = f"https://www.youtube.com/watch?v={video_id}"
    log(f"動画URL: {url} （プライバシー: {UPLOAD_PRIVACY}"
        + (f" / 公開予定: {UPLOAD_PUBLISH_AT}" if UPLOAD_PUBLISH_AT else "")
        + "）")
    if PUBLISH_REQUEST_ID:
        history["publish_request_done"] = PUBLISH_REQUEST_ID

    history.setdefault("videos", []).append({
        "date": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "theme": theme,
        "title": data.get("title", ""),
        "video_id": video_id,
        "privacy": UPLOAD_PRIVACY,
        "publish_at": UPLOAD_PUBLISH_AT,
        "angle_type": angle,
        "sub_topic": sub_topic,
        "intro_type": data.get("intro_type", ""),
        "published_at": datetime.now(timezone.utc).isoformat(),
        "view_count": 0,
        "design": VIDEO_START_THEME,
        "speaker": current_speaker_label(),
        "thumb_pattern": thumb_pattern,
        "thumb_motif": infer_motif(data),
        "topic_id": (stock_entry.get("topic_id") if stock_entry else None)
        or data.get("topic_id"),
        "auto_approved": bool(stock_entry and stock_entry.get("auto_approved")),
        "voicevox_fallback_speakers": list(VOICEVOX_FALLBACK_SPEAKERS),
        "duration_seconds": prod_stats["duration_seconds"],
        "script_chars": prod_stats["script_chars"],
        "chars_per_second": prod_stats["chars_per_second"],
        "supplement_scenes": prod_stats["supplement_scenes"],
    })
    if stock_entry is not None:
        stock_entry["status"] = "used"
        stock_entry["video_id"] = video_id
    mark_topic_done(history,
                    (stock_entry.get("topic_id") if stock_entry else None)
                    or data.get("topic_id"))
    save_history(history)
    log("history.json を更新しました")
    log("=== 完了 ===")


def _restore_topics_queue_for_workflow():
    """Actions終了時に topics_queue.json の未ステージ変更を戻す。

    ワークフローは history.json だけをコミットして pull --rebase する
    ため、企画done化等で topics_queue.json が変更されたままだと
    "cannot pull with rebase: You have unstaged changes" で失敗し、
    投稿済み台本が used にならず重複投稿の恐れがある（run #28）。
    キューの更新内容は history.json の topics_queue_snapshot に
    保存済みで次回実行に引き継がれるため、ファイル自体は戻してよい。
    ローカル手動実行では手元の編集を消さないよう Actions でのみ行う。
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        subprocess.run(
            ["git", "checkout", "--", "topics_queue.json"],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            check=False, capture_output=True, timeout=30)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: 予期しないエラーが発生しました: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)
    finally:
        _restore_topics_queue_for_workflow()
