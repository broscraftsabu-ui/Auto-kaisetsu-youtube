#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""企画100本一括生成: 5つのジャンル × 8本 ＋ オールジャンル60本を Gemini API で生成し、
topics_queue.json に保存して番号付きリストを標準出力に表示する。

使い方:
  GEMINI_API_KEY=... python research_topics.py [--append]

- 既存 topics_queue.json がある場合は、未使用（pending/approved）の企画を
  残したまま新規分を末尾に追加し、通し番号は最大IDの次から振る。
  --append を付けなくても同じ挙動（既存の採用済み企画を消さないため）。
- history.json の過去テーマ・ストックテーマと既存キューと重複しないよう
  プロンプトで回避し、生成後にもタイトル重複を除去する。
- 1カテゴリの生成に失敗しても、成功分は保存して続行する（部分保存）。
- topic_profile（ユーザーの採用実績から学習した好み）があれば生成
  プロンプトに注入し（目安7割は傾向に合う企画、3割は探索）、生成結果は
  好みスコアの高い順に並べ替えてから番号を振る。
"""
import json
import os
import sys
import time
from datetime import datetime, timezone

import topic_profile

BASE = os.path.dirname(os.path.abspath(__file__))
QUEUE_PATH = os.path.join(BASE, "topics_queue.json")
HISTORY_PATH = os.path.join(BASE, "history.json")
# 企画生成も安い順（2026-12-12 ユーザー指示。台本生成と揃える）。
# 上位モデルはフォールバックとして後ろに残す。
MODELS = ["gemini-3.5-flash-lite", "gemini-3.5-flash",
          "gemini-3-flash-preview", "gemini-3.8-flash", "gemini-4-hydrogen"]

# (カテゴリ名, ガイド, 生成本数)。5ジャンル×8本＋オールジャンル60本=100本。
# オールジャンルは20本×3回ループで生成する（1回の呼び出しで質を落とさないため）。
CATEGORIES = [
    ("逆説データ型",
     "常識とは真逆の統計・研究結果を起点にする"
     "（例:「〇〇する人ほど生産性が40%落ちる」）", 8),
    ("人生・時間シミュレーション型",
     "習慣を続けた場合の極端な未来数値を換算で見せる"
     "（例:「毎日スマホ3時間で人生の何年が消えるか」）", 8),
    ("上位層vs一般層比較型",
     "上位5%と残り95%の決定的な行動差を対比する", 8),
    ("脳のバグ・心理実験型",
     "人間の意志力が負ける脳科学メカニズムを検証する", 8),
    ("即効5分ハック検証型",
     "科学的に効果が期待できる仕事・勉強の仕組み化テクニックを"
     "5分で試せる形で検証する", 8),
    ("オールジャンル",
     "脳のバグ・心理・自己管理（先延ばし/やる気/集中力/スマホ依存/"
     "三日坊主/朝起きられない/完璧主義/決断疲れ）というチャンネルの"
     "ジャンル内で、5ジャンルの型に縛られない自由な切り口"
     "（日常あるある、習慣、睡眠、勉強法、人間関係の心理、感情、記憶、"
     "環境設計など幅広く）", 60),
]
SUB_TOPICS = ["先延ばし", "やる気", "集中力", "スマホ依存", "三日坊主",
              "朝起きられない", "完璧主義", "決断疲れ"]

PROMPT = """あなたはYouTube「人の心理・脳のバグ」解説チャンネルの企画担当です。
『データで語る棒人間』のような「意外な統計データ・心理実験・極端な
シミュレーション」を起点としたバズ企画を、切り口「{category}」
（{category_guide}）で{count}本考えてください。

# 条件
- ターゲットの悩みは仕事・勉強の自己管理（先延ばし/やる気/集中力/
  スマホ依存/三日坊主/朝起きられない/完璧主義/決断疲れ）から選ぶ
- title は30文字以内。「具体的な題材＋意外な結果」が単体で分かること
- hook_data は核となる数値データの切り口を1文で。具体的な数字を含めること。
  ただし捏造した統計を事実として断定しない書き方にすること
  （「〜という研究結果」と断定せず、「〜を100人で比べる切り口」
  「1日◯分×365日の換算」など、検証・換算の形で書く）
- visual_idea はアニメ演出案を1文で。次の演出名のどれかを含めること:
  crowd_sim（群衆シミュレーション）/ dynamic_chart（バウンドするグラフ）/
  camera_pan（横スクロール追従）/ character（キャラ連続モーション）
- ありきたりな一般論タイトルは禁止。逆説・極端な数値・比較で引くこと
- 以下と重複するテーマ・タイトルは絶対に避けること:
{avoid}

{profile}

# 出力形式（JSONのみ。前置き不要）
{{"topics": [
{{"title": "タイトル案（30文字以内）", "hook_data": "核となる数値データ",
  "visual_idea": "crowd_sim: 演出案", "sub_topic": "先延ばし"}}
]}}
"""


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_queue(queue):
    with open(QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(queue, f, ensure_ascii=False, indent=2)


def gemini_json(client, prompt):
    """モデルを順に試して JSON 応答を得る。失敗時は例外。"""
    last_err = None
    for model in MODELS:
        for attempt in range(2):
            try:
                resp = client.models.generate_content(
                    model=model, contents=prompt)
                text = (resp.text or "").strip()
                if text.startswith("```"):
                    text = text.strip("`")
                    if text.lower().startswith("json"):
                        text = text[4:]
                start, end = text.find("{"), text.rfind("}")
                if start < 0 or end <= start:
                    raise ValueError("JSONが見つかりません")
                return json.loads(text[start:end + 1])
            except Exception as e:  # noqa: BLE001
                last_err = e
                msg = str(e)
                if any(k in msg for k in ("404", "429", "503", "402")):
                    break  # 次のモデルへ
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Gemini生成に失敗: {last_err}")



def generate_topics(queue, history, client, log=print, on_progress=None):
    """新規企画100本（5ジャンル×8＋オールジャンル60）を生成して
    queue["topics"] 末尾に pending で追加し、追加分リストを返す。

    - id/label は既存最大IDの次から連番継続。
    - 既存キュー・history のテーマ・採用履歴タイトルと重複回避
      （プロンプト提示＋生成後除去）。
    - topic_profile の好み（7割傾向＋3割探索）をプロンプトに注入し、
      生成結果は好みスコア順に並べて番号を振る。
    - カテゴリ単位で失敗しても成功分は残す（部分成功）。
      on_progress(queue) があればチャンクごとに呼ぶ（部分保存用）。
    - queue の generated_at / updated_at / source を更新する。
      updated_at は history スナップショットとの新旧比較に使うため必須。
    """
    topics = queue.setdefault("topics", [])
    avoid_titles = [v.get("theme", "") for v in history.get("videos", [])]
    avoid_titles += [s.get("theme", "") for s in history.get("stock", [])]
    avoid_titles += [t.get("title", "") for t in topics]
    profile = queue.get("topic_profile") or {}
    avoid_titles += [e.get("title", "")
                     for e in profile.get("selection_history", [])]
    seen = {t.strip() for t in avoid_titles if t and t.strip()}
    next_id = max([int(t.get("id") or 0) for t in topics], default=0) + 1
    profile_block = topic_profile.profile_prompt_block(queue)
    if profile_block:
        log("topic_profile を生成プロンプトに注入します"
            f"（rules {len(queue['topic_profile']['rules'])}件）")

    new_topics = []
    for category, guide, total in CATEGORIES:
        for chunk_start in range(0, total, 20):
            count = min(20, total - chunk_start)
            avoid = "\n".join(f"- {t}" for t in sorted(seen)[-120:]) \
                or "（なし）"
            prompt = PROMPT.format(category=category, category_guide=guide,
                                   count=count, avoid=avoid,
                                   profile=profile_block)
            try:
                data = gemini_json(client, prompt)
            except Exception as e:  # noqa: BLE001
                log(f"警告: {category} の生成に失敗（スキップ）: {e}")
                continue
            candidates = []
            for item in data.get("topics") or []:
                title = str(item.get("title") or "").strip()[:30]
                if not title or title in seen:
                    continue
                seen.add(title)
                sub = str(item.get("sub_topic") or "").strip()
                cand = {
                    "title": title,
                    "hook_data": str(item.get("hook_data") or "").strip(),
                    "visual_idea": str(item.get("visual_idea") or "").strip(),
                    "category": category,
                    "sub_topic": sub if sub in SUB_TOPICS else "集中力",
                }
                cand["_score"] = topic_profile.score_topic(cand, queue)
                candidates.append(cand)
            candidates.sort(key=lambda c: -c["_score"])
            got = 0
            for cand in candidates:
                topic = {
                    "id": next_id,
                    "label": f"#{next_id:03d}",
                    "title": cand["title"],
                    "hook_data": cand["hook_data"],
                    "visual_idea": cand["visual_idea"],
                    "category": category,
                    "sub_topic": cand["sub_topic"],
                    "status": "pending",
                    "preference_score": cand["_score"],
                }
                next_id += 1
                topics.append(topic)
                new_topics.append(topic)
                got += 1
                if got >= count:
                    break
            now = datetime.now(timezone.utc).isoformat()
            queue["generated_at"] = now
            queue["updated_at"] = now
            queue["source"] = "research_topics.py"
            if on_progress:
                on_progress(queue)
            log(f"{category}: {got}本生成（累計キュー {len(topics)}本）")
    return new_topics


def main():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print("ERROR: 環境変数 GEMINI_API_KEY が設定されていません",
              file=sys.stderr)
        return 1
    from google import genai
    client = genai.Client(api_key=api_key)

    queue = load_json(QUEUE_PATH, {"version": 1, "topics": []})
    history = load_json(HISTORY_PATH, {})
    new_topics = generate_topics(
        queue, history, client,
        log=lambda m: print(m, file=sys.stderr),
        on_progress=save_queue)
    save_queue(queue)

    print(f"\n=== 企画一覧（新規 {len(new_topics)}本 / キュー全体 "
          f"{len(queue.get('topics') or [])}本） ===")
    for t in new_topics:
        print(f"{t['label']} {t['title']} | {t['hook_data']}")
    print("\n採用する場合はチャットで番号を指定してください"
          "（例: 1-20, 35, 42を採用）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
