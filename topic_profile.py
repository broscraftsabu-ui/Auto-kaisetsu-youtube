#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""企画の好み学習プロファイル（topics_queue.json 内の topic_profile）。

台本用の history.json edit_profile.rules の企画版。ユーザーが企画を
採用するたびに selection_history へ記録し、stats を更新する。
rules は採用傾向の分析結果で、Muse が選択の蓄積に合わせて更新する
（自動再抽出はしない）。research_topics.py は生成プロンプトに
rules＋採用例を注入し、生成結果を好みスコア順に並べ替える。
"""
import re
from datetime import datetime, timezone

# 初回選定（2026-12-11、旧構成5ジャンル×20本=100本から29本採用）の
# 提示数。カテゴリ別採用率の分母として使う。オールジャンルは未提示。
FIRST_ROUND_PRESENTED = {
    "逆説データ型": 20,
    "人生・時間シミュレーション型": 20,
    "上位層vs一般層比較型": 20,
    "脳のバグ・心理実験型": 20,
    "即効5分ハック検証型": 20,
}


def ensure_profile(queue):
    """queue に topic_profile が無ければ作って返す。"""
    profile = queue.get("topic_profile")
    if not isinstance(profile, dict):
        profile = {}
        queue["topic_profile"] = profile
    profile.setdefault("selection_history", [])
    profile.setdefault("rules", [])
    profile.setdefault("stats", {})
    profile.setdefault("rules_updated_at", None)
    profile.setdefault("note",
                       "rulesは採用傾向の分析結果（Museが更新）。"
                       "selection_history/statsは採用のたびに自動更新。")
    return profile


def recompute_stats(queue):
    """現在のキュー状態からカテゴリ別・sub_topic別 stats を再計算する。

    pending は「未採用（却下）」ではなく未選定を含むため、採用率は
    初回選定の提示数ベース（first_round_rate）を併記する。
    """
    profile = ensure_profile(queue)
    topics = queue.get("topics") or []
    history = profile["selection_history"]
    first_selected = {}
    for entry in history:
        if entry.get("round") == "first" and entry.get("action") == "approved":
            cat = entry.get("category", "")
            first_selected[cat] = first_selected.get(cat, 0) + 1

    def blank():
        return {"approved": 0, "pending": 0, "done": 0, "total_in_queue": 0}

    by_category, by_sub_topic = {}, {}
    for t in topics:
        for table, key in ((by_category, t.get("category", "")),
                           (by_sub_topic, t.get("sub_topic", ""))):
            row = table.setdefault(key, blank())
            row["total_in_queue"] += 1
            if t.get("status") in row:
                row[t["status"]] += 1
    for cat, row in by_category.items():
        presented = FIRST_ROUND_PRESENTED.get(cat)
        row["first_round_presented"] = presented
        row["first_round_selected"] = first_selected.get(cat, 0) \
            if presented else None
        row["first_round_rate"] = (
            round(first_selected.get(cat, 0) / presented, 3)
            if presented else None)
    total_approved = sum(r["approved"] + r["done"]
                         for r in by_category.values())
    for row in by_sub_topic.values():
        row["share_of_approved"] = (
            round((row["approved"] + row["done"]) / total_approved, 3)
            if total_approved else None)
    profile["stats"] = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "total_in_queue": len(topics),
        "approved_or_done": total_approved,
        "selection_events": len(history),
        "by_category": by_category,
        "by_sub_topic": by_sub_topic,
        "note": "pendingは未選定を含む（却下ではない）。"
                "カテゴリ採用率は初回選定（各20本提示）ベースの"
                "first_round_rateを見ること。オールジャンルは初回未提示。",
    }
    return profile["stats"]


def record_selection(queue, topics, action="approved", at=None, round_=None):
    """採用（または取り消し）を selection_history に追記し stats を更新。"""
    profile = ensure_profile(queue)
    at = at or datetime.now(timezone.utc).isoformat()
    for t in topics:
        entry = {
            "id": t.get("id"),
            "label": t.get("label"),
            "title": t.get("title", ""),
            "category": t.get("category", ""),
            "sub_topic": t.get("sub_topic", ""),
            "action": action,
            "at": at,
        }
        if round_:
            entry["round"] = round_
        profile["selection_history"].append(entry)
    recompute_stats(queue)
    return profile


def approved_examples(queue, limit=20):
    """採用済みタイトル例（新しい順・重複除去、最大 limit 本）。"""
    profile = ensure_profile(queue)
    titles, seen = [], set()
    for entry in reversed(profile["selection_history"]):
        title = entry.get("title", "")
        if entry.get("action") == "approved" and title and title not in seen:
            seen.add(title)
            titles.append(title)
            if len(titles) >= limit:
                break
    if not titles:  # 履歴が無い場合は現在の approved から拾う
        titles = [t.get("title", "") for t in queue.get("topics") or []
                  if t.get("status") in ("approved", "done")][:limit]
    return titles


def profile_prompt_block(queue, limit=20):
    """生成プロンプトへ注入する好みブロック。学習データが無ければ空文字。"""
    profile = ensure_profile(queue)
    rules = [r for r in profile["rules"] if str(r).strip()]
    examples = approved_examples(queue, limit)
    if not rules and not examples:
        return ""
    lines = ["# ユーザーの企画の好み（過去の採用実績から学習）",
             "生成する企画の目安7割は下記の傾向に合うものにし、"
             "残り3割は傾向に縛られない新しい切り口の探索にすること。"]
    if rules:
        lines.append("## 採用されやすい傾向（rules）")
        lines += [f"- {r}" for r in rules]
    if examples:
        lines.append("## 実際に採用された企画タイトル例")
        lines += [f"- {t}" for t in examples]
    return "\n".join(lines) + "\n"


def score_topic(topic, queue):
    """好み傾向との一致度スコア（生成結果の並べ替え用、大きいほど好み寄り）。

    rules の根拠（逆説「〜ほど」型・具体数値・疑問形・人/脳主語）と
    カテゴリ初回採用率・sub_topic 採用構成比から機械的に算出する。
    """
    title = str(topic.get("title") or "")
    hook = str(topic.get("hook_data") or "")
    score = 0.0
    if "ほど" in title:
        score += 2.0                      # 逆説「〜ほど」型（採用6/29）
    if re.search(r"\d", title):
        score += 1.5                      # タイトルに具体数値（採用11/29）
    if re.search(r"(何年|何日|何時間|何倍|どうなるか|のか|か)$", title):
        score += 1.0                      # 損失・変化を問う疑問形（採用8/29）
    if "人" in title or "脳" in title:
        score += 0.5                      # 人・脳が主語（採用10/29）
    if re.search(r"\d", hook):
        score += 0.5                      # 核データに数値
    if len(title) <= 18:
        score += 0.5                      # 採用平均16.6字と短め
    stats = (ensure_profile(queue).get("stats") or {})
    cat = (stats.get("by_category") or {}).get(topic.get("category", ""), {})
    if cat.get("first_round_rate") is not None:
        score += cat["first_round_rate"] * 2.0
    sub = (stats.get("by_sub_topic") or {}).get(topic.get("sub_topic", ""), {})
    if sub.get("share_of_approved") is not None:
        score += sub["share_of_approved"] * 2.0
    return round(score, 3)
