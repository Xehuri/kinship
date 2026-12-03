#!/usr/bin/env python3
"""PC 预览帧按需查询（pc_preview.jsonl）。

定位：与 chatlog 同级的「可检索旁路证据」。不产生摘要、不写事实文件；
分析时主动查，查到的内容写进理解文件并带 frame_id / ts。

用法示例:
    # 1) 直接查一段时间
    query_pc_preview.py --date 2026-11-26 --from 15:00 --to 15:30
    # 2) 配合事实文件的「界面标题」反查（推荐入口）
    query_pc_preview.py --date 2026-11-26 --mode facts --from 14:00 --to 16:00
    # 3) 多条件组合（同类可重复＝OR，跨类＝AND；--exclude 排除）
    query_pc_preview.py --date 2026-11-26 --from 14:00 --to 16:00 --process msedge --title code-server \
        --grep "Traceback|Error" --grep "失败" --exclude "QQ|Kinship"
    # 4) 定位到某一帧
    query_pc_preview.py --date 2026-11-26 --from 15:15:20 --to 15:15:30 --mode frames

去重三层（默认 --mode entries）:
    1) 时间轴：(process, title, url) 连续的帧合并成「段」，typing_pause 等只计入段内计数
    2) 文本：行级去重，只留此前没出现过的行，每个条目 --max-new-lines 封顶；窗口装饰行直接丢弃
    3) 跨段：同一 title+url 切走再回来，合并成一条「条目」，累计段数/时长/帧数

模式：
    entries（默认）按窗口条目归并；spans 连续段；frames 逐帧；facts 用 事实-全天.md 的 PC窗口 标题反查

脱敏：命中密码/token/验证码 等关键词的行默认整行替换为 [REDACTED]（--no-redact 关闭）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

AI_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = AI_DIR / "data" / "daily"

SECRET_RE = re.compile(
    r"密码|口令|password|passwd|token|secret|验证码|authorization|cookie|私钥|api[_-]?key",
    re.IGNORECASE,
)
REDACTED = "[REDACTED]"

# 纯窗口装饰/菜单样板行：出现即计为重复，不占新增行额度
CHROME_LINES = {
    "最小化", "最大化", "还原", "关闭", "窗口控制区域", "工作区按钮", "默认窗口", "应用栏",
    "返回", "前进", "刷新", "主页", "查看站点信息", "搜索图标", "搜索或输入 Web 地址",
    "新建标签页", "标签页栏", "搜索标签页", "固定窗格", "侧窗格", "分隔符", "未命名文件夹",
    "对此标签页静音", "协作者个人资料照片", "关闭标签页", "在拆分屏幕中打开",
    "侧面板调整大小图柄(可拖动)", "信息栏容器", "Chrome Legacy Window",
}


def parse_hhmm(s: str) -> int:
    """'15:00' / '15:00:30' -> 当日秒数"""
    parts = [int(p) for p in s.split(":")]
    if len(parts) == 2:
        h, m, sec = parts[0], parts[1], 0
    elif len(parts) == 3:
        h, m, sec = parts
    else:
        raise ValueError(f"时间格式需 HH:MM 或 HH:MM:SS: {s}")
    return h * 3600 + m * 60 + sec


def hms(sec: int) -> str:
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"



PCW_LINE_RE = re.compile(r"^- \*\*PC窗口\*\*:\s*(.+)$", re.MULTILINE)
PCW_TOKEN_RE = re.compile(r"^(\d{2}:\d{2})\s+(.+?)(?:\s+\((.*)\))?$")
PCW_SPLIT_RE = re.compile(r"\s+\|\s+(?=\d{2}:\d{2}\s)")


def parse_pc_window_tokens(text: str):
    """从 事实-全天.md 抽出 PC窗口 行里的 (秒, 进程, 标题)。"""
    out = []
    for line in text.splitlines():
        m = PCW_LINE_RE.match(line.strip())
        if not m:
            continue
        for tok in PCW_SPLIT_RE.split(m.group(1)):
            tm = PCW_TOKEN_RE.match(tok.strip())
            if not tm:
                continue
            hh, mm = tm.group(1).split(":")
            out.append((int(hh) * 3600 + int(mm) * 60, tm.group(2), (tm.group(3) or "").strip()))
    return out


def load_frames(path: Path, t_from: int | None, t_to: int | None, norm_title: bool = True):
    frames = []
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("type") not in (None, "pc_preview"):
                continue
            p = rec.get("payload") or {}
            ts_iso = p.get("ts") or rec.get("t_iso") or ""
            try:
                dt = datetime.fromisoformat(ts_iso)
            except ValueError:
                continue
            sec = dt.hour * 3600 + dt.minute * 60 + dt.second
            if t_from is not None and sec < t_from:
                continue
            if t_to is not None and sec > t_to:
                continue
            title_raw = (p.get("title") or "").strip()
            frames.append(
                {
                    "line": lineno,
                    "sec": sec,
                    "iso": ts_iso,
                    "frame_id": p.get("frame_id", ""),
                    "process": p.get("process", ""),
                    "title": title_raw,
                    "key_title": normalize_key_title(title_raw, norm_title),
                    "url": strip_query(p.get("url") or ""),
                    "trigger": p.get("trigger", ""),
                    "text_source": p.get("text_source", ""),
                    "text": p.get("text") or "",
                    "change": float(p.get("change_ratio") or 0.0),
                    "chars": int(p.get("text_chars") or 0),
                }
            )
    frames.sort(key=lambda r: (r["sec"], r["frame_id"]))
    return frames


# 标题里常见的动态后缀：不剥掉会把同一窗口切成多个 key
KEY_NOISE_PATTERNS = [
    r"\s*-\s*内存使用率\s*-\s*\d+\s*MB",
    r"\s*和另外\s*\d+\s*个页面",
    r"\s*-\s*已请求权限，请按 F6 响应",
    r"\s*\(\s*\d+\s*条新消息\s*\)",
]


def normalize_key_title(title: str, enabled: bool = True) -> str:
    if not enabled or not title:
        return title
    out = title
    for pat in KEY_NOISE_PATTERNS:
        out = re.sub(pat, "", out)
    return out.strip()


def strip_query(url: str) -> str:
    if not url:
        return ""
    return url.split("?", 1)[0].split("#", 1)[0]


def build_shot_index(shot_dir: Path):
    """截图目录索引：{frame_id: [(当日秒, 路径), ...]}。

    文件名形如 HHMMSS_fNN.jpg。**frame_id 不是全天唯一的**（采集端会重置，2026-11-26 15:34
    前后从 f243 回到 f1），所以按 id 收成列表，取用时再用时刻对齐。
    """
    idx: dict[str, list[tuple[int, str]]] = {}
    if not shot_dir or not shot_dir.is_dir():
        return idx
    for f in shot_dir.iterdir():
        if not f.is_file():
            continue
        m = re.match(r"^(\d{2})(\d{2})(\d{2})_(f\d+)\.(?:jpg|jpeg|png)$", f.name, re.IGNORECASE)
        if not m:
            continue
        sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        idx.setdefault(m.group(4), []).append((sec, str(f)))
    for v in idx.values():
        v.sort()
    return idx


def shot_for(shot_map, frame, tol: int = 3) -> str:
    """按「时刻＋frame_id」解析截图；同 id 多次出现时取时间最近的一张。"""
    if not shot_map:
        return ""
    cands = shot_map.get(frame.get("frame_id") or "")
    if not cands:
        return ""
    best = min(cands, key=lambda x: abs(x[0] - frame["sec"]))
    return best[1] if abs(best[0] - frame["sec"]) <= tol else ""


def redact_line(line: str, enabled: bool) -> str:
    """只抹掉「看起来是值」的部分：有分隔符把后半段整段抹掉；
    没有分隔符但整行像一段口令（短、无中文、无空格）也整行抹掉；
    纯 UI 文案（如「保存密码」「密码已更新」）保留，只加标记。"""
    if not enabled:
        return line
    m = SECRET_RE.search(line)
    if not m:
        return line
    sep = re.search(r"[:：=]\s*(\S.*)$", line)
    if sep and len(sep.group(1).strip()) >= 4:
        return line[: sep.start(1)] + REDACTED
    token = line.strip()
    if len(token) <= 40 and not re.search(r"[\u4e00-\u9fff]", token) and " " not in token:
        return REDACTED
    if token.startswith(("http://", "https://")) or "bearer " in token.lower():
        return REDACTED
    return line + "  [含敏感词，未展开]"


def build_spans(frames, gap_tolerance: int = 120):
    """连续同 (process,title,url) 的帧合并成段；同键但间隔超过 gap_tolerance 另起一段。"""
    spans = []
    for fr in frames:
        key = (fr["process"], fr["key_title"], fr["url"])
        if spans and spans[-1]["key"] == key and fr["sec"] - spans[-1]["end"] <= gap_tolerance:
            sp = spans[-1]
            sp["end"] = fr["sec"]
            sp["frames"].append(fr)
            sp["change"] += fr["change"]
            sp["chars"] = max(sp["chars"], fr["chars"])
            sp["triggers"][fr["trigger"]] = sp["triggers"].get(fr["trigger"], 0) + 1
        else:
            spans.append(
                {
                    "key": key,
                    "title_disp": fr["title"],
                    "start": fr["sec"],
                    "end": fr["sec"],
                    "frames": [fr],
                    "change": fr["change"],
                    "chars": fr["chars"],
                    "triggers": {fr["trigger"]: 1},
                }
            )
    return spans


def span_new_lines(span, seen: set[str], max_lines: int, do_redact: bool):
    """段内按行去重，只留此前没出现过的行。"""
    new_lines, dup = [], 0
    for fr in span["frames"]:
        for raw in fr["text"].splitlines():
            line = raw.strip()
            if not line:
                continue
            norm = re.sub(r"\s+", "", line)
            if norm in CHROME_LINES or norm in seen:
                dup += 1
                continue
            seen.add(norm)
            if len(new_lines) < max_lines:
                new_lines.append(redact_line(line, do_redact))
            else:
                dup += 1
    return new_lines, dup


def fmt_span(sp, idx: int):
    proc = sp["key"][0] or "?"
    title = sp.get("title_disp") or sp["key"][1] or "(无标题)"
    url = sp["key"][2]
    dur = sp["end"] - sp["start"]
    trig = ", ".join(f"{k}×{v}" for k, v in sorted(sp["triggers"].items()) if k)
    head = f"[{idx}] {hms(sp['start'])}~{hms(sp['end'])} ({dur}s, {len(sp['frames'])}帧) | {proc} | {title}"
    if url:
        head += f"\n    url: {url}"
    head += f"\n    trigger: {trig or '-'} | 活跃度 Σchange={sp['change']:.2f} | 字数≤{sp['chars']}"
    return head


def main() -> int:
    ap = argparse.ArgumentParser(description="按需查询 pc_preview.jsonl（带去重与脱敏）")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--from", dest="t_from", default="", help="HH:MM 起")
    ap.add_argument("--to", dest="t_to", default="", help="HH:MM 止")
    ap.add_argument("--process", action="append", default=[], help="进程名包含该串，可重复（同类 OR，跨类 AND）")
    ap.add_argument("--title", action="append", default=[], help="标题包含该串，可重复")
    ap.add_argument("--url", action="append", default=[], help="URL 包含该串，可重复")
    ap.add_argument("--grep", action="append", default=[], help="正则，只保留命中行，可重复")
    ap.add_argument("--exclude", action="append", default=[], help="正则排除：命中进程/标题/URL/正文任一即剔除，可重复")
    ap.add_argument("--window", type=int, default=300, help="--facts/--at 模式的±秒数（默认 300）")
    ap.add_argument("--facts-file", default="", help="配合事实文件：默认 data/daily/{date}/事实-全天.md")
    ap.add_argument("--mode", choices=["entries", "spans", "frames", "facts", "image"], default="entries",
                    help="entries=按窗口条目归并（默认）；spans=连续段；frames=逐帧；facts=用事实文件的界面标题反查；image=只给命中帧的截图路径")
    ap.add_argument("--dedupe", choices=["entries", "spans", "text", "off"], default="entries")
    ap.add_argument("--max-new-lines", type=int, default=12)
    ap.add_argument("--context", type=int, default=1, help="--grep 时命中行上下的上下文行数")
    ap.add_argument("--limit", type=int, default=40, help="最多输出多少个段/帧")
    ap.add_argument("--no-redact", action="store_true", help="关闭脱敏（默认开启）")
    ap.add_argument("--with-image", action="store_true", help="输出代表帧对应的截图路径（screenshots/）")
    ap.add_argument("--shot-dir", default="", help="截图目录，默认 data/daily/{date}/screenshots")
    ap.add_argument("--no-key-normalize", action="store_true",
                    help="关闭标题 key 归一化（默认剥掉「- 内存使用率 - N MB」「和另外 N 个页面」等动态后缀）")
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    path = Path(args.data_dir) / args.date / "pc_preview.jsonl"
    if not path.exists():
        print(f"[query_pc_preview] 未找到 {path}", file=sys.stderr)
        return 2

    t_from = parse_hhmm(args.t_from) if args.t_from else None
    t_to = parse_hhmm(args.t_to) if args.t_to else None
    frames = load_frames(path, t_from, t_to, not args.no_key_normalize)

    def _any_sub(frame, values, field):
        return any(v.lower() in frame[field].lower() for v in values)

    if args.process:
        frames = [f for f in frames if _any_sub(f, args.process, "process")]
    if args.title:
        frames = [f for f in frames if _any_sub(f, args.title, "title")]
    if args.url:
        frames = [f for f in frames if _any_sub(f, args.url, "url")]
    grep_rx = []
    for pat in args.grep:
        try:
            grep_rx.append(re.compile(pat, re.IGNORECASE))
        except re.error as exc:
            print(f"[query_pc_preview] --grep 正则非法: {exc}", file=sys.stderr)
            return 2
    if grep_rx:
        frames = [f for f in frames if any(rx.search(f["text"]) for rx in grep_rx)]
    excl_rx = []
    for pat in args.exclude:
        try:
            excl_rx.append(re.compile(pat, re.IGNORECASE))
        except re.error as exc:
            print(f"[query_pc_preview] --exclude 正则非法: {exc}", file=sys.stderr)
            return 2
    if excl_rx:
        frames = [f for f in frames
                  if not any(rx.search(" ".join([f["process"], f["title"], f["url"], f["text"]])) for rx in excl_rx)]
    if grep_rx:
        # 只保留命中行及其上下文，避免「命中一帧就把整屏当成新增」
        ctx = max(args.context, 0)
        for f in frames:
            lines = f["text"].splitlines()
            hits = [i for i, ln in enumerate(lines) if any(rx.search(ln) for rx in grep_rx)]
            keep = set()
            for i in hits:
                keep.update(range(max(0, i - ctx), min(len(lines), i + ctx + 1)))
            f["text"] = "\n".join(lines[i] for i in sorted(keep))

    shot_dir = Path(args.shot_dir) if args.shot_dir else Path(args.data_dir) / args.date / "screenshots"
    shots = build_shot_index(shot_dir) if (args.with_image or args.mode == "image") else {}

    if not frames:
        print(f"[query_pc_preview] {args.date} {args.t_from or '00:00'}~{args.t_to or '24:00'} 无命中帧")
        return 0

    do_redact = not args.no_redact
    out = {
        "date": args.date,
        "window": [args.t_from or "00:00", args.t_to or "24:00"],
        "frames_total": len(frames),
    }

    if args.mode == "frames" or args.dedupe == "off":
        rows = []
        for fr in frames[: args.limit]:
            text_lines = [redact_line(l.strip(), do_redact) for l in fr["text"].splitlines() if l.strip()]
            if grep_rx:
                text_lines = [l for l in text_lines if l == REDACTED or any(rx.search(l) for rx in grep_rx)]
            rows.append({**{k: fr[k] for k in ("frame_id", "iso", "process", "title", "url", "trigger", "change", "chars")},
                         "text": text_lines[: args.max_new_lines]})
        if args.json:
            print(json.dumps({**out, "mode": "frames", "items": rows}, ensure_ascii=False, indent=1))
            return 0
        print(f"# pc_preview {args.date} {out['window'][0]}~{out['window'][1]} 帧数 {len(frames)}（显示前 {len(rows)}）")
        for r in rows:
            print(f"\n[{r['frame_id']}] {r['iso'][11:19]} | {r['process']} | {r['title']}")
            if r["url"]:
                print(f"    url: {r['url']}")
            print(f"    trigger={r['trigger']} change={r['change']:.3f} chars={r['chars']}")
            for line in r["text"]:
                print(f"    | {line}")
        return 0

    spans = build_spans(frames)
    seen: set[str] = set()
    items = []
    for sp in spans[: args.limit]:
        new_lines, dup = span_new_lines(sp, seen, args.max_new_lines, do_redact)
        items.append(
            {
                "start": hms(sp["start"]),
                "end": hms(sp["end"]),
                "duration_s": sp["end"] - sp["start"],
                "frames": len(sp["frames"]),
                "process": sp["key"][0],
                "title": sp["key"][1],
                "url": sp["key"][2],
                "triggers": sp["triggers"],
                "activity": round(sp["change"], 2),
                "new_lines": new_lines,
                "dup_lines": dup,
                "shot": shot_for(shots, sp["frames"][0]) if shots else "",
            }
        )

    # 跨段归并统计（同 title+url 切走再回来）
    by_entry: dict[tuple, dict] = {}
    for it in items:
        k = (it["process"], it["title"], it["url"])
        e = by_entry.setdefault(k, {"count": 0, "seconds": 0, "frames": 0})
        e["count"] += 1
        e["seconds"] += it["duration_s"]
        e["frames"] += it["frames"]

    if args.mode == "image":
        if not shots:
            print(f"[query_pc_preview] 截图目录为空或不存在：{shot_dir}", file=sys.stderr)
            return 0
        picked = []
        for fr in frames:
            pth = shot_for(shots, fr)
            if pth:
                picked.append((fr, pth))
        if not picked:
            print("[query_pc_preview] 命中帧在截图目录里没有对应图片")
            return 0
        print(f"# 截图 {len(picked)} 张（可直接用 read_image 打开）")
        for fr, pth in picked[: args.limit]:
            print(f"{fr['frame_id']}  {fr['iso'][11:19]}  {fr['process']}  {fr['title'][:60]}")
            print(f"    {pth}")
        return 0

    if args.mode == "facts":
        fact_path = Path(args.facts_file) if args.facts_file else Path(args.data_dir) / args.date / "事实-全天.md"
        if not fact_path.exists():
            print(f"[query_pc_preview] 未找到事实文件 {fact_path}", file=sys.stderr)
            return 2
        anchors = parse_pc_window_tokens(fact_path.read_text(encoding="utf-8"))
        if t_from is not None:
            anchors = [a for a in anchors if a[0] >= t_from]
        if t_to is not None:
            anchors = [a for a in anchors if a[0] <= t_to]
        if not anchors:
            print(f"[query_pc_preview] {fact_path.name} 在 {out['window'][0]}~{out['window'][1]} 内没有 PC窗口 行")
            return 0
        all_frames = load_frames(path, None, None, not args.no_key_normalize)
        seen_f: set[str] = set()
        print(f"# pc_preview 反查事实文件：{fact_path.name} 命中 {len(anchors)} 条界面标题（±{args.window}s）")
        for i, (sec, proc, title) in enumerate(anchors[: args.limit], 1):
            cand = [f for f in all_frames
                    if abs(f["sec"] - sec) <= args.window and proc.lower() in f["process"].lower()]
            head = f"\n[{i}] {hms(sec)} {proc}"
            if title:
                head += f" ({title})"
            print(head)
            if not cand:
                print("    → 预览无命中（该时刻前后没有同进程的 preview 帧）")
                continue
            spans = build_spans(cand)
            secs = sum(sp["end"] - sp["start"] for sp in spans)
            lines: list[str] = []
            for sp in spans:
                nl, _ = span_new_lines(sp, seen_f, args.max_new_lines, do_redact)
                room = args.max_new_lines - len(lines)
                if room > 0:
                    lines.extend(nl[:room])
            print(f"    → {len(cand)} 帧 / {len(spans)} 段 / 累计 {secs}s；标题：{cand[0]['title'] or '(无标题)'}")
            if shots:
                best = max(cand, key=lambda x: x["change"])
                pth = shot_for(shots, best)
                if pth:
                    print(f"    → shot: {pth}  (代表帧 {best['frame_id']} @{hms(best['sec'])}, change={best['change']:.2f})")
            if cand[0]["url"]:
                print(f"    → url: {cand[0]['url']}")
            for line in lines:
                print(f"      + {line}")
        return 0

    if args.mode == "entries":
        seen_e: set[str] = set()
        ents: dict[tuple, dict] = {}
        for sp in spans:
            new_lines, dup = span_new_lines(sp, seen_e, args.max_new_lines * 2, do_redact)
            k = sp["key"]
            e = ents.setdefault(k, {"first": sp["start"], "last": sp["end"], "seconds": 0,
                                    "frames": 0, "spans": 0, "activity": 0.0,
                                    "new_lines": [], "dup": 0,
                                    "triggers": {}, "best_change": -1.0, "best_frame": ""})
            e["last"] = max(e["last"], sp["end"])
            e["seconds"] += sp["end"] - sp["start"]
            e["frames"] += len(sp["frames"])
            e["spans"] += 1
            e["activity"] += sp["change"]
            e["dup"] += dup
            room = args.max_new_lines - len(e["new_lines"])
            if room > 0:
                e["new_lines"].extend(new_lines[:room])
            for tk, tv in sp["triggers"].items():
                e["triggers"][tk] = e["triggers"].get(tk, 0) + tv
            for fr in sp["frames"]:
                if fr["change"] > e["best_change"]:
                    e["best_change"] = fr["change"]
                    e["best_frame"] = fr["frame_id"]
                    e["best_frame_obj"] = fr
        ordered = sorted(ents.items(), key=lambda kv: -kv[1]["seconds"])[: args.limit]
        if args.json:
            print(json.dumps({**out, "mode": "entries", "spans": len(spans), "entries_total": len(ents),
                              "items": [{"process": k[0], "title": k[1], "url": k[2], **v} for k, v in ordered]},
                             ensure_ascii=False, indent=1))
            return 0
        print(f"# pc_preview {args.date} {out['window'][0]}~{out['window'][1]} 帧 {len(frames)} → 段 {len(spans)} → 条目 {len(ents)}（显示前 {len(ordered)}）")
        for i, (k, e) in enumerate(ordered, 1):
            trig = ", ".join(f"{a}×{b}" for a, b in sorted(e["triggers"].items()) if a)
            print(f"\n[{i}] {hms(e['first'])}~{hms(e['last'])} 累计{e['seconds']}s/{e['spans']}段/{e['frames']}帧 | {k[0] or '?'} | {k[1] or '(无标题)'}")
            if k[2]:
                print(f"    url: {k[2]}")
            print(f"    trigger: {trig or '-'} | 活跃度 Σchange={e['activity']:.2f} | 去重丢行 {e['dup']}")
            if shots and e.get("best_frame_obj"):
                pth = shot_for(shots, e["best_frame_obj"])
                if pth:
                    print(f"    shot: {pth}  (代表帧 {e['best_frame']}, change={e['best_change']:.2f})")
            for line in e["new_lines"]:
                print(f"    + {line}")
        return 0

    if args.json:
        print(json.dumps({**out, "mode": "spans", "spans": len(spans), "items": items,
                          "entries": [{"process": k[0], "title": k[1], "url": k[2], **v}
                                      for k, v in sorted(by_entry.items(), key=lambda kv: -kv[1]["seconds"])]},
                         ensure_ascii=False, indent=1))
        return 0

    print(f"# pc_preview {args.date} {out['window'][0]}~{out['window'][1]} 帧 {len(frames)} → 段 {len(spans)}（显示前 {len(items)}）")
    for i, it in enumerate(items, 1):
        trig = ", ".join(f"{k}×{v}" for k, v in sorted(it["triggers"].items()) if k)
        print(f"\n[{i}] {it['start']}~{it['end']} ({it['duration_s']}s, {it['frames']}帧) | {it['process'] or '?'} | {it['title'] or '(无标题)'}")
        if it["url"]:
            print(f"    url: {it['url']}")
        print(f"    trigger: {trig or '-'} | 活跃度 Σchange={it['activity']} | 去重行 {it['dup_lines']}")
        if it.get("shot"):
            print(f"    shot: {it['shot']}")
        for line in it["new_lines"]:
            print(f"    + {line}")

    if len(by_entry) < len(items):
        print("\n## 跨段归并（同一进程+标题+URL 重复出现）")
        for k, v in sorted(by_entry.items(), key=lambda kv: -kv[1]["seconds"]):
            if v["count"] > 1:
                print(f"- {k[0] or '?'} | {k[1] or '(无标题)'} → {v['count']} 段、累计 {v['seconds']}s、{v['frames']} 帧")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
