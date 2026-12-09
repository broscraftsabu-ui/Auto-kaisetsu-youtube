#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto-kaisetsu-youtube: YouTube解説動画 自動生成・投稿パイプライン

ジャンル: 日常の「なぜ？」× 地理・科学・インフラの仕組み深掘り解説
処理の流れ:
  1. history.json を読み、過去テーマと重ならない新テーマを Gemini に選定させる
  2. Gemini (gemini-2.5-flash) に台本全体の構造化JSONを生成させる
  3. Pillow / Matplotlib で図解スライドPNG (1920x1080) を 32〜36 枚描画
  4. edge-tts でスライドごとのナレーションMP3を生成
  5. ffmpeg でズームパン効果付き動画を合成
  6. サムネイルPNG (1280x720) を生成
  7. YouTube Data API v3 でアップロードし、history.json へ記録

字幕について:
  字幕は ffmpeg の subtitles/drawtext フィルタではなく、各スライド画像の
  下部に「字幕帯」としてナレーション文を描画する方式を採用している。
  フォント指定やフィルタチェーンの煩雑さを避け、GitHub Actions 上でも
  確実に焼き付けられるようにするため。

秘密情報はすべて環境変数から読む（ハードコード禁止）:
  GEMINI_API_KEY, YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET,
  YOUTUBE_REFRESH_TOKEN, VIDEO_PRIVACY(任意), TTS_VOICE(任意)
"""

import glob
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime

# ---------------------------------------------------------------- 定数
WIDTH, HEIGHT = 1920, 1080
FPS = 30
MODEL = "gemini-3.5-flash-lite"
# 利用可能なモデルを上から順に試す（上位モデルが使えれば台本の質が上がる）
MODELS = ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3-flash"]
SLIDE_MIN = 32
SLIDE_MAX = 36
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

VIDEO_PRIVACY = os.environ.get("VIDEO_PRIVACY", "private")
TTS_VOICE = os.environ.get("TTS_VOICE", "ja-JP-KeitaNeural")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HISTORY_PATH = os.path.join(BASE_DIR, "history.json")

# 色
BG = (15, 23, 42)          # 濃紺
PANEL = (30, 41, 59)       # スレート
ACCENT = (56, 189, 248)    # 水色
ACCENT2 = (250, 204, 21)   # 黄
TEXT = (241, 245, 249)     # ほぼ白
SUBTEXT = (148, 163, 184)  # グレー


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


def with_retry(func, tries=3, delay=5, label="処理"):
    """API呼び出し用の最小限のリトライ。"""
    last = None
    for i in range(tries):
        try:
            return func()
        except Exception as e:  # noqa: BLE001
            last = e
            log(f"{label} に失敗 ({i + 1}/{tries}): {e}")
            if i < tries - 1:
                time.sleep(delay * (i + 1))
    raise last


def run_cmd(cmd, label="コマンド"):
    """subprocess で外部コマンドを実行し、失敗時は非ゼロ終了する。"""
    log(f"実行: {' '.join(str(c) for c in cmd[:3])} ...")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stdout[-2000:], file=sys.stderr)
        print(proc.stderr[-2000:], file=sys.stderr)
        fail(f"{label} が失敗しました (exit={proc.returncode})")
    return proc


# ---------------------------------------------------------------- フォント
def find_font_path():
    """Noto Sans CJK JP のフォントファイルを探索する。"""
    candidates = [
        "/usr/share/fonts/opentype/noto/NotoSansCJKjp-Regular.otf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKjp-Bold.otf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    for pattern in ("/usr/share/fonts/**/NotoSansCJK*.otf",
                    "/usr/share/fonts/**/NotoSansCJK*.ttc",
                    "/usr/share/fonts/**/NotoSansJP*.otf"):
        hits = sorted(glob.glob(pattern, recursive=True))
        if hits:
            return hits[0]
    return None


FONT_PATH = find_font_path()


def get_font(size):
    from PIL import ImageFont
    if FONT_PATH is None:
        log("警告: 日本語フォントが見つかりません。デフォルトフォントで描画します"
            "（GitHub Actions では fonts-noto-cjk を入れてください）")
        return ImageFont.load_default()
    return ImageFont.truetype(FONT_PATH, size)


def wrap_text(draw, text, font, max_width):
    """ピクセル幅に収まるよう文字単位で折り返す。"""
    lines, cur = [], ""
    for ch in text:
        trial = cur + ch
        if draw.textlength(trial, font=font) <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


# ---------------------------------------------------------------- 履歴
def load_history():
    if not os.path.exists(HISTORY_PATH):
        return {"videos": []}
    with open(HISTORY_PATH, encoding="utf-8") as f:
        return json.load(f)


def save_history(history):
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- Gemini
PROMPT_TEMPLATE = """あなたはYouTube解説チャンネルの企画・脚本担当です。
ジャンルは「日常の『なぜ？』× 地理・科学・インフラの仕組み深掘り解説」です。
身近な疑問を切り口に、地理・科学・インフラの仕組みを深掘りする、
知的好奇心を刺激する解説動画の台本を1本分、構造化JSONで作成してください。

# 過去に扱ったテーマ（これらと重なるテーマは絶対に避けること）
{past_themes}

# 要件
- テーマは過去テーマと重ならない新しいものを、あなた自身が選ぶこと
- この台本は前半・後半の2回に分けて作ります。これは前半です
- 前半のスライドは 18 枚（1〜18枚目）
- 各スライドのナレーションは 必ず100〜120 文字、落ち着いた丁寧な語り口
- 構成: 1〜2枚目=導入（疑問の提示）、3〜6枚目=背景と基礎知識、
  7〜14枚目=仕組みの核心、15〜18枚目=深掘り（具体例・数字）
- 後半（19枚目以降）は次回に作るので、18枚目は後半への引きになる内容で終えること
- 各スライドには図解タイプを1つ指定する: "diagram"（仕組み図）, "chart"（棒グラフ）,
  "table"（比較表）, "map"（地図風グラフィック）, "text"（文字中心）のいずれか
- "chart" のスライドには chart_labels（項目名の配列）と chart_values（数値の配列）を付ける
- "table" のスライドには table_rows（先頭行は見出し行の二次元配列）を付ける
- "diagram" のスライドには diagram_labels（箱のラベル、最大4つ）を付ける
- "map" のスライドには map_points（地名の配列、最大5つ）を付ける
- body はスライドに表示する短い箇条書き（1項目40文字以内、最大4項目）

# 出力形式（JSONのみを出力すること。前置きや説明文は不要）
{{
  "theme": "テーマ（短い題名）",
  "title": "YouTube動画タイトル（40文字以内、興味を引く表現）",
  "description": "概要欄の文章（300文字程度。内容紹介とチャプター風の要約）",
  "tags": ["タグ1", "タグ2", "タグ3", "タグ4", "タグ5"],
  "slides": [
    {{
      "heading": "スライド見出し",
      "body": ["箇条書き1", "箇条書き2"],
      "diagram_type": "diagram",
      "diagram_title": "図のタイトル",
      "diagram_labels": ["要素1", "要素2", "要素3"],
      "chart_labels": [],
      "chart_values": [],
      "table_rows": [],
      "map_points": [],
      "narration": "このスライドのナレーション文"
    }}
  ]
}}
"""

PROMPT_PART2 = """あなたはYouTube解説チャンネルの脚本担当です。
テーマ『{theme}』（動画タイトル: {title}）の台本の後半を作成してください。

# 前半のスライド見出し（この続きを作ること。内容を重複させないこと）
{headings}

# 要件
- 後半のスライドは {start}〜{end} 枚目にあたる {count} 枚
- 各スライドのナレーションは 必ず100〜120 文字、落ち着いた丁寧な語り口
- 構成: 前半の続き（応用・比較・具体例）→ 意外な事実や例外 → 最後の1枚はまとめ
- 各スライドには図解タイプを1つ指定する: "diagram", "chart", "table", "map", "text"
- "chart" には chart_labels と chart_values、"table" には table_rows（先頭行は見出し行）、
  "diagram" には diagram_labels（最大4つ）、"map" には map_points（地名、最大5つ）を付ける
- body はスライドに表示する短い箇条書き（1項目40文字以内、最大4項目）

# 出力形式（JSONのみ。前置きや説明文は不要）
{{
  "slides": [
    {{
      "heading": "スライド見出し",
      "body": ["箇条書き1", "箇条書き2"],
      "diagram_type": "diagram",
      "diagram_title": "図のタイトル",
      "diagram_labels": ["要素1", "要素2", "要素3"],
      "chart_labels": [],
      "chart_values": [],
      "table_rows": [],
      "map_points": [],
      "narration": "このスライドのナレーション文"
    }}
  ]
}}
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
    """Gemini にテーマ選定と台本JSON生成をさせる（前半・後半の2回生成）。"""
    from google import genai

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        fail("環境変数 GEMINI_API_KEY が設定されていません")
    client = genai.Client(api_key=api_key)

    past = "\n".join(f"- {t}" for t in past_themes) if past_themes else "（まだありません）"
    data = _gemini_json(client, PROMPT_TEMPLATE.format(past_themes=past))
    slides1 = data.get("slides") or []
    if not data.get("title") or not slides1:
        fail("Gemini の出力に title / slides が含まれていません")
    log(f"台本前半ができました: {len(slides1)} 枚")

    headings = "\n".join(f"{i + 1}. {s.get('heading', '')}"
                         for i, s in enumerate(slides1))
    start = len(slides1) + 1
    end = SLIDE_MAX
    part2 = _gemini_json(client, PROMPT_PART2.format(
        theme=data.get("theme", ""), title=data.get("title", ""),
        headings=headings, start=start, end=end, count=end - start + 1))
    slides2 = part2.get("slides") or []
    data["slides"] = slides1 + slides2

    slides = data["slides"]
    if not (28 <= len(slides) <= 40):
        log(f"警告: スライド数が想定範囲外です ({len(slides)} 枚)")
    total_chars = sum(len(s.get("narration", "")) for s in slides)
    log(f"台本生成完了: テーマ『{data.get('theme')}』 スライド {len(slides)} 枚 / "
        f"ナレーション合計 {total_chars} 文字")
    if not (2500 <= total_chars <= 4200):
        log("警告: ナレーション総文字数が目安 (3,000〜3,600) から外れています")
    return data


# ---------------------------------------------------------------- 図解描画
def render_chart_png(slide, out_path):
    """Matplotlib で棒グラフPNGを生成する。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    if FONT_PATH:
        try:
            font_manager.fontManager.addfont(FONT_PATH)
            plt.rcParams["font.family"] = font_manager.FontProperties(
                fname=FONT_PATH).get_name()
        except Exception as e:  # noqa: BLE001
            log(f"警告: Matplotlib へのフォント登録に失敗: {e}")

    labels = [str(x) for x in (slide.get("chart_labels") or [])][:8]
    values = []
    for v in (slide.get("chart_values") or [])[:8]:
        try:
            values.append(float(v))
        except (TypeError, ValueError):
            values.append(0.0)
    if not labels or not values:
        labels, values = ["データなし"], [0.0]
    n = min(len(labels), len(values))
    labels, values = labels[:n], values[:n]

    fig, ax = plt.subplots(figsize=(11, 4.6), dpi=100)
    fig.patch.set_alpha(0)
    ax.set_facecolor("none")
    bars = ax.bar(labels, values, color="#38bdf8", edgecolor="#0ea5e9")
    for bar, v in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(),
                f"{v:g}", ha="center", va="bottom", color="white", fontsize=13)
    ax.tick_params(colors="white", labelsize=12)
    for spine in ax.spines.values():
        spine.set_color("#94a3b8")
    ax.yaxis.grid(True, color="#334155", linewidth=0.6)
    ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(out_path, transparent=True)
    plt.close(fig)


def draw_diagram(draw, slide, box):
    """仕組み図: 箱と矢印を横に並べる。"""
    x0, y0, x1, y1 = box
    labels = [str(x) for x in (slide.get("diagram_labels") or [])][:4]
    if not labels:
        labels = ["要素1", "要素2", "要素3"]
    font = get_font(40)
    n = len(labels)
    gap = 60
    bw = (x1 - x0 - gap * (n - 1)) // n
    bh = 220
    by = y0 + (y1 - y0 - bh) // 2
    for i, label in enumerate(labels):
        bx = x0 + i * (bw + gap)
        draw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=24,
                               fill=PANEL, outline=ACCENT, width=4)
        lines = wrap_text(draw, label, font, bw - 40)
        ty = by + (bh - len(lines) * 52) // 2
        for line in lines[:3]:
            w = draw.textlength(line, font=font)
            draw.text((bx + (bw - w) / 2, ty), line, font=font, fill=TEXT)
            ty += 52
        if i < n - 1:
            ax_ = bx + bw + 8
            ay = by + bh // 2
            draw.line([ax_, ay, ax_ + gap - 16, ay], fill=ACCENT2, width=8)
            draw.polygon([(ax_ + gap - 16, ay - 14), (ax_ + gap - 16, ay + 14),
                          (ax_ + gap + 6, ay)], fill=ACCENT2)


def draw_table(draw, slide, box):
    """比較表を描く。"""
    x0, y0, x1, y1 = box
    rows = slide.get("table_rows") or []
    rows = [[str(c) for c in r] for r in rows][:6]
    if not rows:
        rows = [["項目", "内容"], ["データなし", ""]]
    cols = max(len(r) for r in rows)
    rows = [r + [""] * (cols - len(r)) for r in rows]
    rh = min(90, (y1 - y0) // len(rows))
    cw = (x1 - x0) // cols
    font = get_font(36)
    for ri, row in enumerate(rows):
        for ci, cell in enumerate(row):
            cx, cy = x0 + ci * cw, y0 + ri * rh
            fill = (51, 65, 85) if ri == 0 else PANEL
            draw.rectangle([cx, cy, cx + cw, cy + rh], fill=fill,
                           outline=(100, 116, 139), width=2)
            lines = wrap_text(draw, cell, font, cw - 30)
            ty = cy + (rh - len(lines) * 44) // 2
            for line in lines[:2]:
                draw.text((cx + 15, ty), line, font=font, fill=TEXT)
                ty += 44


def draw_map(draw, slide, box):
    """地図風グラフィック: 陸地風のブロブと地点ピンを描く。"""
    import random
    x0, y0, x1, y1 = box
    rnd = random.Random(hash(slide.get("heading", "")) & 0xFFFF)
    # 陸地（楕円の集合）
    for _ in range(14):
        cx = rnd.randint(x0 + 150, x1 - 150)
        cy = rnd.randint(y0 + 120, y1 - 120)
        r = rnd.randint(90, 220)
        draw.ellipse([cx - r, cy - r * 0.7, cx + r, cy + r * 0.7],
                     fill=(21, 60, 48), outline=(34, 120, 80), width=3)
    # 川・運河風のライン
    pts = [(rnd.randint(x0 + 60, x1 - 60), rnd.randint(y0 + 60, y1 - 60))
           for _ in range(5)]
    draw.line(pts, fill=ACCENT, width=6)
    # 地点ピン
    points = [str(p) for p in (slide.get("map_points") or [])][:5]
    if not points:
        points = ["地点"]
    font = get_font(38)
    for name in points:
        cx = rnd.randint(x0 + 160, x1 - 260)
        cy = rnd.randint(y0 + 100, y1 - 160)
        draw.ellipse([cx - 16, cy - 16, cx + 16, cy + 16], fill=ACCENT2,
                     outline=(0, 0, 0), width=3)
        draw.text((cx + 26, cy - 24), name, font=font, fill=TEXT)


def draw_diagram_area(img, slide):
    """スライド中央の図解エリアを diagram_type に応じて描画する。"""
    from PIL import Image, ImageDraw
    draw = ImageDraw.Draw(img, "RGBA")
    box = (110, 330, WIDTH - 110, 800)
    dtype = (slide.get("diagram_type") or "text").lower()
    title = slide.get("diagram_title") or ""
    if title:
        f = get_font(38)
        draw.text((120, 285), title, font=f, fill=ACCENT2)
    if dtype == "chart":
        tmp = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "_chart_tmp.png")
        render_chart_png(slide, tmp)
        chart = Image.open(tmp).convert("RGBA")
        chart.thumbnail((box[2] - box[0], box[3] - box[1]))
        img.paste(chart, (box[0] + (box[2] - box[0] - chart.width) // 2,
                          box[1] + (box[3] - box[1] - chart.height) // 2), chart)
        os.remove(tmp)
    elif dtype == "table":
        draw_table(draw, slide, box)
    elif dtype == "map":
        draw_map(draw, slide, box)
    elif dtype == "diagram":
        draw_diagram(draw, slide, box)
    else:  # text: body を大きく表示するため図解エリアは使わない
        pass
    return dtype


def render_slide(slide, index, total, theme, out_path):
    """1枚のスライドPNG (1920x1080) を描画する。下部に字幕帯を含む。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(img, "RGBA")

    # ヘッダー
    draw.rectangle([0, 0, WIDTH, 12], fill=ACCENT)
    # 進行バー（全体の何割まで進んだか）
    prog_w = int(WIDTH * (index + 1) / max(total, 1))
    draw.rectangle([0, 12, prog_w, 20], fill=ACCENT2)
    draw.text((80, 40), theme, font=get_font(34), fill=SUBTEXT)
    num = f"{index + 1} / {total}"
    f_num = get_font(34)
    draw.text((WIDTH - 80 - draw.textlength(num, font=f_num), 40),
              num, font=f_num, fill=SUBTEXT)

    # 見出し
    f_head = get_font(64)
    y = 105
    for line in wrap_text(draw, slide.get("heading", ""), f_head, WIDTH - 160)[:2]:
        draw.text((80, y), line, font=f_head, fill=TEXT)
        y += 80

    dtype = draw_diagram_area(img, slide)
    draw = ImageDraw.Draw(img, "RGBA")

    # 本文（箇条書き）。text タイプは図解エリアにも本文を流す
    f_body = get_font(44 if dtype == "text" else 40)
    body_y = 360 if dtype == "text" else 820
    for item in (slide.get("body") or [])[:4]:
        for line in wrap_text(draw, f"・{item}", f_body, WIDTH - 200)[:2]:
            draw.text((100, body_y), line, font=f_body, fill=TEXT)
            body_y += 56
        if body_y > 880:
            break

    # 字幕帯（ナレーション文を下部に焼き付け）
    band_h = 170
    draw.rectangle([0, HEIGHT - band_h, WIDTH, HEIGHT], fill=(0, 0, 0))
    draw.rectangle([0, HEIGHT - band_h, WIDTH, HEIGHT - band_h + 4], fill=ACCENT)
    f_sub = get_font(40)
    lines = wrap_text(draw, slide.get("narration", ""), f_sub, WIDTH - 160)[:3]
    ty = HEIGHT - band_h + (band_h - len(lines) * 52) // 2
    for line in lines:
        w = draw.textlength(line, font=f_sub)
        draw.text(((WIDTH - w) / 2, ty), line, font=f_sub, fill=(255, 255, 255))
        ty += 52

    img.save(out_path)


def render_thumbnail(data, out_path):
    """サムネイルPNG (1280x720) を生成する。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1280, 720), BG)
    draw = ImageDraw.Draw(img, "RGBA")
    draw.rectangle([0, 0, 1280, 14], fill=ACCENT2)
    draw.rectangle([0, 560, 1280, 720], fill=PANEL)
    draw.text((60, 590), "日常の『なぜ？』を深掘り解説", font=get_font(44),
              fill=ACCENT)
    f_title = get_font(84)
    y = 90
    for line in wrap_text(draw, data.get("title", ""), f_title, 1160)[:4]:
        draw.text((60, y), line, font=f_title, fill=TEXT)
        y += 105
    img.save(out_path)


# ---------------------------------------------------------------- 音声・動画
def synthesize_tts(text, out_path):
    """edge-tts でナレーションMP3を生成する。"""
    def _run():
        run_cmd([sys.executable, "-m", "edge_tts", "--voice", TTS_VOICE,
                 "--text", text, "--write-media", out_path],
                label="edge-tts")
    with_retry(_run, tries=3, delay=5, label="音声合成")


def audio_duration(path):
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, text=True)
    if proc.returncode != 0:
        fail(f"ffprobe で長さを取得できませんでした: {path}")
    return float(proc.stdout.strip())


def make_segment(slide_png, audio_mp3, index, out_path):
    """ズームパン付きの1スライド分セグメント動画を作る。

    スライド間に 0.45 秒の無音（間）を入れて聞き取りやすくする。
    """
    duration = audio_duration(audio_mp3)
    pad = 0.45
    total_dur = duration + pad
    frames = max(1, int(total_dur * FPS))
    if index % 2 == 0:  # ズームイン
        zexpr = "min(1+0.0012*on,1.25)"
    else:               # ズームアウト
        zexpr = "if(eq(on,0),1.25,max(1.25-0.0012*on,1))"
    vf = (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
          f"crop={WIDTH}:{HEIGHT},"
          f"zoompan=z='{zexpr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
          f":d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS},format=yuv420p")
    run_cmd(["ffmpeg", "-y", "-loop", "1", "-i", slide_png, "-i", audio_mp3,
             "-filter_complex", f"[0:v]{vf}[v];[1:a]apad=pad_dur={pad}[a]",
             "-map", "[v]", "-map", "[a]",
             "-c:v", "libx264", "-preset", "medium", "-crf", "20",
             "-c:a", "aac", "-b:a", "160k",
             "-t", f"{total_dur:.3f}", out_path],
            label="ffmpeg セグメント生成")
    return total_dur


def concat_segments(segments, out_path, workdir):
    list_path = os.path.join(workdir, "concat.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for seg in segments:
            f.write(f"file '{seg}'\n")
    run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_path,
             "-c", "copy", out_path], label="ffmpeg 結合")


# ---------------------------------------------------------------- アップロード
def upload_to_youtube(video_path, thumb_path, data):
    """YouTube Data API v3 で動画とサムネイルをアップロードする。"""
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    client_id = os.environ.get("YOUTUBE_CLIENT_ID")
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET")
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN")
    if not (client_id and client_secret and refresh_token):
        fail("YouTube 認証用の環境変数が不足しています "
             "(YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REFRESH_TOKEN)")

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=SCOPES,
    )
    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": data.get("title", "解説動画"),
            "description": data.get("description", ""),
            "tags": data.get("tags", []),
            "categoryId": "27",  # 教育
            "defaultLanguage": "ja-JP",
        },
        "status": {
            "privacyStatus": VIDEO_PRIVACY,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(video_path, mimetype="video/mp4", resumable=True)

    def _insert():
        req = youtube.videos().insert(part="snippet,status", body=body,
                                      media_body=media)
        resp = None
        while resp is None:
            status, resp = req.next_chunk()
            if status:
                log(f"アップロード中: {int(status.progress() * 100)}%")
        return resp

    resp = with_retry(_insert, tries=2, delay=15, label="YouTube アップロード")
    video_id = resp["id"]
    log(f"アップロード完了: https://www.youtube.com/watch?v={video_id}")

    if thumb_path and os.path.exists(thumb_path):
        def _thumb():
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(thumb_path, mimetype="image/png"),
            ).execute()
        with_retry(_thumb, tries=3, delay=5, label="サムネイル設定")
        log("サムネイルを設定しました")
    return video_id


# ---------------------------------------------------------------- メイン
def main():
    log("=== auto-kaisetsu-youtube 開始 ===")
    log(f"プライバシー設定: {VIDEO_PRIVACY} / TTS音声: {TTS_VOICE}")
    if FONT_PATH:
        log(f"使用フォント: {FONT_PATH}")

    history = load_history()
    past_themes = [v.get("theme", "") for v in history.get("videos", [])]
    log(f"過去テーマ数: {len(past_themes)}")

    # 台本の分量が目安に届かない場合は生成し直す（最大3回、最良のものを採用）
    data = None
    best = None
    for attempt in range(3):
        cand = generate_script(past_themes)
        n = len(cand["slides"])
        total = sum(len(s.get("narration", "")) for s in cand["slides"])
        score = (min(n, SLIDE_MAX), total)
        if best is None or score > best[0]:
            best = (score, cand)
        if SLIDE_MIN <= n <= SLIDE_MAX and 2800 <= total <= 3800:
            data = cand
            break
        log(f"台本の分量が目安外のため再生成します ({attempt + 1}/3): {n} 枚 / {total} 文字")
    if data is None:
        data = best[1]
    slides = data["slides"]
    theme = data.get("theme", "")

    workdir = tempfile.mkdtemp(prefix="kaisetsu_")
    log(f"作業ディレクトリ: {workdir}")

    # スライド描画
    slide_pngs = []
    for i, slide in enumerate(slides):
        p = os.path.join(workdir, f"slide_{i:03d}.png")
        render_slide(slide, i, len(slides), theme, p)
        slide_pngs.append(p)
    log(f"スライド描画完了: {len(slide_pngs)} 枚")

    # サムネイル
    thumb_path = os.path.join(workdir, "thumbnail.png")
    render_thumbnail(data, thumb_path)

    # 音声合成 + セグメント生成
    segments = []
    total_sec = 0.0
    for i, slide in enumerate(slides):
        narration = (slide.get("narration") or "").strip()
        if not narration:
            log(f"警告: スライド {i + 1} のナレーションが空のためスキップ")
            continue
        mp3 = os.path.join(workdir, f"audio_{i:03d}.mp3")
        synthesize_tts(narration, mp3)
        seg = os.path.join(workdir, f"seg_{i:03d}.mp4")
        total_sec += make_segment(slide_pngs[i], mp3, i, seg)
        segments.append(seg)
    if not segments:
        fail("セグメントが1つも生成できませんでした")
    log(f"動画の長さ: 約 {total_sec / 60:.1f} 分")

    video_path = os.path.join(workdir, "video.mp4")
    concat_segments(segments, video_path, workdir)

    video_id = upload_to_youtube(video_path, thumb_path, data)

    history.setdefault("videos", []).append({
        "date": datetime.now().strftime("%Y-%m-%d"),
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
