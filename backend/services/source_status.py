# -*- coding: utf-8 -*-
"""数据源状态聚合（``GET /api/sources/status`` 的实现层）。

契约真源 ``docs/dev/api-sources-status.md``「端点二：GET /api/sources/status」。
本模块只做聚合与判定，不写任何文件：

- ``clients``：客户端状态上报（``services.client_state_store``）+ 目录
  （``services.source_catalog``）合并。手机在线看 ``perception.jsonl`` 尾部最新
  ``type=heartbeat``（按 ``device_name``，今天/昨天两个分片），PC 在线看客户端
  上报的 ``received_at``，缺失时回退 ``_source=pc_sensor`` 事件（按
  ``_agent_id`` 取最后事件）。
- ``server.health``：直接复用 ``services.source_health.collect_all(user_id)``
  的六行，不改口径。
- ``server.services``：编排器快照的公开字段子集 ``{id, state, reason_code,
  detail}``。
- ``server.ai_runtime``：``config.ai_backend`` + dsh/loom health 缓存（不触发
  探测）。
- 整个聚合按 ``user_id`` 做 5 秒 TTL 缓存；单个来源异常只降级该来源，
  只有组装本身异常才上抛（路由层转 500）。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

from config.config import get_config
from services import client_state_store, source_catalog, source_health, source_health_pc
from services.dsh_health import get_dsh_health
from services.loom_health import get_loom_health
from services.orchestrator.runtime import get_orchestrator

logger = logging.getLogger(__name__)

CST = timezone(timedelta(hours=8))
SCHEMA_VERSION = 1
CACHE_TTL_S = 5.0

# 在线判定阈值（契约「在线判定」表）。
PHONE_ONLINE_S = 180
PHONE_STALE_S = 1800
PC_ONLINE_S = 600
PC_STALE_S = 3600
REPORT_FRESH_S = 600

# 手机心跳只扫今天/昨天两个分片；大文件只读尾部 ~512KiB。
PHONE_SCAN_DAYS = 2
HEARTBEAT_TAIL_BYTES = 512 * 1024

# PC 事件兜底扫描窗口（与 source_health_pc 的健康口径一致：最近 7 天）。
PC_EVENT_LOOKBACK_DAYS = source_health_pc.PC_LOOKBACK_DAYS

_PHONE_STATE_ORDER = {"phone": 0, "pc": 1}

_cache_lock = threading.Lock()
_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def reset_cache() -> None:
    """清空 5 秒聚合缓存（测试与配置变更后使用）。"""
    with _cache_lock:
        _cache.clear()


def _now() -> datetime:
    return datetime.now(CST)


def _iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), CST).isoformat(timespec="seconds")


def _parse_iso(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=CST)
    return parsed


def _data_dir() -> str:
    return get_config().DATA_DIR


# ── 手机心跳 ──────────────────────────────────────────────────


def _iter_tail_lines(path: str, max_bytes: int) -> Iterator[str]:
    """读文件末尾至多 ``max_bytes`` 字节并按行产出；跳过被截断的首行。"""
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


def _heartbeat_ts(obj: Dict[str, Any], day: str) -> Optional[float]:
    """心跳时间 = 分片日期 + ``t``（HH:MM:SS，东八区）；``t_iso`` 兜底。"""
    raw_t = obj.get("t")
    if isinstance(raw_t, str):
        try:
            parsed = datetime.strptime(f"{day} {raw_t}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed.replace(tzinfo=CST).timestamp()
    raw_iso = obj.get("t_iso")
    parsed_iso = _parse_iso(raw_iso)
    return parsed_iso.timestamp() if parsed_iso is not None else None


def _heartbeat_presence(obj: Dict[str, Any]) -> Dict[str, Any]:
    """最新心跳里的 presence 字段；缺字段/类型不符就不出现。"""
    presence: Dict[str, Any] = {}
    battery = obj.get("phone_battery")
    if isinstance(battery, bool):
        pass
    elif isinstance(battery, int):
        presence["battery"] = battery
    elif isinstance(battery, float) and battery.is_integer():
        presence["battery"] = int(battery)
    app = obj.get("app")
    if isinstance(app, str) and app:
        presence["foreground_app"] = app
    locked = obj.get("locked")
    if isinstance(locked, bool):
        presence["locked"] = locked
    return presence


def _scan_phone_presence() -> Dict[str, Dict[str, Any]]:
    """扫描今天/昨天分片，返回 ``{device_name: {"ts": float, "presence": {}}}``。

    只取每个设备最新一条心跳。文件不存在视为该日无心跳；读文件 IO 失败向上抛，
    由调用方按「扫描失败 → state=unknown」降级。
    """
    root = os.path.join(_data_dir(), "daily")
    today = _now().date()
    result: Dict[str, Dict[str, Any]] = {}
    for offset in range(PHONE_SCAN_DAYS):
        day = (today - timedelta(days=offset)).isoformat()
        path = os.path.join(root, day, "perception.jsonl")
        if not os.path.isfile(path):
            continue
        for line in _iter_tail_lines(path, HEARTBEAT_TAIL_BYTES):
            if "heartbeat" not in line:
                continue
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(obj, dict) or obj.get("type") != "heartbeat":
                continue
            device = obj.get("device_name")
            if not isinstance(device, str) or not device.strip():
                continue
            ts = _heartbeat_ts(obj, day)
            if ts is None:
                continue
            previous = result.get(device)
            if previous is not None and previous["ts"] >= ts:
                continue
            result[device] = {"ts": ts, "presence": _heartbeat_presence(obj)}
    return result


def _safe_phone_scan() -> Tuple[Dict[str, Dict[str, Any]], bool]:
    try:
        return _scan_phone_presence(), True
    except Exception as exc:  # noqa: BLE001 - 单来源异常只降级
        logger.warning("[SourceStatus] 手机心跳扫描失败，在线状态降级: %s", exc)
        return {}, False


# ── PC 事件兜底 ──────────────────────────────────────────────


def _safe_pc_event_scan() -> Tuple[Dict[str, Dict[str, Any]], bool]:
    try:
        events = source_health_pc.latest_agent_events(
            data_dir=_data_dir(), lookback_days=PC_EVENT_LOOKBACK_DAYS
        )
        return events, True
    except Exception as exc:  # noqa: BLE001 - 单来源异常只降级
        logger.warning("[SourceStatus] PC 事件扫描失败，在线状态降级: %s", exc)
        return {}, False


# ── 客户端组装 ───────────────────────────────────────────────


def _opt_bool(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _source_config(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _source_rules(value: Any) -> List[Any]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _merge_sources(
    client_type: str, report: Optional[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """目录项在前（固定顺序），客户端自报的未知项按上报顺序追加。"""
    catalog = source_catalog.catalog_for(client_type)
    catalog_ids = {item["id"] for item in catalog}
    reported: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    raw_sources = (report or {}).get("sources")
    if isinstance(raw_sources, list):
        for item in raw_sources:
            if not isinstance(item, dict):
                continue
            source_id = item.get("id")
            if not isinstance(source_id, str) or not source_id:
                continue
            if source_id not in reported:
                order.append(source_id)
            reported[source_id] = item

    merged: List[Dict[str, Any]] = []
    for item in catalog:
        entry = reported.get(item["id"])
        merged.append(
            {
                "id": item["id"],
                "name": item["name"],
                "group": item["group"],
                "known": True,
                "reported": entry is not None,
                "enabled": _opt_bool(entry.get("enabled")) if entry else None,
                "running": _opt_bool(entry.get("running")) if entry else None,
                "detail": (entry.get("detail") or "") if entry else "",
                "config": _source_config(entry.get("config")) if entry else {},
                "rules": _source_rules(entry.get("rules")) if entry else [],
            }
        )
    for source_id in order:
        if source_id in catalog_ids:
            continue
        entry = reported[source_id]
        name = entry.get("name")
        group = entry.get("group")
        merged.append(
            {
                "id": source_id,
                "name": name if isinstance(name, str) and name else source_id,
                "group": group if isinstance(group, str) else "",
                "known": False,
                "reported": True,
                "enabled": _opt_bool(entry.get("enabled")),
                "running": _opt_bool(entry.get("running")),
                "detail": entry.get("detail") if isinstance(entry.get("detail"), str) else "",
                "config": _source_config(entry.get("config")),
                "rules": _source_rules(entry.get("rules")),
            }
        )
    return merged


def _report_block(report: Optional[Dict[str, Any]], now_ts: float) -> Optional[Dict[str, Any]]:
    if report is None:
        return None
    received = _parse_iso(report.get("received_at"))
    if received is None:
        return None
    age = int(max(0.0, now_ts - received.timestamp()))
    return {
        "received_at": report.get("received_at"),
        "reported_at": report.get("reported_at"),
        "age_s": age,
        "fresh": age <= REPORT_FRESH_S,
        "app_version": report.get("app_version") or "",
        "platform": report.get("platform") or "",
    }


def _merge_clients(
    reports: List[Dict[str, Any]],
    phone_presence: Dict[str, Dict[str, Any]],
    phone_ok: bool,
    pc_events: Dict[str, Dict[str, Any]],
    pc_ok: bool,
) -> List[Dict[str, Any]]:
    """上报客户端 ∪ 心跳/事件发现的客户端；按 client_type 再按 last_seen 倒序。"""
    now_ts = time.time()
    clients: List[Dict[str, Any]] = []
    seen: set = set()

    for report in reports:
        client_type = report.get("client_type")
        client_id = report.get("client_id")
        if client_type not in _PHONE_STATE_ORDER:
            continue
        if not isinstance(client_id, str) or not client_id:
            continue
        key = (client_type, client_id)
        if key in seen:
            continue
        seen.add(key)
        clients.append(
            _build_client(
                client_type,
                client_id,
                report,
                phone_presence,
                phone_ok,
                pc_events,
                pc_ok,
                now_ts,
            )
        )

    # 手机：心跳里出现但从未上报过的设备也列出（report=null，目录项 enabled=null）。
    if phone_ok:
        for device in phone_presence:
            key = ("phone", device)
            if key in seen:
                continue
            seen.add(key)
            clients.append(
                _build_client(
                    "phone", device, None, phone_presence, phone_ok,
                    pc_events, pc_ok, now_ts,
                )
            )

    # PC：有事件但从未上报过的 agent 也列出。
    if pc_ok:
        for agent_id in pc_events:
            key = ("pc", agent_id)
            if key in seen:
                continue
            seen.add(key)
            clients.append(
                _build_client(
                    "pc", agent_id, None, phone_presence, phone_ok,
                    pc_events, pc_ok, now_ts,
                )
            )

    def _sort_key(client: Dict[str, Any]):
        rank = _PHONE_STATE_ORDER.get(client["client_type"], len(_PHONE_STATE_ORDER))
        last_seen = _parse_iso(client["last_seen"])
        ts = last_seen.timestamp() if last_seen is not None else float("-inf")
        return (rank, -ts)

    clients.sort(key=_sort_key)
    return clients


def _build_client(
    client_type: str,
    client_id: str,
    report: Optional[Dict[str, Any]],
    phone_presence: Dict[str, Dict[str, Any]],
    phone_ok: bool,
    pc_events: Dict[str, Dict[str, Any]],
    pc_ok: bool,
    now_ts: float,
) -> Dict[str, Any]:
    presence_source = "none"
    evidence_ts: Optional[float] = None
    presence: Dict[str, Any] = {}
    state = "offline"

    if client_type == "phone":
        if not phone_ok:
            state = "unknown"
        else:
            heartbeat = phone_presence.get(client_id)
            if heartbeat is not None:
                evidence_ts = float(heartbeat["ts"])
                presence = dict(heartbeat.get("presence") or {})
                presence_source = "heartbeat"
                age = now_ts - evidence_ts
                if age <= PHONE_ONLINE_S:
                    state = "online"
                elif age <= PHONE_STALE_S:
                    state = "stale"
                else:
                    state = "offline"
            else:
                state = "offline"
    else:
        received = _parse_iso((report or {}).get("received_at"))
        if report is not None and received is not None:
            evidence_ts = received.timestamp()
            presence_source = "report"
            client_name = report.get("client_name")
            if isinstance(client_name, str) and client_name:
                presence["agent_name"] = client_name
            event = pc_events.get(client_id)
            if event is not None and isinstance(event.get("ts"), (int, float)):
                presence["last_event_at"] = _iso(float(event["ts"]))
            age = now_ts - evidence_ts
            if age <= PC_ONLINE_S:
                state = "online"
            elif age <= PC_STALE_S:
                state = "stale"
            else:
                state = "offline"
        elif report is not None:
            state = "unknown"
        elif not pc_ok:
            state = "unknown"
        else:
            event = pc_events.get(client_id)
            if event is not None and isinstance(event.get("ts"), (int, float)):
                evidence_ts = float(event["ts"])
                presence_source = "pc_event"
                agent_name = event.get("agent_name")
                if isinstance(agent_name, str) and agent_name:
                    presence["agent_name"] = agent_name
                presence["last_event_at"] = _iso(evidence_ts)
                age = now_ts - evidence_ts
                if age <= PC_ONLINE_S:
                    state = "online"
                elif age <= PC_STALE_S:
                    state = "stale"
                else:
                    state = "offline"
            else:
                state = "offline"

    name = None
    if report is not None:
        candidate = report.get("client_name")
        if isinstance(candidate, str) and candidate:
            name = candidate
    if not name:
        if client_type == "pc":
            event = pc_events.get(client_id)
            candidate = (event or {}).get("agent_name")
            if isinstance(candidate, str) and candidate:
                name = candidate
        name = name or client_id

    return {
        "client_type": client_type,
        "client_id": client_id,
        "name": name,
        "online": state == "online",
        "state": state,
        "last_seen": _iso(evidence_ts),
        "last_seen_age_s": (
            None if evidence_ts is None else int(max(0.0, now_ts - evidence_ts))
        ),
        "presence_source": presence_source,
        "presence": presence,
        "report": _report_block(report, now_ts),
        "sources": _merge_sources(client_type, report),
        "settings": report.get("settings") if report is not None else None,
        "rules": report.get("rules") if report is not None else None,
    }


# ── 服务端部分 ───────────────────────────────────────────────


def _server_health(user_id: str) -> List[Dict[str, Any]]:
    try:
        payload = source_health.collect_all(user_id)
        rows = payload.get("sources") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ValueError("collect_all 返回缺少 sources 列表")
        return [row for row in rows if isinstance(row, dict)]
    except Exception as exc:  # noqa: BLE001 - 单来源异常只降级
        logger.warning("[SourceStatus] 服务端数据源健康读取失败: %s", exc)
        return []


def _server_services() -> List[Dict[str, Any]]:
    try:
        snapshot = get_orchestrator().snapshot()
        rows = snapshot.get("services") if isinstance(snapshot, dict) else None
        if not isinstance(rows, list):
            raise ValueError("snapshot 返回缺少 services 列表")
    except Exception as exc:  # noqa: BLE001 - 单来源异常只降级
        logger.warning("[SourceStatus] 编排器快照读取失败: %s", exc)
        return []
    services: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        services.append(
            {
                "id": row.get("id"),
                "state": row.get("state"),
                "reason_code": row.get("reason_code") or "",
                "detail": row.get("detail") or "",
            }
        )
    return services


def _health_snapshot(getter, *, with_session_id: bool) -> Dict[str, Any]:
    """投影一个 AI 运行时健康缓存；读取失败返回 unknown 语义，不假装在线。"""
    try:
        state = getter()
        if not isinstance(state, dict):
            raise ValueError("健康缓存不是对象")
    except Exception as exc:  # noqa: BLE001 - 单来源异常只降级
        logger.warning("[SourceStatus] AI 运行时健康缓存读取失败: %s", exc)
        state = {}
    snapshot: Dict[str, Any] = {
        "status": state.get("status") or "unknown",
        "version": state.get("version"),
        "checked_at": state.get("checked_at"),
        "age_s": state.get("age_s"),
    }
    if with_session_id:
        snapshot["session_id"] = state.get("session_id")
    return snapshot


def _ai_runtime() -> Dict[str, Any]:
    cfg = get_config()
    backend = getattr(cfg, "AI_BACKEND", "") or ""
    # loom_health 没有 session_id 键，不额外编造（契约示例同样只给 4 键）。
    return {
        "backend": backend,
        "dsh": _health_snapshot(get_dsh_health, with_session_id=True),
        "loom": _health_snapshot(get_loom_health, with_session_id=False),
    }


# ── summary ─────────────────────────────────────────────────


def _primary_client(clients: List[Dict[str, Any]], client_type: str):
    for client in clients:
        if client["client_type"] == client_type:
            return client
    return None


def _summary(clients: List[Dict[str, Any]], health: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    for client_type in ("phone", "pc"):
        enabled = disabled = unknown = 0
        client = _primary_client(clients, client_type)
        if client is not None:
            for source in client["sources"]:
                if source["enabled"] is True:
                    enabled += 1
                elif source["enabled"] is False:
                    disabled += 1
                else:
                    unknown += 1
        counts[f"{client_type}_sources_enabled"] = enabled
        counts[f"{client_type}_sources_disabled"] = disabled
        counts[f"{client_type}_sources_unknown"] = unknown
    statuses = [
        row.get("status") for row in health if isinstance(row, dict) and row.get("status")
    ]
    return {
        "phone_online": any(
            client["client_type"] == "phone" and client["online"] for client in clients
        ),
        "pc_online": any(
            client["client_type"] == "pc" and client["online"] for client in clients
        ),
        **counts,
        "server_sources_ok": sum(1 for status in statuses if status == "ok"),
        # unknown = 尚未得出结论，不当作需要关注；degraded/stale/offline 才计入。
        "server_sources_attention": sum(
            1 for status in statuses if status in ("degraded", "stale", "offline")
        ),
    }


# ── 组装与缓存 ───────────────────────────────────────────────


def _build_status(user_id: str) -> Dict[str, Any]:
    reports = client_state_store.load_client_states(user_id)
    phone_presence, phone_ok = _safe_phone_scan()
    pc_events, pc_ok = _safe_pc_event_scan()
    clients = _merge_clients(reports, phone_presence, phone_ok, pc_events, pc_ok)
    health = _server_health(user_id)
    return {
        "schema": SCHEMA_VERSION,
        "generated_at": _now().isoformat(timespec="seconds"),
        "clients": clients,
        "server": {
            "health": health,
            "services": _server_services(),
            "ai_runtime": _ai_runtime(),
        },
        "summary": _summary(clients, health),
    }


def collect_status(user_id: str) -> Dict[str, Any]:
    """聚合入口：5 秒 TTL 缓存（按 user_id 隔离）。

    只有组装本身抛异常才上抛；单个来源失败已在内部降级。
    """
    now = time.time()
    with _cache_lock:
        cached = _cache.get(user_id)
        if cached is not None and cached[0] > now:
            return cached[1]
    payload = _build_status(user_id)
    with _cache_lock:
        _cache[user_id] = (now + CACHE_TTL_S, payload)
    return payload
