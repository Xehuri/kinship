# -*- coding: utf-8 -*-
"""客户端状态快照存储（``POST /api/clients/state`` 的实现层）。

契约真源 ``docs/dev/api-sources-status.md``「端点一：POST /api/clients/state」。
单文件 ``<DATA_DIR>/state/client_states.json``：

- 模块级锁串行读-改-写；写入走同目录临时文件 + ``os.replace`` 原子替换。
- 键形制 ``"<user_id>|<client_type>|<client_id>"``，同一键覆盖旧值。
- 每用户最多 20 个客户端，按 ``received_at``（同秒内按写入顺序）淘汰最旧。
- ``received_at`` 超过 30 天的条目在每次写入时清理。
- 损坏 JSON / 结构异常一律按空处理并记 warning（不抛异常、不 500）。
- 写盘失败抛 :class:`ClientStateStoreError`，由路由层转成 503（契约未定义
  该错误码，503 = 临时不可用可重试；在最终实现报告说明）。
- 敏感键兜底剔除：``config`` / ``settings``（含来源项 ``config``）中键名
  含 ``token`` / ``password`` / ``secret`` / ``credential`` / ``private_key``
  （大小写不敏感，任意嵌套层级）的条目整键剔除，只记 warning 不记值。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from config.config import get_config

logger = logging.getLogger(__name__)

CST = timezone(timedelta(hours=8))
SCHEMA_VERSION = 1
FILE_NAME = "client_states.json"
MAX_CLIENTS_PER_USER = 20
MAX_AGE_DAYS = 30

# 命中任一子串即视为敏感键（大小写不敏感）。顺序无关，只用于判定。
SENSITIVE_KEY_PARTS: Tuple[str, ...] = (
    "token",
    "password",
    "secret",
    "credential",
    "private_key",
)

_lock = threading.RLock()


class ClientStateStoreError(Exception):
    """客户端状态写盘失败（路由层映射 503，请求可重试）。"""


def _now() -> datetime:
    return datetime.now(CST)


def _now_iso() -> str:
    """服务器时间（东八区 ISO，秒精度；与契约响应示例一致）。"""
    return _now().isoformat(timespec="seconds")


def _parse_iso(value: Any) -> Optional[datetime]:
    """解析存储里的 ISO 时间；失败返回 None（不抛）。"""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=CST)
    return parsed


def _state_dir() -> str:
    return os.path.join(get_config().DATA_DIR, "state")


def state_path() -> str:
    """``client_states.json`` 的绝对路径（测试/排查用）。"""
    return os.path.join(_state_dir(), FILE_NAME)


def _empty_store() -> Dict[str, Any]:
    return {"schema": SCHEMA_VERSION, "updated_at": None, "clients": {}}


def _load_store() -> Dict[str, Any]:
    """读盘并容错：文件缺失返回空；损坏/结构异常按空处理并记 warning。"""
    path = state_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return _empty_store()
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.warning("[ClientState] 状态文件读取失败，按空处理: %s", exc)
        return _empty_store()

    if not isinstance(data, dict):
        logger.warning("[ClientState] 状态文件结构异常（非对象），按空处理")
        return _empty_store()
    clients = data.get("clients")
    if not isinstance(clients, dict):
        logger.warning("[ClientState] 状态文件缺少 clients 对象，按空处理")
        return _empty_store()

    # 只保留形状可信的条目；损坏条目静默丢弃（不影响其他客户端）。
    clean: Dict[str, Any] = {}
    for key, entry in clients.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        clean[key] = entry
    data["clients"] = clean
    return data


def _write_store(data: Dict[str, Any]) -> None:
    """原子写：同目录临时文件 + fsync + os.replace；失败抛 ClientStateStoreError。"""
    directory = _state_dir()
    path = os.path.join(directory, FILE_NAME)
    tmp_path: Optional[str] = None
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            prefix=".client_states-", suffix=".tmp", dir=directory
        )
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    except (OSError, TypeError, ValueError) as exc:
        logger.error("[ClientState] 状态文件写入失败: %s", exc)
        raise ClientStateStoreError("客户端状态写入失败") from exc
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _is_sensitive_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    lowered = key.lower()
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def _strip_sensitive(value: Any, path: str, removed: List[str]) -> Any:
    """递归剔除敏感键；``removed`` 收集被剔除键的路径（只含键名/索引，不含值）。"""
    if isinstance(value, dict):
        clean: Dict[str, Any] = {}
        for key, item in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            if _is_sensitive_key(key):
                removed.append(child_path)
                continue
            clean[key] = _strip_sensitive(item, child_path, removed)
        return clean
    if isinstance(value, list):
        return [
            _strip_sensitive(item, f"{path}[{index}]", removed)
            for index, item in enumerate(value)
        ]
    return value


def strip_sensitive_keys(value: Any, path: str = "") -> Tuple[Any, List[str]]:
    """对外暴露的纯函数：返回 ``(剔除后的值, 被剔除键路径列表)``。"""
    removed: List[str] = []
    return _strip_sensitive(value, path, removed), removed


def sanitize_report(report: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """对客户端快照做敏感键剔除（``settings`` + 每个来源的 ``config``）。"""
    removed: List[str] = []
    clean = dict(report)
    settings = clean.get("settings")
    if isinstance(settings, dict):
        clean["settings"] = _strip_sensitive(settings, "settings", removed)
    sources = clean.get("sources")
    if isinstance(sources, list):
        clean_sources: List[Any] = []
        for index, item in enumerate(sources):
            if not isinstance(item, dict):
                clean_sources.append(item)
                continue
            source = dict(item)
            config = source.get("config")
            if isinstance(config, dict):
                source["config"] = _strip_sensitive(
                    config, f"sources[{index}].config", removed
                )
            clean_sources.append(source)
        clean["sources"] = clean_sources
    return clean, removed


def _cleanup_expired(clients: Dict[str, Any]) -> int:
    """清理 ``received_at`` 超过 30 天的条目；返回删除数量。"""
    cutoff = _now() - timedelta(days=MAX_AGE_DAYS)
    expired: List[str] = []
    for key, entry in clients.items():
        if not isinstance(entry, dict):
            expired.append(key)
            continue
        received = _parse_iso(entry.get("received_at"))
        if received is None or received < cutoff:
            expired.append(key)
    for key in expired:
        clients.pop(key, None)
    return len(expired)


def _evict_oldest_for_user(clients: Dict[str, Any], user_id: str) -> int:
    """每用户最多 20 个客户端：按 (received_at, 文件内写入顺序) 淘汰最旧。"""
    items = list(clients.items())
    user_items = [
        (index, key, entry)
        for index, (key, entry) in enumerate(items)
        if isinstance(entry, dict) and entry.get("user_id") == user_id
    ]
    overflow = len(user_items) - MAX_CLIENTS_PER_USER
    if overflow <= 0:
        return 0

    def _sort_key(item: Tuple[int, str, Dict[str, Any]]):
        index, _key, entry = item
        received = _parse_iso(entry.get("received_at"))
        # 解析失败视为最旧；同秒以写入顺序（index 越大越新）兜底。
        ts = received.timestamp() if received is not None else float("-inf")
        return (ts, index)

    for _index, key, _entry in sorted(user_items, key=_sort_key)[:overflow]:
        clients.pop(key, None)
    return overflow


def save_client_state(user_id: str, report: Dict[str, Any]) -> str:
    """写入/覆盖一个客户端快照，返回服务端 ``received_at``。

    ``report`` 为已通过路由层 pydantic 校验的规范字典，含
    ``client_type`` / ``client_id`` / ``client_name`` / ``app_version`` /
    ``platform`` / ``reported_at`` / ``sources`` / ``settings`` / ``rules``。
    """
    client_type = str(report.get("client_type") or "")
    client_id = str(report.get("client_id") or "")
    received_at = _now_iso()
    clean, removed = sanitize_report(report)
    if removed:
        # 只记键路径，不记值（契约隐私要求）。
        logger.warning(
            "[ClientState] 已剔除 %d 个敏感配置键: %s",
            len(removed),
            ", ".join(removed[:20]),
        )

    entry: Dict[str, Any] = {
        "user_id": user_id,
        "client_type": client_type,
        "client_id": client_id,
        "client_name": clean.get("client_name") or "",
        "app_version": clean.get("app_version") or "",
        "platform": clean.get("platform") or "",
        "reported_at": clean.get("reported_at"),
        "received_at": received_at,
        "sources": clean.get("sources") or [],
        "settings": clean.get("settings") if isinstance(clean.get("settings"), dict) else {},
        "rules": clean.get("rules") or [],
    }
    key = f"{user_id}|{client_type}|{client_id}"

    with _lock:
        data = _load_store()
        clients: Dict[str, Any] = data["clients"]
        # 覆盖时先删后插：把该键移到末尾，等价于最近写入顺序（同秒淘汰兜底）。
        clients.pop(key, None)
        clients[key] = entry
        _cleanup_expired(clients)
        _evict_oldest_for_user(clients, user_id)
        data["schema"] = SCHEMA_VERSION
        data["updated_at"] = received_at
        _write_store(data)
    return received_at


def load_client_states(user_id: str) -> List[Dict[str, Any]]:
    """读取该用户的全部客户端快照（深拷贝；任何读失败都返回空列表）。"""
    with _lock:
        data = _load_store()
        entries = [
            json.loads(json.dumps(entry, ensure_ascii=False))
            for entry in data["clients"].values()
            if isinstance(entry, dict) and entry.get("user_id") == user_id
        ]
    return entries
