#!/usr/bin/env python3
"""记忆收割缺口检查：哪些天有复盘、却没有对应的 ledger entry。

用法：
    python ai/analysis/memory_gaps.py --root .
    python ai/analysis/memory_gaps.py --root . --since 2026-11-14 --json

为什么要有这个：记忆写入只有 00:40 那一个入口，02 没跑（会话不在、被掐断、
deferred）时那天的账本就不会更新，而且**不报错**。这个脚本只读，把缺口列出来，
由 05:00 建计划时决定补做哪几天。

退出码：0 = 无缺口；1 = 有缺口；2 = 运行错误。
不写任何文件，不联网，不调用 LLM。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REVIEW_RE = re.compile(r'复盘-(\d{4}-\d{2}-\d{2})\.md$')
ENTRY_DATE_RE = re.compile(r'^[A-Z]+-(\d{4}-\d{2}-\d{2})-')
DEFAULT_LEDGER = 'ai/memory/ledger'


def _review_dates(root: Path, since: str | None) -> dict[str, str]:
    """返回 {date: 相对路径}，只收 data/daily/*/复盘-YYYY-MM-DD.md。"""
    found: dict[str, str] = {}
    daily = root / 'ai' / 'data' / 'daily'
    if not daily.is_dir():
        return found
    for path in sorted(daily.glob('*/复盘-*.md')):
        match = REVIEW_RE.search(path.name)
        if not match:
            continue
        date = match.group(1)
        if since and date < since:
            continue
        found[date] = path.relative_to(root).as_posix()
    return found


def _ledger_dates(root: Path, ledger: str) -> dict[str, list[str]]:
    """返回 {date: [entry id...]}，日期取自 entry 的 ID 前缀。"""
    found: dict[str, list[str]] = {}
    base = root / ledger
    if not base.is_dir():
        return found
    for path in sorted(base.glob('*.md')):
        for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
            if not line.startswith('## '):
                continue
            entry_id = line[3:].strip().split(' ', 1)[0]
            match = ENTRY_DATE_RE.match(entry_id)
            if not match:
                continue
            found.setdefault(match.group(1), []).append(entry_id)
    return found


def collect(root: Path, since: str | None = None, ledger: str = DEFAULT_LEDGER) -> dict:
    reviews = _review_dates(root, since)
    entries = _ledger_dates(root, ledger)
    gaps = []
    for date in sorted(reviews):
        if date not in entries:
            gaps.append({'date': date, 'review': reviews[date], 'ledger_entries': 0})
    covered = [
        {'date': date, 'review': reviews[date], 'ledger_entries': len(entries[date])}
        for date in sorted(reviews) if date in entries
    ]
    return {
        'reviews': len(reviews),
        'covered': covered,
        'gaps': gaps,
        'since': since,
        'ledger_dir': ledger,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='记忆收割缺口检查（只读）')
    parser.add_argument('--root', default='.', help='仓库根（含 ai/），默认当前目录')
    parser.add_argument('--since', default=None, help='只看这个日期之后的复盘（YYYY-MM-DD）')
    parser.add_argument('--ledger', default=DEFAULT_LEDGER, help='ledger 目录（相对 root）')
    parser.add_argument('--json', action='store_true', help='输出 JSON')
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    try:
        result = collect(root, args.since, args.ledger)
    except OSError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f'复盘 {result["reviews"]} 天，已有账本 {len(result["covered"])} 天')
        for item in result['gaps']:
            print(f'MISS {item["date"]}  复盘在 {item["review"]}，ledger 无对应 entry')
        if not result['gaps']:
            print('无缺口')
    return 1 if result['gaps'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
