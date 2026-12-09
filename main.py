#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto-kaisetsu-youtube: YouTube 解説動画の自動生成・投稿スクリプト (v2)

ジャンル: 日常の「なぜ？」× 地理・科学・インフラの仕組み深掘り解説

v2 の設計（クオリティ改善）:
  1. ズーム演出は廃止。静止スライド＋短いシーン切替でテンポを作る。
     全テキストは安全余白 100px を確保し、実測ベースの自動改行＋
     フォント自動縮小ではみ出しを防ぐ。
  2. 太字フォント (M PLUS 1p Black / ExtraBold / Bold) を自動DLして使用。
     配色はダークネイビーのグラデーション＋白＋ゴールド＋シアン。
  3. 全スライド「左: 見出し＋要点カード / 右: 図解」の2カラム構成。
     図解は 要素が1つずつ増える差分描画（reveal）対応。
     1シーン = ナレーション1〜2文、1動画 80〜120 シーン。
  4. 字幕はスライドに焼かず、音声に同期した SRT を生成して
     FFmpeg の subtitles フィルターで焼き付ける。
  5. TTS は rate +12%。BGM は FFmpeg で生成したアンビエントパッドを
     音量約11%で合成。章の切り替えにタイトルカード (1.5秒) ＋効果音。
  6. タイトルは分類タグなしの自然な日本語。冒頭30秒にフックを置き、
     台本には読み上げ用テキスト (tts) を併記して誤読を防ぐ。

必要な環境変数:
  GEMINI_API_KEY / YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET /
  YOUTUBE_REFRESH_TOKEN / VIDEO_PRIVACY (任意) / TTS_VOICE (任意)
"""

import json
import math
import os
import random
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
from datetime import datetime, timezone

# ---------------------------------------------------------------- 設定
WIDTH = 1920
HEIGHT = 1080
FPS = 30
MARGIN = 100  # 安全余白 (px)

MODELS = ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3-flash"]
SCENE_MIN, SCENE_MAX = 80, 120
NARR_MIN, NARR_MAX = 3000, 3600

VIDEO_PRIVACY = os.environ.get("VIDEO_PRIVACY", "private")
TTS_VOICE = os.environ.get("TTS_VOICE", "ja-JP-KeitaNeural")
TTS_RATE = "+12%"
SCENE_PAD = 0.3        # シーン末尾の無音 (秒)
CARD_SECONDS = 1.5     # 章タイトルカードの長さ (秒)
BGM_VOLUME = 0.11

HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "history.json")

# 配色（TV解説番組風インフォグラフィック）
BG_TOP = (11, 17, 32)        # #0B1120
BG_BOTTOM = (15, 23, 42)     # #0F172A
TEXT = (248, 250, 252)       # #F8FAFC
SUBTEXT = (148, 163, 184)    # #94A3B8
GOLD = (250, 204, 21)        # #FACC15
CYAN = (56, 189, 248)        # #38BDF8
PANEL = (22, 34, 58)         # カード背景
PANEL_LINE = (51, 78, 122)
DARK = (2, 6, 23)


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


def with_retry(func, tries=3, delay=10, label="処理"):
    last = None
    for i in range(tries):
        try:
            return func()
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            last = e
            log(f"{label} に失敗 ({i + 1}/{tries}): {e}")
            if i < tries - 1:
                time.sleep(delay * (i + 1))
    raise last


# ---------------------------------------------------------------- フォント
_FONT_URLS = {
    "black": "https://raw.githubusercontent.com/google/fonts/main/ofl/mplus1p/MPLUS1p-Black.ttf",
    "xbold": "https://raw.githubusercontent.com/google/fonts/main/ofl/mplus1p/MPLUS1p-ExtraBold.ttf",
    "bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/mplus1p/MPLUS1p-Bold.ttf",
    "regular": "https://raw.githubusercontent.com/google/fonts/main/ofl/mplus1p/MPLUS1p-Regular.ttf",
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
            log(f"フォント取得: {weight} ({os.path.basename(dest)})")
        except Exception as e:  # noqa: BLE001
            log(f"警告: フォント {weight} の取得に失敗: {e}")
    if _FONT_FILES:
        # libass (字幕) 用にユーザーフォントディレクトリへもコピー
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
        log("警告: 日本語フォントが見つかりません。デフォルトフォントで描画します")


def get_font(size, weight="bold"):
    from PIL import ImageFont
    path = _FONT_FILES.get(weight) or _FONT_FILES.get("bold") or _FALLBACK_FONT
    if path is None:
        return ImageFont.load_default()
    return ImageFont.truetype(path, size)


# ---------------------------------------------------------------- テキスト計測
def text_w(draw, text, font):
    return draw.textlength(text, font=font)


def wrap_text(draw, text, font, max_width):
    """ピクセル幅に収まるよう文字単位で折り返す。"""
    lines, cur = [], ""
    for ch in text:
        trial = cur + ch
        if text_w(draw, trial, font) <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def fit_text(draw, text, max_width, max_lines, start_size, min_size=24,
             weight="bold", line_ratio=1.25):
    """枠内に収まるフォントサイズと折り返し行を返す（自動縮小）。"""
    size = start_size
    while size >= min_size:
        font = get_font(size, weight)
        lines = wrap_text(draw, text, font, max_width)
        if len(lines) <= max_lines:
            return font, lines, size
        size -= 4
    font = get_font(min_size, weight)
    lines = wrap_text(draw, text, font, max_width)[:max_lines]
    return font, lines, min_size


# ---------------------------------------------------------------- 背景
_BG_CACHE = None


def bg_image():
    """ダークネイビーの縦グラデーション背景 (1920x1080)。"""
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


# ---------------------------------------------------------------- Gemini 台本
SCENE_SCHEMA = """各シーンの形式:
{{
"heading": "短い見出し（15文字以内）",
"points": ["要点（25文字以内）", "要点2"],
"emphasis": "強調したい数字やキーワード（10文字以内、なければ空文字）",
"visual_type": "flow | steps | compare | number | map | chart | text のいずれか",
"visual_title": "図解のタイトル（15文字以内）",
"items": ["flow/steps の要素（最大5つ）"],
"compare": [{{"label": "項目名", "value": "値や内容", "note": "補足"}}],
"numbers": [{{"value": "数値（例: 約9万km）", "label": "説明"}}],
"map_points": ["地名（最大5つ）"],
"chart_labels": ["棒グラフの項目名"], "chart_values": [数値],
"statement": "text タイプの大きな一文",
"reveal": 1,
"narration": "読み上げ文 1〜2文（30〜55文字、漢字は通常表記）",
"tts": "読み上げ専用文。難読語・固有名詞・数字は読み間違えないよう、ひらがなに開くか読みやすい表記にしたもの"
}}"""

OUTLINE_PROMPT = """あなたはYouTube解説チャンネルの企画担当です。
ジャンルは「日常の『なぜ？』× 地理・科学・インフラの仕組み深掘り解説」。
人気解説チャンネル（なぜ研・チリノナゾ等）のような、知的好奇心を刺激する
解説動画1本分の「企画（アウトライン）」を作成してください。

# 過去に扱ったテーマ（重なるテーマは絶対に避ける）
{past_themes}

# 要件
- テーマは過去と重ならない新しいものを自分で選ぶこと
- title: 視聴者が思わずクリックしたくなる自然な日本語タイトル。
のような分類タグを先頭に付けないこと。
意外性のある事実や数字を入れ、40〜60文字程度
（例:「世界のネット通信の99%は宇宙ではなく『深海』を通っていた！海底ケーブルの凄すぎる仕組み」）
- catch: サムネイル用のキャッチコピー（10〜14文字、インパクト重視）
- chapters: 5〜6章。各章に title と summary（その章で語る内容、80文字程度）
第1章は「常識を覆す問いかけ・意外な事実」で視聴者を惹きつける導入にすること。
中盤は「なぜそうなるのか？（原因）→ 具体的なメカニズム → 意外な影響・豆知識」の流れ、
最終章は納得感のある結論で締める構成にすること
- hero: サムネイル背景用の図解。visual_type とそのデータ
（flow/steps なら items、number なら numbers、map なら map_points、compare なら compare）

# 出力形式（JSONのみ。前置き不要）
{{
"theme": "テーマ（短い題名）",
"title": "動画タイトル",
"catch": "サムネイル用キャッチ（10〜14文字）",
"description": "概要欄の文章（300文字程度）",
"tags": ["タグ1", "タグ2", "タグ3", "タグ4", "タグ5"],
"chapters": [{{"title": "章タイトル", "summary": "章の内容要約"}}],
"hero": {{"visual_type": "number", "visual_title": "", "items": [],
"compare": [], "numbers": [{{"value": "99%", "label": "海底ケーブル経由の通信"}}],
"map_points": [], "chart_labels": [], "chart_values": []}}
}}
"""

CHAPTER_PROMPT = """あなたはYouTube解説チャンネルの脚本担当です。
テーマ『{theme}』（動画タイトル: {title}）の台本のうち、
第{no}章「{chapter_title}」のシーンを作成してください。

# 章の内容
{chapter_summary}

# これまでの章（重複させないこと）
{previous}

# 要件
- シーン数は {count} シーン
- 1シーン = ナレーション1〜2文（30〜45文字）。動画全体では約{total_scenes}シーンになる分量です
- 落ち着いた丁寧な語り口。ただし第1章の最初の6シーンは、常識を覆す問いかけや
意外な事実を提示して視聴者を強く惹きつけること
- 図解 (visual_type) は内容に合うものを選ぶこと:
flow=因果関係や仕組みの流れ / steps=手順・年表 / compare=2項目の比較 /
number=数値の強調 / map=場所や位置関係 / chart=数値データの棒グラフ / text=大きな一文
- 同じ図解が連続する場面では、items / numbers / map_points 等の
データを同じにし、reveal（表示する要素数）を 1, 2, 3… と1つずつ増やすこと。
新しい図解に切り替わるシーンでは reveal を 1 に戻すこと
- narration は通常の漢字表記、tts は読み上げ専用（難読語・固有名詞・英数字は
読み間違えない表記に直す）

{scene_schema}

# 出力形式（JSONのみ。前置き不要）
{{"scenes": [シーンの配列]}}
"""


def _gemini_json(client, prompt):
    """利用可能なモデルを順に試しながら Gemini から JSON 応答を得る。"""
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
    for model in MODELS:
        try:
            return with_retry(lambda: _call(model), tries=2, delay=8,
                              label=f"Gemini 生成 ({model})")
        except Exception as e:  # noqa: BLE001
            last_err = e
            if "404" in str(e) or "NOT_FOUND" in str(e):
                log(f"モデル {model} は利用できないため次の候補を試します")
                continue
            raise
    fail(f"利用可能な Gemini モデルがありません: {last_err}")


def generate_script(past_themes):
    """企画（アウトライン）＋章ごとのシーン生成で台本を組み立てる。"""
    from google import genai

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        fail("環境変数 GEMINI_API_KEY が設定されていません")
    client = genai.Client(api_key=api_key)

    past = "\n".join(f"- {t}" for t in past_themes) if past_themes else "（まだありません）"
    data = _gemini_json(client, OUTLINE_PROMPT.format(past_themes=past))
    chapters = data.get("chapters") or []
    if not data.get("title") or len(chapters) < 3:
        fail("Gemini の企画出力に title / chapters が不足しています")
    log(f"企画完了: テーマ『{data.get('theme')}』 章 {len(chapters)}")

    per_chapter = max(12, min(20, SCENE_MAX // max(len(chapters), 1)))
    scenes = []
    previous = "（なし）"
    for i, ch in enumerate(chapters):
        prompt = CHAPTER_PROMPT.format(
            theme=data.get("theme", ""), title=data.get("title", ""),
            no=i + 1, chapter_title=ch.get("title", ""),
            chapter_summary=ch.get("summary", ""), previous=previous,
            count=per_chapter, total_scenes=per_chapter * len(chapters),
            scene_schema=SCENE_SCHEMA)
        part = _gemini_json(client, prompt)
        got = part.get("scenes") or []
        for s in got:
            s["chapter"] = i
        scenes.extend(got)
        log(f"第{i + 1}章『{ch.get('title', '')}』: {len(got)} シーン")
        heads = "、".join(s.get("heading", "") for s in got[:5])
        previous = f"第{i + 1}章「{ch.get('title', '')}」: {ch.get('summary', '')}（見出し例: {heads}）"

    data["scenes"] = scenes
    total_chars = sum(len(s.get("narration", "")) for s in scenes)
    log(f"台本生成完了: シーン {len(scenes)} / ナレーション合計 {total_chars} 文字")
    if not (SCENE_MIN <= len(scenes) <= SCENE_MAX + 20):
        log(f"警告: シーン数が目安 ({SCENE_MIN}〜{SCENE_MAX}) から外れています")
    if not (NARR_MIN - 600 <= total_chars <= NARR_MAX + 600):
        log(f"警告: ナレーション総文字数が目安 ({NARR_MIN}〜{NARR_MAX}) から外れています")
    return data


# ---------------------------------------------------------------- 図解描画（右カラム）
def _reveal(scene, total):
    """差分描画: 表示する要素数。未指定なら全部表示。"""
    try:
        r = int(scene.get("reveal") or total)
    except (TypeError, ValueError):
        r = total
    return max(1, min(r, total)) if total > 0 else 0


def draw_flow(draw, scene, box, steps_mode=False):
    x0, y0, x1, y1 = box
    items = [str(v) for v in (scene.get("items") or [])][:5]
    if not items:
        items = ["要素1", "要素2", "要素3"]
    n = len(items)
    shown = _reveal(scene, n)
    gap = 52
    bh = min(128, (y1 - y0 - gap * (n - 1)) // n)
    total_h = bh * n + gap * (n - 1)
    y = y0 + (y1 - y0 - total_h) // 2
    f_num = get_font(44, "black")
    for i, label in enumerate(items[:shown]):
        latest = (i == shown - 1)
        outline = GOLD if latest else CYAN
        width = 6 if latest else 3
        tx0 = x0
        if steps_mode:
            cx, cy = x0 + 44, y + bh // 2
            draw.ellipse([cx - 40, cy - 40, cx + 40, cy + 40],
                         fill=GOLD if latest else PANEL, outline=outline, width=4)
            num = str(i + 1)
            w = text_w(draw, num, f_num)
            draw.text((cx - w / 2, cy - 30), num, font=f_num,
                      fill=DARK if latest else TEXT)
            tx0 = x0 + 110
        draw.rounded_rectangle([tx0, y, x1, y + bh], radius=20,
                               fill=PANEL, outline=outline, width=width)
        font, lines, _ = fit_text(draw, label, (x1 - tx0) - 60, 2, 46, 28, "xbold")
        ty = y + (bh - len(lines) * int(46 * 1.25)) // 2
        for line in lines:
            w = text_w(draw, line, font)
            draw.text((tx0 + ((x1 - tx0) - w) / 2, ty), line, font=font, fill=TEXT)
            ty += int(46 * 1.25)
        if i < shown - 1:
            ax = (tx0 + x1) // 2
            ay = y + bh + 6
            draw.line([ax, ay, ax, ay + gap - 12], fill=GOLD, width=7)
            draw.polygon([(ax - 13, ay + gap - 12), (ax + 13, ay + gap - 12),
                          (ax, ay + gap + 2)], fill=GOLD)
        y += bh + gap


def draw_compare(draw, scene, box):
    x0, y0, x1, y1 = box
    cards = (scene.get("compare") or [])[:2]
    while len(cards) < 2:
        cards.append({"label": "―", "value": "―", "note": ""})
    shown = _reveal(scene, 2)
    gap = 36
    cw = (x1 - x0 - gap) // 2
    ch = min(430, y1 - y0)
    cy = y0 + (y1 - y0 - ch) // 2
    for i, card in enumerate(cards):
        cx = x0 + i * (cw + gap)
        if i >= shown:
            draw.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=24,
                                   outline=PANEL_LINE, width=3)
            continue
        draw.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=24,
                               fill=PANEL, outline=CYAN if i == 0 else GOLD, width=4)
        f_lab = get_font(38, "bold")
        lab = str(card.get("label", ""))
        w = text_w(draw, lab, f_lab)
        draw.text((cx + (cw - w) / 2, cy + 30), lab, font=f_lab, fill=CYAN)
        font, lines, _ = fit_text(draw, str(card.get("value", "")),
                                  cw - 50, 3, 58, 30, "xbold")
        ty = cy + 110
        for line in lines:
            w = text_w(draw, line, font)
            draw.text((cx + (cw - w) / 2, ty), line, font=font, fill=TEXT)
            ty += 68
        note = str(card.get("note", ""))
        if note:
            f_note = get_font(30, "regular")
            for line in wrap_text(draw, note, f_note, cw - 50)[:2]:
                w = text_w(draw, line, f_note)
                draw.text((cx + (cw - w) / 2, cy + ch - 88), line,
                          font=f_note, fill=SUBTEXT)
    if shown >= 2:
        cx, cy2 = (x0 + x1) // 2, cy + ch // 2
        draw.ellipse([cx - 38, cy2 - 38, cx + 38, cy2 + 38], fill=GOLD)
        f_vs = get_font(36, "black")
        w = text_w(draw, "VS", f_vs)
        draw.text((cx - w / 2, cy2 - 26), "VS", font=f_vs, fill=DARK)


def draw_number(draw, scene, box):
    x0, y0, x1, y1 = box
    nums = (scene.get("numbers") or [])[:3]
    if not nums:
        nums = [{"value": "――", "label": ""}]
    shown = _reveal(scene, len(nums))
    block_h = (y1 - y0) // len(nums)
    for i, item in enumerate(nums[:shown]):
        by = y0 + i * block_h
        value = str(item.get("value", ""))
        font, lines, size = fit_text(draw, value, x1 - x0 - 40, 1, 150, 48, "black")
        w = text_w(draw, lines[0], font)
        draw.text((x0 + ((x1 - x0) - w) / 2, by + 8), lines[0],
                  font=font, fill=GOLD, stroke_width=3, stroke_fill=DARK)
        label = str(item.get("label", ""))
        if label:
            f_lab = get_font(40, "bold")
            w = text_w(draw, label, f_lab)
            draw.text((x0 + ((x1 - x0) - w) / 2, by + size + 26), label,
                      font=f_lab, fill=TEXT)
        if i < shown - 1:
            draw.line([x0 + 60, by + block_h - 6, x1 - 60, by + block_h - 6],
                      fill=PANEL_LINE, width=3)


def draw_map(draw, scene, box, theme_seed=""):
    x0, y0, x1, y1 = box
    rng = random.Random(hash(theme_seed) & 0xFFFFFFFF)
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    rx, ry = (x1 - x0) // 2 - 30, (y1 - y0) // 2 - 30
    pts = []
    for k in range(14):
        ang = 2 * math.pi * k / 14
        jitter = rng.uniform(0.78, 1.0)
        pts.append((cx + rx * jitter * math.cos(ang),
                    cy + ry * jitter * math.sin(ang)))
    draw.polygon(pts, fill=(23, 52, 84), outline=CYAN, width=4)
    river = [(x0 + 40 + (x1 - x0 - 80) * t / 24,
              cy + int(120 * math.sin(t / 3.4))) for t in range(25)]
    draw.line(river, fill=CYAN, width=5)
    points = [str(p) for p in (scene.get("map_points") or [])][:5]
    shown = _reveal(scene, len(points))
    f_pin = get_font(34, "bold")
    for i, name in enumerate(points[:shown]):
        ang = rng.uniform(0, 2 * math.pi)
        rad = rng.uniform(0.15, 0.62)
        px_ = cx + int(rx * rad * math.cos(ang))
        py_ = cy + int(ry * rad * math.sin(ang))
        draw.ellipse([px_ - 17, py_ - 17, px_ + 17, py_ + 17],
                     fill=GOLD, outline=(255, 255, 255), width=4)
        draw.text((px_ + 26, py_ - 22), name, font=f_pin, fill=TEXT,
                  stroke_width=4, stroke_fill=DARK)


def draw_chart(img, scene, box, workdir):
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
        labels, values = ["データなし"], [0.0]
    n = min(len(labels), len(values))
    labels, values = labels[:n], values[:n]
    fig, ax = plt.subplots(figsize=(8.6, 5.6), dpi=100)
    fig.patch.set_alpha(0)
    ax.set_facecolor("none")
    colors = [GOLD and "#facc15" if v == max(values) else "#38bdf8" for v in values]
    bars = ax.bar(labels, values, color=colors, edgecolor="none")
    for bar, v in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(),
                f"{v:g}", ha="center", va="bottom", color="white", fontsize=14)
    ax.tick_params(colors="white", labelsize=12)
    for spine in ax.spines.values():
        spine.set_color("#94a3b8")
    ax.yaxis.grid(True, color="#334155", linewidth=0.6)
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


def draw_statement(draw, scene, box):
    x0, y0, x1, y1 = box
    text = str(scene.get("statement") or scene.get("heading") or "")
    font, lines, size = fit_text(draw, text, x1 - x0 - 60, 4, 84, 36, "black")
    total_h = len(lines) * int(size * 1.3)
    ty = y0 + (y1 - y0 - total_h) // 2
    for line in lines:
        w = text_w(draw, line, font)
        draw.text((x0 + (x1 - x0 - w) / 2, ty), line, font=font, fill=TEXT,
                  stroke_width=2, stroke_fill=DARK)
        ty += int(size * 1.3)
    draw.rectangle([x0 + (x1 - x0) // 2 - 90, ty + 16,
                    x0 + (x1 - x0) // 2 + 90, ty + 24], fill=GOLD)


def draw_visual(img, draw, scene, box, workdir, theme_seed=""):
    dtype = (scene.get("visual_type") or "text").lower()
    if dtype == "flow":
        draw_flow(draw, scene, box, steps_mode=False)
    elif dtype == "steps":
        draw_flow(draw, scene, box, steps_mode=True)
    elif dtype == "compare":
        draw_compare(draw, scene, box)
    elif dtype == "number":
        draw_number(draw, scene, box)
    elif dtype == "map":
        draw_map(draw, scene, box, theme_seed)
    elif dtype == "chart":
        draw_chart(img, scene, box, workdir)
    else:
        draw_statement(draw, scene, box)
    return dtype


# ---------------------------------------------------------------- スライド
def render_slide(scene, index, total, theme, chapter_title, out_path, workdir):
    """2カラムスライド (1920x1080)。字幕は焼かない（SRTで後付け）。"""
    from PIL import ImageDraw
    img = bg_image()
    draw = ImageDraw.Draw(img, "RGBA")

    # 進行バー
    draw.rectangle([0, 0, WIDTH, 10], fill=(30, 41, 59))
    draw.rectangle([0, 0, int(WIDTH * (index + 1) / max(total, 1)), 10], fill=GOLD)

    # ヘッダー
    f_head = get_font(30, "bold")
    draw.text((MARGIN, 34), theme, font=f_head, fill=SUBTEXT)
    counter = f"{index + 1} / {total}"
    w = text_w(draw, counter, f_head)
    draw.text((WIDTH - MARGIN - w, 34), counter, font=f_head, fill=SUBTEXT)

    # 左カラム: 章ラベル
    f_ch = get_font(32, "bold")
    ch_label = f"第{scene.get('chapter', 0) + 1}章　{chapter_title}"
    draw.text((MARGIN, 108), ch_label, font=f_ch, fill=CYAN)

    # 左カラム: 見出し（自動縮小）
    font, lines, size = fit_text(draw, scene.get("heading", ""),
                                 780, 2, 68, 34, "black")
    y = 158
    for line in lines:
        draw.text((MARGIN, y), line, font=font, fill=TEXT,
                  stroke_width=2, stroke_fill=DARK)
        y += int(size * 1.28)
    draw.rectangle([MARGIN, y + 10, MARGIN + 150, y + 20], fill=GOLD)
    y += 44

    # 左カラム: 強調バッジ
    emphasis = str(scene.get("emphasis") or "")
    if emphasis:
        f_em = get_font(52, "black")
        ew = text_w(draw, emphasis, f_em)
        draw.rounded_rectangle([MARGIN, y, MARGIN + ew + 56, y + 84],
                               radius=18, fill=GOLD)
        draw.text((MARGIN + 28, y + 10), emphasis, font=f_em, fill=DARK)
        y += 118

    # 左カラム: 要点カード
    y = max(y + 10, 500)
    f_pt = get_font(40, "bold")
    for point in (scene.get("points") or [])[:3]:
        pfont, plines, _ = fit_text(draw, str(point), 780 - 110, 2, 40, 28, "bold")
        card_h = len(plines) * 52 + 36
        if y + card_h > 950:
            break
        draw.rounded_rectangle([MARGIN, y, MARGIN + 780, y + card_h],
                               radius=16, fill=PANEL, outline=PANEL_LINE, width=2)
        draw.text((MARGIN + 28, y + 16), "▸", font=f_pt, fill=GOLD)
        ty = y + 18
        for line in plines:
            draw.text((MARGIN + 78, ty), line, font=pfont, fill=TEXT)
            ty += 52
        y += card_h + 22

    # 右カラム: 図解パネル
    draw.rounded_rectangle([940, 150, WIDTH - MARGIN, 950], radius=24,
                           fill=(17, 30, 54), outline=PANEL_LINE, width=2)
    vtitle = str(scene.get("visual_title") or "")
    if vtitle:
        draw.text((980, 178), vtitle, font=get_font(38, "bold"), fill=CYAN)
    draw_visual(img, ImageDraw.Draw(img, "RGBA"), scene,
                (980, 250, WIDTH - MARGIN - 40, 910), workdir, theme)
    img.save(out_path)


def render_chapter_card(chapter_no, chapter_title, out_path):
    from PIL import ImageDraw
    img = bg_image()
    draw = ImageDraw.Draw(img, "RGBA")
    f_no = get_font(46, "bold")
    label = f"第 {chapter_no} 章"
    w = text_w(draw, label, f_no)
    draw.text(((WIDTH - w) / 2, 400), label, font=f_no, fill=CYAN)
    draw.rectangle([WIDTH // 2 - 110, 486, WIDTH // 2 + 110, 496], fill=GOLD)
    font, lines, size = fit_text(draw, chapter_title, 1500, 2, 120, 48, "black")
    y = 540
    for line in lines:
        w = text_w(draw, line, font)
        draw.text(((WIDTH - w) / 2, y), line, font=font, fill=TEXT,
                  stroke_width=3, stroke_fill=DARK)
        y += int(size * 1.3)
    img.save(out_path)


def render_thumbnail(data, out_path, workdir):
    """サムネイル (1280x720): 図解背景＋極太キャッチコピー。"""
    from PIL import Image, ImageDraw
    img = bg_image().resize((1280, 720))
    draw = ImageDraw.Draw(img, "RGBA")
    hero = data.get("hero") or {}
    if hero:
        draw_visual(img, draw, hero, (660, 90, 1240, 640), workdir,
                    data.get("theme", ""))
        overlay = Image.new("RGBA", (1280, 720), (2, 6, 23, 110))
        img.paste(Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB"),
                  (0, 0))
        draw = ImageDraw.Draw(img, "RGBA")
    draw.text((54, 34), "日常の『なぜ？』を深掘り解説",
              font=get_font(38, "bold"), fill=GOLD)
    catch = str(data.get("catch") or data.get("title") or "")
    font, lines, size = fit_text(draw, catch, 1140, 3, 185, 60, "black")
    y = 150
    for line in lines:
        draw.text((58, y + 8), line, font=font, fill=(0, 0, 0))
        draw.text((54, y), line, font=font, fill=TEXT,
                  stroke_width=6, stroke_fill=(0, 0, 0))
        y += int(size * 1.22)
    img.convert("RGB").save(out_path)


# ---------------------------------------------------------------- 音声・動画
def synthesize_tts(text, out_path):
    """edge-tts でナレーションMP3を生成する（rate +12%）。"""
    def _run():
        run_cmd([sys.executable, "-m", "edge_tts", "--voice", TTS_VOICE,
                 f"--rate={TTS_RATE}", "--text", text,
                 "--write-media", out_path], label="edge-tts")
    with_retry(_run, tries=3, delay=5, label="音声合成")


def audio_duration(path):
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, text=True)
    if proc.returncode != 0:
        fail(f"ffprobe で長さを取得できませんでした: {path}")
    return float(proc.stdout.strip())


def make_segment(slide_png, audio_mp3, out_path):
    """静止スライド＋音声のセグメント（ズーム演出なし）。"""
    duration = audio_duration(audio_mp3)
    total = duration + SCENE_PAD
    run_cmd(["ffmpeg", "-y", "-loop", "1", "-i", slide_png, "-i", audio_mp3,
             "-filter_complex", f"[1:a]apad=pad_dur={SCENE_PAD}[a]",
             "-map", "0:v", "-map", "[a]",
             "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "20", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
             "-t", f"{total:.3f}", out_path], label="ffmpeg セグメント生成")
    return duration


def make_chapter_segment(card_png, out_path, workdir):
    """章タイトルカード (1.5秒) ＋軽い切り替え効果音のセグメント。"""
    se_path = os.path.join(workdir, "se.wav")
    if not os.path.exists(se_path):
        run_cmd(["ffmpeg", "-y",
                 "-f", "lavfi", "-i", "sine=frequency=987.77:duration=0.12",
                 "-f", "lavfi", "-i", "sine=frequency=1318.51:duration=0.30",
                 "-filter_complex",
                 "[0:a][1:a]concat=n=2:v=0:a=1,volume=0.22,apad=pad_dur=2[a]",
                 "-map", "[a]", "-t", str(CARD_SECONDS), se_path],
                label="効果音生成")
    run_cmd(["ffmpeg", "-y", "-loop", "1", "-i", card_png, "-i", se_path,
             "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "20", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
             "-t", str(CARD_SECONDS), out_path], label="章カード生成")


def make_bgm(total_seconds, out_path):
    """FFmpeg のサイン波で落ち着いたアンビエントパッドを生成する。"""
    dur = f"{total_seconds:.1f}"
    run_cmd(["ffmpeg", "-y",
             "-f", "lavfi", "-i", f"sine=frequency=130.81:duration={dur}",
             "-f", "lavfi", "-i", f"sine=frequency=196.00:duration={dur}",
             "-f", "lavfi", "-i", f"sine=frequency=261.63:duration={dur}",
             "-f", "lavfi", "-i", f"sine=frequency=329.63:duration={dur}",
             "-filter_complex",
             "[0:a][1:a][2:a][3:a]amix=inputs=4:duration=longest:normalize=0,"
             "lowpass=f=520,"
             "volume='0.7+0.3*sin(2*PI*t/37)':eval=frame,"
             f"afade=t=in:st=0:d=3,afade=t=out:st={max(total_seconds - 5, 0):.1f}:d=5[a]",
             "-map", "[a]", out_path], label="BGM生成")


# ---------------------------------------------------------------- 字幕 (SRT)
def split_phrases(text, max_len=20):
    """字幕用に15〜20文字以内のフレーズへ分割する（文節の途中で切らない）。"""
    chunks, cur = [], ""
    for ch in text:
        cur += ch
        if ch in "。！？":
            chunks.append(cur)
            cur = ""
        elif ch == "、" and len(cur) >= 10:
            chunks.append(cur)
            cur = ""
        elif len(cur) >= max_len:
            # 直近の区切り候補（読点・助詞）の後ろで切る
            cut = max_len
            for j in range(len(cur) - 1, max_len - 8, -1):
                if cur[j] in "、はがをにへとのもや":
                    cut = j + 1
                    break
            chunks.append(cur[:cut])
            cur = cur[cut:]
    if cur:
        chunks.append(cur)
    # 短すぎる断片は前のフレーズに寄せる（多少の超過は許容）
    merged = []
    for c in chunks:
        if merged and len(c) <= 4:
            merged[-1] += c
        elif merged and len(merged[-1]) < 7 and len(merged[-1]) + len(c) <= max_len:
            merged[-1] += c
        else:
            merged.append(c)
    return [c for c in merged if c.strip()]


def srt_time(sec):
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# ---------------------------------------------------------------- YouTube投稿
def upload_video(video_path, thumb_path, data):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    client_id = os.environ.get("YOUTUBE_CLIENT_ID")
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET")
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN")
    if not (client_id and client_secret and refresh_token):
        fail("YouTube 認証情報 (CLIENT_ID / CLIENT_SECRET / REFRESH_TOKEN) が不足しています")

    creds = Credentials(token=None, refresh_token=refresh_token,
                        token_uri="https://oauth2.googleapis.com/token",
                        client_id=client_id, client_secret=client_secret,
                        scopes=["https://www.googleapis.com/auth/youtube.upload"])
    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)

    body = {
        "snippet": {
            "title": data.get("title", ""),
            "description": data.get("description", ""),
            "tags": data.get("tags", []),
            "categoryId": "27",  # 教育
        },
        "status": {"privacyStatus": VIDEO_PRIVACY,
                   "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(video_path, mimetype="video/mp4",
                            chunksize=8 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body,
                                      media_body=media)

    def _upload():
        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                log(f"アップロード中: {int(status.progress() * 100)}%")
        return response

    response = with_retry(_upload, tries=3, delay=15, label="YouTube アップロード")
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


# ---------------------------------------------------------------- メイン
def main():
    log("=== auto-kaisetsu-youtube v2 開始 ===")
    log(f"プライバシー設定: {VIDEO_PRIVACY} / TTS音声: {TTS_VOICE} ({TTS_RATE})")

    workdir = tempfile.mkdtemp(prefix="kaisetsu_")
    log(f"作業ディレクトリ: {workdir}")
    setup_fonts(workdir)

    history = load_history()
    past_themes = [v.get("theme", "") for v in history.get("videos", [])]
    log(f"過去テーマ数: {len(past_themes)}")

    data = generate_script(past_themes)
    scenes = data["scenes"]
    chapters = data.get("chapters") or []
    theme = data.get("theme", "")

    segments = []
    srt_lines = []
    srt_no = 1
    timeline = 0.0

    chapter_order = []
    for s in scenes:
        if s.get("chapter", 0) not in chapter_order:
            chapter_order.append(s.get("chapter", 0))

    seg_idx = 0
    for ch_no in chapter_order:
        ch_title = (chapters[ch_no].get("title", "")
                    if ch_no < len(chapters) else "")
        card_png = os.path.join(workdir, f"card_{ch_no}.png")
        render_chapter_card(ch_no + 1, ch_title, card_png)
        card_seg = os.path.join(workdir, f"seg_{seg_idx:04d}.mp4")
        seg_idx += 1
        make_chapter_segment(card_png, card_seg, workdir)
        segments.append(card_seg)
        timeline += CARD_SECONDS

        for scene in [s for s in scenes if s.get("chapter", 0) == ch_no]:
            idx = scenes.index(scene)
            slide_png = os.path.join(workdir, f"slide_{idx:04d}.png")
            render_slide(scene, idx, len(scenes), theme, ch_title,
                         slide_png, workdir)
            audio_mp3 = os.path.join(workdir, f"audio_{idx:04d}.mp3")
            synthesize_tts(scene.get("tts") or scene.get("narration", ""),
                           audio_mp3)
            seg_path = os.path.join(workdir, f"seg_{seg_idx:04d}.mp4")
            seg_idx += 1
            dur = make_segment(slide_png, audio_mp3, seg_path)
            segments.append(seg_path)
            # 字幕（表示用 narration をフレーズ分割して配置）
            phrases = split_phrases(scene.get("narration", ""))
            total_chars = sum(len(p) for p in phrases) or 1
            t = timeline
            for p in phrases:
                p_dur = dur * len(p) / total_chars
                srt_lines.append(
                    f"{srt_no}\n{srt_time(t)} --> {srt_time(t + p_dur)}\n{p}\n")
                srt_no += 1
                t += p_dur
            timeline += dur + SCENE_PAD
            if idx % 20 == 0:
                log(f"シーン処理中: {idx + 1} / {len(scenes)}")

    log(f"全セグメント生成完了: {len(segments)} 本 / 総尺 {timeline:.1f} 秒")

    # 結合
    list_path = os.path.join(workdir, "concat.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for seg in segments:
            f.write(f"file '{seg}'\n")
    joined = os.path.join(workdir, "joined.mp4")
    # 音声は再エンコードして単一の正常なAACストリームにする
    # （コピー結合だとサンプルレート混在で音声が壊れるため）
    run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_path,
             "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
             joined], label="ffmpeg 結合")

    # BGM 合成
    bgm_path = os.path.join(workdir, "bgm.wav")
    make_bgm(timeline, bgm_path)
    mixed = os.path.join(workdir, "mixed.mp4")
    run_cmd(["ffmpeg", "-y", "-i", joined, "-i", bgm_path,
             "-filter_complex",
             f"[1:a]volume={BGM_VOLUME}[bg];"
             "[0:a][bg]amix=inputs=2:duration=first:dropout_transition=0[a]",
             "-map", "0:v", "-map", "[a]", "-c:v", "copy",
             "-c:a", "aac", "-b:a", "160k", mixed], label="BGM合成")

    # 字幕焼き付け
    srt_path = os.path.join(workdir, "subs.srt")
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write("\n".join(srt_lines))
    font_name = "M PLUS 1p" if _FONT_FILES else "Noto Sans CJK JP"
    style = (f"FontName={font_name},FontSize=20,Bold=1,"
             "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
             "BackColour=&H7D000000,BorderStyle=3,Outline=1,Shadow=0,"
             "Alignment=2,MarginV=20")
    final_path = os.path.join(workdir, "final.mp4")
    proc = subprocess.run(
        ["ffmpeg", "-y", "-i", "mixed.mp4",
         "-vf", f"subtitles=subs.srt:force_style='{style}'",
         "-c:v", "libx264", "-preset", "medium", "-crf", "20",
         "-c:a", "copy", "final.mp4"],
        cwd=workdir, capture_output=True, text=True)
    if proc.returncode != 0:
        fail(f"字幕焼き付けが失敗しました:\n{(proc.stderr or '')[-3000:]}")
    log("字幕を焼き付けました")

    # サムネイル
    thumb_path = os.path.join(workdir, "thumbnail.png")
    render_thumbnail(data, thumb_path, workdir)

    # 投稿
    video_id = upload_video(final_path, thumb_path, data)
    url = f"https://www.youtube.com/watch?v={video_id}"
    log(f"動画URL: {url} （プライバシー: {VIDEO_PRIVACY}）")

    history.setdefault("videos", []).append({
        "date": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "theme": theme,
        "title": data.get("title", ""),
        "video_id": video_id,
        "privacy": VIDEO_PRIVACY,
    })
    save_history(history)
    log("history.json を更新しました")
    log("=== 完了 ===")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: 予期しないエラーが発生しました: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)
