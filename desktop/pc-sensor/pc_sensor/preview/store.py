# -*- coding: utf-8 -*-
"""预览数据内存存储：环形缓冲 + 今日应用时长聚合（只存内存、不落盘）。

所有读写都在 store 锁内完成；进程退出即释放，不写任何文件。

帧记录带两个标识：短号 ``id``（``f1``、会话内序号，桌面界面继续用它）与全局唯一
``uid``（``<instance8>-<epoch_ms>-<seq>-<rand4>``，跨重启、跨设备、同秒重启都不撞号，
上传载荷用它）。
"""

import logging
import threading
import time
import uuid
from collections import OrderedDict, deque
from datetime import date, datetime
from typing import Any

logger = logging.getLogger("pc_sensor.preview.store")

# 应用切换事件保留条数
APP_EVENT_LIMIT = 200
# 活跃度分钟桶保留数量
ACTIVITY_RETAIN_MINUTES = 60
# 帧 / 剪贴板默认容量
DEFAULT_MAX_FRAMES = 20
DEFAULT_MAX_CLIPBOARD = 30
# 帧 uid 的实例前缀：最多 8 位小写字母 / 数字，无法提取时回退 local
INSTANCE_SLUG_MAX_CHARS = 8
INSTANCE_SLUG_FALLBACK = "local"


def normalize_instance_slug(value: Any) -> str:
    """把实例标识压成 uid 前缀：只保留 ASCII 小写字母与数字，最多 8 位。

    连字符、大写、空白与其它字符一律丢弃（``A1B2-C3D4`` -> ``a1b2c3d4``）；
    没有任何有效字符（空串 / 只有分隔符）时返回空串，由调用方回退 ``local``。
    """
    raw = str(value or "").strip().lower()
    cleaned = "".join(ch for ch in raw if ch.isascii() and ch.isalnum())
    return cleaned[:INSTANCE_SLUG_MAX_CHARS]


class RingBuffer:
    """线程安全的定长环形缓冲（满后淘汰最旧元素）。"""

    def __init__(self, capacity: int) -> None:
        self._lock = threading.RLock()
        self._capacity = max(1, int(capacity))
        self._items: deque[Any] = deque(maxlen=self._capacity)

    @property
    def capacity(self) -> int:
        """当前容量。"""
        with self._lock:
            return self._capacity

    def set_capacity(self, capacity: int) -> None:
        """调整容量；缩小时立即淘汰最旧元素。"""
        with self._lock:
            self._capacity = max(1, int(capacity))
            self._items = deque(self._items, maxlen=self._capacity)

    def append(self, item: Any) -> None:
        """追加一条记录（满时自动淘汰最旧）。"""
        with self._lock:
            self._items.append(item)

    def snapshot(self) -> list[Any]:
        """返回当前元素的浅拷贝列表（按插入顺序，旧 -> 新）。"""
        with self._lock:
            return list(self._items)

    def clear(self) -> None:
        """清空缓冲。"""
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


class PreviewStore:
    """预览数据存储：帧、剪贴板、应用事件、活跃度分钟桶与今日应用时长。

    ``frames`` / ``clipboard`` 的公开序列化会剔除以下划线开头的内部字段
    （例如全图 JPEG 字节），全图只能通过 ``frame_bytes`` 单独取。
    """

    def __init__(
        self,
        max_frames: int = DEFAULT_MAX_FRAMES,
        max_clipboard: int = DEFAULT_MAX_CLIPBOARD,
        max_app_events: int = APP_EVENT_LIMIT,
        max_activity_minutes: int = ACTIVITY_RETAIN_MINUTES,
        instance_slug: str = "",
    ) -> None:
        """创建存储。

        Args:
            instance_slug: 帧 uid 的实例前缀（桌面端 ``instance_id`` 的前 8 位
                slug）；空串或没有有效字符时前缀回退 ``local``。
        """
        self._lock = threading.RLock()
        self._frames = RingBuffer(max_frames)
        self._clipboard = RingBuffer(max_clipboard)
        self._app_events = RingBuffer(max_app_events)
        self._activity: OrderedDict[str, float] = OrderedDict()
        self._max_activity_minutes = max(1, int(max_activity_minutes))
        self._idle_seconds = 0.0
        self._frame_seq = 0
        self._instance_slug = normalize_instance_slug(instance_slug) or (
            INSTANCE_SLUG_FALLBACK
        )
        self._clipboard_seq = 0
        self._skipped_frames = 0
        self._ocr_texts = 0
        self._uia_texts = 0
        self._hybrid_texts = 0
        self._deduped_frames = 0
        self._skipped_privacy = 0
        self._aligned_misses = 0
        self._frame_total = 0
        self._trigger_counts: dict[str, int] = {}
        self._last_frame_at: str | None = None
        self._today_key = ""
        self._today: dict[str, dict[str, Any]] = {}

    # ---- 容量 ----

    def set_limits(
        self,
        max_frames: int | None = None,
        max_clipboard: int | None = None,
    ) -> None:
        """按配置调整帧 / 剪贴板环形缓冲容量。"""
        if max_frames is not None:
            self._frames.set_capacity(max_frames)
        if max_clipboard is not None:
            self._clipboard.set_capacity(max_clipboard)

    # ---- 屏幕帧 ----

    def add_frame(self, frame: dict[str, Any], jpeg: bytes | None = None) -> str:
        """追加一帧（自动生成短号 ``id`` 与全局唯一 ``uid``），返回帧短号。

        ``id`` 仍是进程内序号（``f1``、``f2``…），供桌面历史 / 详情使用；
        ``uid`` 形如 ``<instance8>-<epoch_ms>-<seq>-<rand4>``（实例前缀 + 帧 ts 的
        毫秒时间戳 + 进程内序号 + 4 位随机小写十六进制），写进帧记录；后两段保证
        跨进程重启、同一秒重启也不撞号。
        """
        with self._lock:
            self._frame_seq += 1
            record = dict(frame)
            record["id"] = f"f{self._frame_seq}"
            record["uid"] = self._frame_uid(record)
            if jpeg is not None:
                record["_jpeg"] = jpeg
            self._frames.append(record)
            self._last_frame_at = str(record.get("ts") or "")
            self._frame_total += 1
            ocr = record.get("ocr")
            if isinstance(ocr, dict) and str(ocr.get("text") or ""):
                self._ocr_texts += 1
            source = str(record.get("text_source") or "")
            if source == "hybrid":
                self._hybrid_texts += 1
            if source in ("uia", "hybrid") and str(record.get("text") or ""):
                self._uia_texts += 1
            if record.get("aligned") is False:
                self._aligned_misses += 1
            return str(record["id"])

    def _frame_uid(self, frame: dict[str, Any]) -> str:
        """按 ``<instance8>-<epoch_ms>-<seq>-<rand4>`` 生成帧的全局唯一 uid。

        ``epoch_ms`` 取帧的 ``ts``（ISO 字符串）毫秒时间戳；缺失或解析失败时用
        当前时间，保证 uid 始终可生成、不抛异常。``rand4`` 是 ``uuid4`` 前 4 位
        小写十六进制，覆盖「同一实例 + 同一秒 + 同序号」的极端情况（例如进程在同一
        秒内重启）。调用方需持有 store 锁。
        """
        rand4 = uuid.uuid4().hex[:4]
        return (
            f"{self._instance_slug}-{self._frame_epoch_ms(frame)}-"
            f"{self._frame_seq}-{rand4}"
        )

    @staticmethod
    def _frame_epoch_ms(frame: dict[str, Any]) -> int:
        """帧采集时刻的毫秒时间戳；``ts`` 缺失或无法解析时返回当前时间。"""
        ts = str(frame.get("ts") or "")
        try:
            return int(datetime.fromisoformat(ts).timestamp() * 1000)
        except (TypeError, ValueError):
            return int(time.time() * 1000)

    def frame_uid(self, frame_id: str) -> str:
        """按短号取帧的全局唯一 uid；不存在或已淘汰返回空串。"""
        target = str(frame_id)
        with self._lock:
            for item in self._frames.snapshot():
                if str(item.get("id")) == target:
                    return str(item.get("uid") or "")
        return ""

    def frame_count(self) -> int:
        """当前保存的帧数。"""
        return len(self._frames)

    @property
    def frames_capacity(self) -> int:
        """帧环形缓冲的容量（未保存满时也返回配置上限）。"""
        return self._frames.capacity

    def frames(self, limit: int = 12) -> list[dict[str, Any]]:
        """返回最近 limit 帧（新 -> 旧），不含全图字节。"""
        count = max(1, int(limit))
        with self._lock:
            items = self._frames.snapshot()
        selected = items[-count:][::-1]
        return [
            {key: value for key, value in item.items() if not key.startswith("_")}
            for item in selected
        ]

    def frame(self, frame_id: str) -> dict[str, Any] | None:
        """按 id 取单帧完整记录；不存在或已淘汰返回 None。"""
        target = str(frame_id)
        with self._lock:
            for item in self._frames.snapshot():
                if str(item.get("id")) == target:
                    return {
                        key: value
                        for key, value in item.items()
                        if not key.startswith("_")
                    }
        return None

    def frame_bytes(self, frame_id: str) -> bytes | None:
        """按 id 取全图 JPEG 字节；不存在或已淘汰返回 None。"""
        target = str(frame_id)
        with self._lock:
            for item in self._frames.snapshot():
                if str(item.get("id")) == target:
                    jpeg = item.get("_jpeg")
                    return jpeg if isinstance(jpeg, bytes) else None
        return None

    def inc_skipped_frames(self) -> None:
        """累计"未达变化阈值"的跳过帧数。"""
        with self._lock:
            self._skipped_frames += 1

    def inc_skipped_privacy(self) -> None:
        """累计因隐私进程命中而跳过的采集次数。"""
        with self._lock:
            self._skipped_privacy += 1

    def last_frame(self) -> dict[str, Any] | None:
        """返回最近一帧的副本（不含全图字节）；无帧时返回 None。"""
        with self._lock:
            items = self._frames.snapshot()
            if not items:
                return None
            return {
                key: value for key, value in items[-1].items() if not key.startswith("_")
            }

    def note_dedup_hit(self) -> bool:
        """记录一次内容去重命中：命中最近一帧时把 ``deduped_hits`` 加一。

        Returns:
            是否命中了已有帧（没有帧时只累加计数，返回 False）。
        """
        with self._lock:
            self._deduped_frames += 1
            items = self._frames.snapshot()
            if not items:
                return False
            last = items[-1]
            last["deduped_hits"] = int(last.get("deduped_hits") or 0) + 1
            return True

    def note_trigger(self, name: str) -> None:
        """累计触发原因出现次数（状态页展示用）。"""
        key = str(name or "").strip()
        if not key:
            return
        with self._lock:
            self._trigger_counts[key] = self._trigger_counts.get(key, 0) + 1

    def triggers(self) -> list[dict[str, Any]]:
        """触发原因计数（按次数倒序）。"""
        with self._lock:
            items = sorted(self._trigger_counts.items(), key=lambda kv: kv[1], reverse=True)
        return [{"name": name, "count": count} for name, count in items]

    # ---- 剪贴板 ----

    def add_clipboard(self, item: dict[str, Any]) -> str:
        """追加一条剪贴板记录（自动生成 id），返回记录 id。"""
        with self._lock:
            self._clipboard_seq += 1
            record = dict(item)
            record["id"] = f"c{self._clipboard_seq}"
            self._clipboard.append(record)
            return str(record["id"])

    def clipboard(self, limit: int = 20) -> list[dict[str, Any]]:
        """返回最近 limit 条剪贴板记录（新 -> 旧）。"""
        count = max(1, int(limit))
        with self._lock:
            items = self._clipboard.snapshot()
        return list(items[-count:][::-1])

    # ---- 前台应用 ----

    def add_app_event(self, event: dict[str, Any]) -> None:
        """追加一条窗口切换事件（环形缓冲保留最近 200 条）。"""
        self._app_events.append(dict(event))

    def app_events(self, limit: int = 50) -> list[dict[str, Any]]:
        """返回最近 limit 条窗口切换事件（新 -> 旧）。"""
        count = max(1, int(limit))
        with self._lock:
            items = self._app_events.snapshot()
        return list(items[-count:][::-1])

    def add_app_seconds(self, process: str, title: str, seconds: float) -> None:
        """把一段前台时长累加到今日聚合（按 process 聚合，标题取最新）。"""
        try:
            amount = float(seconds)
        except (TypeError, ValueError):
            return
        if amount <= 0:
            return
        name = str(process or "").strip()
        window_title = str(title or "").strip()
        key = name or window_title
        if not key:
            return
        with self._lock:
            self._ensure_today()
            entry = self._today.get(key)
            if entry is None:
                entry = {
                    "process": name or window_title,
                    "title": window_title,
                    "seconds": 0.0,
                }
                self._today[key] = entry
            entry["seconds"] = float(entry.get("seconds", 0.0)) + amount
            if window_title:
                entry["title"] = window_title

    def apps_today(self) -> list[dict[str, Any]]:
        """今日应用时长聚合（按秒倒序，含占比 share）。"""
        with self._lock:
            self._ensure_today()
            entries = [dict(item) for item in self._today.values()]
        total = sum(float(item.get("seconds", 0.0)) for item in entries)
        result: list[dict[str, Any]] = []
        for item in sorted(
            entries,
            key=lambda value: float(value.get("seconds", 0.0)),
            reverse=True,
        ):
            seconds = float(item.get("seconds", 0.0))
            result.append(
                {
                    "process": str(item.get("process") or ""),
                    "title": str(item.get("title") or ""),
                    "seconds": int(round(seconds)),
                    "share": round(seconds / total, 4) if total > 0 else 0.0,
                }
            )
        return result

    def apps_total_seconds(self) -> int:
        """今日已累计的前台总秒数。"""
        with self._lock:
            self._ensure_today()
            total = sum(float(item.get("seconds", 0.0)) for item in self._today.values())
        return int(round(total))

    def _ensure_today(self) -> None:
        """跨天时清空今日聚合（调用方需持有 store 锁）。"""
        today = date.today().isoformat()
        if today != self._today_key:
            self._today_key = today
            self._today = {}

    # ---- 输入活跃度 ----

    def set_idle_seconds(self, value: float) -> None:
        """记录最近一次采样的空闲秒数。"""
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            return
        self._idle_seconds = max(0.0, seconds)

    def idle_seconds(self) -> float:
        """最近一次采样的空闲秒数。"""
        with self._lock:
            return float(self._idle_seconds)

    def add_activity(self, minute_key: str, seconds: float) -> None:
        """把活跃秒数累加到本地 HH:MM 分钟桶。"""
        key = str(minute_key or "")
        try:
            amount = float(seconds)
        except (TypeError, ValueError):
            return
        if not key or amount <= 0:
            return
        with self._lock:
            self._activity[key] = self._activity.get(key, 0.0) + amount
            while len(self._activity) > self._max_activity_minutes:
                self._activity.popitem(last=False)

    def activity(self, minutes: int = 30) -> list[dict[str, Any]]:
        """返回最近 minutes 个分钟桶（旧 -> 新，活跃秒数取整）。"""
        count = max(1, int(minutes))
        with self._lock:
            items = list(self._activity.items())[-count:]
        return [
            {"minute": key, "active_seconds": int(round(value))}
            for key, value in items
        ]

    # ---- 汇总 ----

    def counters(self) -> dict[str, int]:
        """状态页计数（当前保存量、累计采集量与触发统计）。"""
        with self._lock:
            return {
                "frames": len(self._frames),
                "frame_total": self._frame_total,
                "skipped_frames": self._skipped_frames,
                "skipped_privacy": self._skipped_privacy,
                "ocr_texts": self._ocr_texts,
                "uia_texts": self._uia_texts,
                "hybrid_texts": self._hybrid_texts,
                "deduped_frames": self._deduped_frames,
                "aligned_misses": self._aligned_misses,
                "clipboard_items": len(self._clipboard),
                "app_events": len(self._app_events),
                "activity_minutes": len(self._activity),
            }

    def last_frame_at(self) -> str | None:
        """最近一帧的时间戳（ISO 字符串）；无帧时返回 None。"""
        with self._lock:
            return self._last_frame_at

    def clear_frames(self) -> None:
        """清空帧数据（隐私开关等场景使用）。"""
        with self._lock:
            self._frames.clear()
            self._last_frame_at = None
