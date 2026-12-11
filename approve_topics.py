#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""topics_queue.json の企画を番号指定で一括承認する。

使い方:
  python approve_topics.py 1-20 35 42
  python approve_topics.py "1〜20, 35, 42"     # 表記ゆれ対応
  python approve_topics.py 1-20 --status pending   # 承認取り消し
  python approve_topics.py 1-20 --push          # git add/commit/push まで行う

- 範囲（1-20 / 1〜20 / 1..20）、カンマ・読点・空白区切りに対応。
- 存在しない番号は警告してスキップする（処理は続行）。
- status は approved / pending / done のいずれか（既定 approved）。
- 変更分は topic_profile.selection_history に自動記録され stats も
  更新される（好み学習用。rules の再抽出は Muse が後で行う）。
"""
import json
import os
import re
import subprocess
import sys

import topic_profile

BASE = os.path.dirname(os.path.abspath(__file__))
QUEUE_PATH = os.path.join(BASE, "topics_queue.json")


def parse_numbers(args):
    """引数群から番号の集合を取り出す。範囲・カンマ等の表記ゆれ対応。"""
    text = " ".join(args)
    text = text.replace("〜", "-").replace("~", "-").replace("..", "-")
    text = re.sub(r"[,、/・]", " ", text)
    numbers = set()
    for token in text.split():
        token = token.strip().lstrip("#")
        if not token:
            continue
        m = re.fullmatch(r"(\d+)-(\d+)", token)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo > hi:
                lo, hi = hi, lo
            numbers.update(range(lo, hi + 1))
        elif token.isdigit():
            numbers.add(int(token))
        else:
            print(f"警告: 解釈できない指定をスキップ: {token!r}",
                  file=sys.stderr)
    return numbers


def main(argv):
    status = "approved"
    push = False
    args = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--push":
            push = True
        elif a == "--status" and i + 1 < len(argv):
            i += 1
            status = argv[i]
        elif a.startswith("--status="):
            status = a.split("=", 1)[1]
        else:
            args.append(a)
        i += 1
    if status not in ("approved", "pending", "done"):
        print(f"ERROR: status は approved/pending/done のいずれか: {status}",
              file=sys.stderr)
        return 2
    numbers = parse_numbers(args)
    if not numbers:
        print("使い方: python approve_topics.py 1-20 35 42 [--push]",
              file=sys.stderr)
        return 2
    try:
        with open(QUEUE_PATH, encoding="utf-8") as f:
            queue = json.load(f)
    except (OSError, ValueError) as e:
        print(f"ERROR: topics_queue.json を読めません: {e}", file=sys.stderr)
        return 1
    topics = queue.get("topics") or []
    by_id = {int(t.get("id") or 0): t for t in topics}
    changed, missing = [], []
    for n in sorted(numbers):
        topic = by_id.get(n)
        if topic is None:
            missing.append(n)
            continue
        if topic.get("status") != status:
            topic["status"] = status
            changed.append(topic)
    if changed:
        # 好み学習: 採用/取り消しを selection_history に記録し stats 更新
        action = {"approved": "approved", "pending": "unapproved",
                  "done": "done"}[status]
        topic_profile.record_selection(queue, changed, action=action)
    if changed:
        # 手動変更が history スナップショットより優先されるよう更新時刻を刻む
        from datetime import datetime, timezone
        queue["updated_at"] = datetime.now(timezone.utc).isoformat()
    with open(QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(queue, f, ensure_ascii=False, indent=2)
    for t in changed:
        print(f"{t.get('label', '#' + str(t['id']).zfill(3))} "
              f"{t.get('title', '')} -> {status}")
    if missing:
        print(f"警告: 存在しない番号をスキップ: {missing}", file=sys.stderr)
    print(f"{len(changed)}本を {status} に変更しました"
          f"（指定 {len(numbers)}件）")
    if push and changed:
        for cmd in (["git", "add", "topics_queue.json"],
                    ["git", "commit", "-m",
                     f"企画を{status}に変更: "
                     + ",".join(str(t['id']) for t in changed)],
                    ["git", "push"]):
            print("+", " ".join(cmd))
            subprocess.run(cmd, cwd=BASE, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
