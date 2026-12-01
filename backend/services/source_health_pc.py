"""PC 感知上报健康采集：从每日 perception.jsonl 读取 pc_sensor 事件。

独立成模块只为控制单文件体积；对外入口由 services.source_health 包装。
"""

import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, Optional, Tuple

from config.config import get_config

CST = timezone(timedelta(hours=8))
PC_FRESH_S = 10 * 60
PC_LOOKBACK_DAYS = 7
# 尾部扫描窗口：只读文件末尾 ~512KiB，避免大分片全量解析。
PC_EVENT_TAIL_BYTES = 512 * 1024


def _iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), CST).isoformat(timespec="seconds")


def _now() -> datetime:
    return datetime.now(CST)


def _row(status: str, last_sync: Optional[str] = None,
         records: Optional[int] = None, detail: str = "") -> Dict[str, Any]:
    return {
        "id": "pc_sensor",
        "name": "PC 感知采集",
        "status": status,
        "last_sync": last_sync,
        "records": records,
        "detail": detail,
    }


def _event_ts(obj: Dict[str, Any], day: str) -> Optional[float]:
    raw = obj.get("t_iso")
    if isinstance(raw, str):
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            dt = None
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=CST)
            return dt.timestamp()
    raw = obj.get("ts")
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw) / 1000.0 if raw > 1e11 else float(raw)
    raw = obj.get("t")
    if isinstance(raw, str):
        try:
            dt = datetime.strptime(f"{day} {raw}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
        return dt.replace(tzinfo=CST).timestamp()
    return None


def _scan_shard(path: str, day: str) -> Tuple[int, Optional[float]]:
    count = 0
    last: Optional[float] = None
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if "_source" not in line or "pc_sensor" not in line:
                continue
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(obj, dict) or obj.get("_source") != "pc_sensor":
                continue
            count += 1
            ts = _event_ts(obj, day)
            if ts is not None and (last is None or ts > last):
                last = ts
    return count, last


def collect_pc_sensor(data_dir: Optional[str] = None) -> Dict[str, Any]:
    root = os.path.join(data_dir or get_config().DATA_DIR, "daily")
    today = _now().date()
    for offset in range(PC_LOOKBACK_DAYS):
        day = (today - timedelta(days=offset)).isoformat()
        path = os.path.join(root, day, "perception.jsonl")
        if not os.path.isfile(path):
            continue
        count, last = _scan_shard(path, day)
        if count == 0:
            continue
        if last is None:
            last = os.path.getmtime(path)
        if time.time() - last <= PC_FRESH_S:
            return _row("ok", _iso(last), count,
                        f"分片 {day} 最近 10 分钟内有 PC 上报")
        return _row("stale", _iso(last), count,
                    f"分片 {day} 最后 PC 上报已超过 10 分钟")
    return _row("offline", detail="近 7 天未发现 PC 采集上报")


def _iter_tail_lines(path: str, max_bytes: int) -> Iterator[str]:
    """从文件末尾读取至多 ``max_bytes`` 字节并按行产出（跳过被截断的首行）。

    与手机心跳扫描同口径：大文件只读尾部窗口，不整文件解析。文件末尾若正在
    追加（半行），该行 JSON 解析失败由调用方跳过。
    """
    size = os.path.getsize(path)
    start = max(0, size - max_bytes)
    with open(path, "rb") as f:
        f.seek(start)
        chunk = f.read()
    if start > 0:
        newline = chunk.find(b"\n")
        if newline < 0:
            return
        chunk = chunk[newline + 1:]
    for raw in chunk.splitlines():
        yield raw.decode("utf-8", errors="replace")


def latest_agent_events(
    data_dir: Optional[str] = None,
    lookback_days: int = PC_LOOKBACK_DAYS,
) -> Dict[str, Dict[str, Any]]:
    """按 ``_agent_id`` 汇总最近 ``lookback_days`` 天内最后一条 pc_sensor 事件。

    供 ``GET /api/sources/status`` 的 PC 在线兜底判定使用（契约：客户端状态
    上报缺失时回退 ``_source=pc_sensor`` 事件，按 agent 取最后事件）。返回
    ``{agent_id: {"agent_name": str, "ts": float, "date": "YYYY-MM-DD"}}``；
    每个日期分片只读尾部窗口（512KiB），事件时间无法解析的行跳过。

    读文件失败（权限/IO）向上抛，由调用方按「扫描失败 → state=unknown」降级；
    文件不存在视为该日无事件。
    """
    root = os.path.join(data_dir or get_config().DATA_DIR, "daily")
    today = _now().date()
    result: Dict[str, Dict[str, Any]] = {}
    for offset in range(lookback_days):
        day = (today - timedelta(days=offset)).isoformat()
        path = os.path.join(root, day, "perception.jsonl")
        if not os.path.isfile(path):
            continue
        for line in _iter_tail_lines(path, PC_EVENT_TAIL_BYTES):
            if "_source" not in line or "pc_sensor" not in line:
                continue
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(obj, dict) or obj.get("_source") != "pc_sensor":
                continue
            agent_id = obj.get("_agent_id")
            if not isinstance(agent_id, str) or not agent_id.strip():
                continue
            ts = _event_ts(obj, day)
            if ts is None:
                continue
            previous = result.get(agent_id)
            if previous is not None and previous["ts"] >= ts:
                continue
            agent_name = obj.get("_agent_name")
            result[agent_id] = {
                "agent_name": agent_name if isinstance(agent_name, str) else "",
                "ts": ts,
                "date": day,
            }
    return result
