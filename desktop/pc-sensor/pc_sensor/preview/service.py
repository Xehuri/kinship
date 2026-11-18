# -*- coding: utf-8 -*-
"""本地数据预览服务：生命周期、单线程调度与只读快照（零上传、仅内存）。

- 快速源（activity / apps / clipboard）每 2 秒采样一次
- 屏幕帧 + OCR 每 ``interval_seconds`` 秒采集一次（默认 20 秒）
- 配置只持久化到数据目录下的 ``preview_config.json``；预览数据不落盘
- 所有对外异常都在服务内部吞掉并记日志，绝不影响采集端主程序
"""

import copy
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime
from typing import Any

from .activity import (
    ACTIVITY_RETAIN_MINUTES,
    ACTIVITY_SAMPLE_INTERVAL,
    ActivitySampler,
)
from .apps import AppTimelineTracker
from .capture import (
    DEFAULT_MIN_CHANGE_RATIO,
    FULL_MAX_WIDTH,
    FULL_QUALITY,
    THUMB_MAX_WIDTH,
    THUMB_QUALITY,
    ScreenCapturer,
)
from .clipboard import ClipboardReader
from .ocr import OCRChain
from .store import APP_EVENT_LIMIT, PreviewStore

logger = logging.getLogger("pc_sensor.preview.service")

# 预览数据隐私说明（页面横幅与状态接口共用）
PRIVACY_NOTICE = "所有预览数据仅保存在本机内存，不上传服务器"

# 配置字段与默认值（字段名与预览契约一致）
DEFAULT_PREVIEW_CONFIG: dict[str, Any] = {
    "enabled": True,
    "interval_seconds": 20,
    "min_change_ratio": DEFAULT_MIN_CHANGE_RATIO,
    "max_frames": 20,
    "max_clipboard": 30,
    "sources": {
        "screen": True,
        "ocr": True,
        "apps": True,
        "clipboard": False,
        "activity": True,
    },
}
PREVIEW_SOURCE_KEYS = ("screen", "ocr", "apps", "clipboard", "activity")

# 配置夹紧范围
INTERVAL_SECONDS_MIN = 5
INTERVAL_SECONDS_MAX = 600
MIN_CHANGE_RATIO_MIN = 0.0
MIN_CHANGE_RATIO_MAX = 1.0
MAX_FRAMES_MIN = 1
MAX_FRAMES_MAX = 60
MAX_CLIPBOARD_MIN = 1
MAX_CLIPBOARD_MAX = 100
# 快速源采样间隔（秒）与调度线程轮询粒度（秒）
FAST_TICK_SECONDS = 2.0
LOOP_WAIT_SECONDS = 0.5
# stop() 等待调度线程退出的最长时间（秒）
STOP_TIMEOUT = 5.0
# 帧 / 剪贴板接口的 limit 上限
FRAMES_LIMIT_MAX = 30
CLIPBOARD_LIMIT_MAX = 100


def _now() -> datetime:
    """当前本地时间（带时区偏移）。"""
    return datetime.now().astimezone()


def _iso(moment: datetime) -> str:
    """把时间转成本地 ISO 字符串（秒级精度）。"""
    return moment.isoformat(timespec="seconds")


def _clamp_int(value: Any, minimum: int, maximum: int, fallback: int) -> int:
    """把值夹紧到整数区间；非法值返回 fallback。"""
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return int(fallback)
    return max(int(minimum), min(int(maximum), number))


def _clamp_float(value: Any, minimum: float, maximum: float, fallback: float) -> float:
    """把值夹紧到浮点区间；非法值返回 fallback。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(fallback)
    if number != number:  # NaN
        return float(fallback)
    return max(float(minimum), min(float(maximum), number))


def _safe_available(provider: Any) -> bool:
    """安全读取提供方 available（异常视为不可用）。"""
    try:
        return bool(provider.available)
    except Exception:  # noqa: BLE001 - 状态读取失败不影响主流程
        return False


def _source_entry(
    enabled: Any,
    available: bool,
    engine: str | None = None,
    detail: str = "",
) -> dict[str, Any]:
    """构造 status.sources 里的单个数据源条目。"""
    entry: dict[str, Any] = {
        "enabled": bool(enabled),
        "available": bool(available),
    }
    if engine is not None:
        entry["engine"] = str(engine or "") if available else ""
    entry["detail"] = str(detail or "") or ("" if enabled else "已关闭")
    return entry


def _normalize_config(raw: Any) -> dict[str, Any]:
    """把任意来源的配置归一化为完整合法配置（缺失字段用默认值）。"""
    config = copy.deepcopy(DEFAULT_PREVIEW_CONFIG)
    if not isinstance(raw, dict):
        return config
    if "enabled" in raw:
        config["enabled"] = bool(raw.get("enabled"))
    config["interval_seconds"] = _clamp_int(
        raw.get("interval_seconds"),
        INTERVAL_SECONDS_MIN,
        INTERVAL_SECONDS_MAX,
        DEFAULT_PREVIEW_CONFIG["interval_seconds"],
    )
    config["min_change_ratio"] = _clamp_float(
        raw.get("min_change_ratio"),
        MIN_CHANGE_RATIO_MIN,
        MIN_CHANGE_RATIO_MAX,
        DEFAULT_PREVIEW_CONFIG["min_change_ratio"],
    )
    config["max_frames"] = _clamp_int(
        raw.get("max_frames"),
        MAX_FRAMES_MIN,
        MAX_FRAMES_MAX,
        DEFAULT_PREVIEW_CONFIG["max_frames"],
    )
    config["max_clipboard"] = _clamp_int(
        raw.get("max_clipboard"),
        MAX_CLIPBOARD_MIN,
        MAX_CLIPBOARD_MAX,
        DEFAULT_PREVIEW_CONFIG["max_clipboard"],
    )
    raw_sources = raw.get("sources")
    if isinstance(raw_sources, dict):
        for key in PREVIEW_SOURCE_KEYS:
            if key in raw_sources:
                config["sources"][key] = bool(raw_sources[key])
    return config


class PreviewService:
    """本地数据预览服务（幂等 start/stop，线程安全快照）。"""

    def __init__(
        self,
        config_path: str,
        *,
        capturer: Any | None = None,
        ocr_chain: Any | None = None,
        clipboard: Any | None = None,
        activity: Any | None = None,
        apps: Any | None = None,
    ) -> None:
        """创建服务但不启动调度线程。

        Args:
            config_path: preview_config.json 路径；空串表示不持久化。
            capturer / ocr_chain / clipboard / activity / apps: 可注入替身
                （测试用），默认使用真实平台实现。
        """
        self._config_path = str(config_path or "")
        self._lock = threading.RLock()
        self._config = self._load_config()
        self._store = PreviewStore(
            max_frames=self._config["max_frames"],
            max_clipboard=self._config["max_clipboard"],
        )
        self._capturer = capturer if capturer is not None else ScreenCapturer()
        self._ocr = ocr_chain if ocr_chain is not None else OCRChain()
        self._clipboard = clipboard if clipboard is not None else ClipboardReader()
        self._activity = activity if activity is not None else ActivitySampler()
        self._apps = apps if apps is not None else AppTimelineTracker()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_saved_image: Any = None
        self._last_screen_error = ""
        self._last_fast_poll = 0.0
        self._last_screen_capture = 0.0

    # ---- 配置 ----

    def _load_config(self) -> dict[str, Any]:
        """读取预览配置；缺失或损坏时回退默认配置（不主动创建文件）。"""
        if not self._config_path:
            return copy.deepcopy(DEFAULT_PREVIEW_CONFIG)
        try:
            if os.path.exists(self._config_path):
                with open(self._config_path, "r", encoding="utf-8") as file:
                    return _normalize_config(json.load(file))
        except Exception as e:  # noqa: BLE001 - 配置损坏时回退默认
            logger.warning("读取预览配置失败，使用默认配置: %s", e)
        return copy.deepcopy(DEFAULT_PREVIEW_CONFIG)

    def _save_config(self, config: dict[str, Any]) -> bool:
        """原子写入预览配置（同目录 tmp + os.replace）。"""
        if not self._config_path:
            return False
        directory = os.path.dirname(os.path.abspath(self._config_path))
        temp_path = f"{self._config_path}.tmp"
        try:
            os.makedirs(directory, exist_ok=True)
            with open(temp_path, "w", encoding="utf-8") as file:
                json.dump(config, file, ensure_ascii=False, indent=2)
            os.replace(temp_path, self._config_path)
            return True
        except Exception as e:  # noqa: BLE001 - 写盘失败不影响内存配置生效
            logger.warning("保存预览配置失败: %s", e)
            try:
                os.remove(temp_path)
            except OSError:
                pass
            return False

    @property
    def config(self) -> dict[str, Any]:
        """当前配置副本。"""
        with self._lock:
            return copy.deepcopy(self._config)

    def update_config(self, data: dict[str, Any]) -> dict[str, Any]:
        """更新并持久化预览配置（夹紧后生效），返回新配置副本。"""
        payload = data if isinstance(data, dict) else {}
        with self._lock:
            merged = copy.deepcopy(self._config)
            if "enabled" in payload:
                merged["enabled"] = bool(payload.get("enabled"))
            if "interval_seconds" in payload:
                merged["interval_seconds"] = _clamp_int(
                    payload.get("interval_seconds"),
                    INTERVAL_SECONDS_MIN,
                    INTERVAL_SECONDS_MAX,
                    merged["interval_seconds"],
                )
            if "min_change_ratio" in payload:
                merged["min_change_ratio"] = _clamp_float(
                    payload.get("min_change_ratio"),
                    MIN_CHANGE_RATIO_MIN,
                    MIN_CHANGE_RATIO_MAX,
                    merged["min_change_ratio"],
                )
            if "max_frames" in payload:
                merged["max_frames"] = _clamp_int(
                    payload.get("max_frames"),
                    MAX_FRAMES_MIN,
                    MAX_FRAMES_MAX,
                    merged["max_frames"],
                )
            if "max_clipboard" in payload:
                merged["max_clipboard"] = _clamp_int(
                    payload.get("max_clipboard"),
                    MAX_CLIPBOARD_MIN,
                    MAX_CLIPBOARD_MAX,
                    merged["max_clipboard"],
                )
            raw_sources = payload.get("sources")
            if isinstance(raw_sources, dict):
                for key in PREVIEW_SOURCE_KEYS:
                    if key in raw_sources:
                        merged["sources"][key] = bool(raw_sources[key])
            self._config = merged
            self._store.set_limits(
                max_frames=merged["max_frames"],
                max_clipboard=merged["max_clipboard"],
            )
            if not self._save_config(merged):
                logger.warning("预览配置未写入磁盘，仅在本次运行内生效")
        return copy.deepcopy(merged)

    # ---- 生命周期 ----

    @property
    def running(self) -> bool:
        """调度线程是否在运行。"""
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self) -> bool:
        """启动调度线程（幂等）；已在运行时返回 False。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._run_loop,
                name="preview-loop",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        logger.info("本地数据预览服务已启动（配置: %s）", self._config_path or "内存")
        return True

    def stop(self) -> bool:
        """停止调度线程（幂等）；返回本次是否停止了一个已启动的服务。"""
        with self._lock:
            thread = self._thread
            self._thread = None
            self._stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=STOP_TIMEOUT)
        self._close_capturer()
        if thread is not None:
            logger.info("本地数据预览服务已停止")
        return thread is not None

    def _close_capturer(self) -> None:
        """释放截屏后端资源（幂等）。"""
        closer = getattr(self._capturer, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception as e:  # noqa: BLE001 - 关闭失败不影响退出
                logger.info("关闭截屏后端失败: %s", e)

    # ---- 调度 ----

    def _run_loop(self) -> None:
        """单线程调度循环；整体异常保护，不外溢到主程序。"""
        while not self._stop_event.is_set():
            try:
                self._tick_once()
            except Exception as e:  # noqa: BLE001 - 预览异常绝不影响采集端
                logger.warning("本地数据预览调度异常: %s", e)
            if self._stop_event.wait(LOOP_WAIT_SECONDS):
                break
        logger.info("本地数据预览循环已退出")

    def _tick_once(self) -> None:
        """按调度间隔执行一次快速源采样与屏幕采集。"""
        with self._lock:
            config = copy.deepcopy(self._config)
        if not config.get("enabled"):
            return
        now = time.monotonic()
        if now - self._last_fast_poll >= FAST_TICK_SECONDS:
            self._last_fast_poll = now
            self._poll_fast(config)
        interval = float(config.get("interval_seconds") or 20)
        if now - self._last_screen_capture >= interval:
            self._last_screen_capture = now
            self._capture_screen(config)

    def poll_once(self) -> None:
        """手动触发一次快速源采样（activity / apps / clipboard）。"""
        with self._lock:
            config = copy.deepcopy(self._config)
        self._poll_fast(config)

    def capture_once(self) -> bool:
        """手动触发一次屏幕采集（含 OCR），返回是否保存了新帧。"""
        with self._lock:
            config = copy.deepcopy(self._config)
        return self._capture_screen(config)

    def _poll_fast(self, config: dict[str, Any]) -> None:
        """采样 activity / apps / clipboard，单个源失败不影响其他源。"""
        sources = config.get("sources") or {}
        if sources.get("apps") and _safe_available(self._apps):
            try:
                self._poll_apps()
            except Exception as e:  # noqa: BLE001 - 单个源失败不中断调度
                logger.warning("前台应用采样失败: %s", e)
        if sources.get("activity") and _safe_available(self._activity):
            try:
                self._poll_activity()
            except Exception as e:  # noqa: BLE001
                logger.warning("输入活跃度采样失败: %s", e)
        if sources.get("clipboard") and _safe_available(self._clipboard):
            try:
                self._poll_clipboard()
            except Exception as e:  # noqa: BLE001
                logger.warning("剪贴板采样失败: %s", e)

    def _poll_apps(self) -> None:
        """采样一次前台窗口，写入增量时长与切换事件。"""
        result = self._apps.poll()
        for delta in result.get("elapsed") or []:
            self._store.add_app_seconds(
                str(delta.get("process") or ""),
                str(delta.get("title") or ""),
                float(delta.get("seconds") or 0.0),
            )
        event = result.get("event")
        if isinstance(event, dict):
            self._store.add_app_event(event)

    def _poll_activity(self) -> None:
        """采样一次输入活跃度并累加到当前分钟桶。"""
        sample = self._activity.sample()
        self._store.set_idle_seconds(float(sample.get("idle_seconds") or 0.0))
        if sample.get("active"):
            self._store.add_activity(
                str(sample.get("minute") or ""),
                float(getattr(self._activity, "interval_seconds", ACTIVITY_SAMPLE_INTERVAL)),
            )

    def _poll_clipboard(self) -> None:
        """采样一次剪贴板，有新文本时写入存储。"""
        item = self._clipboard.poll()
        if not item:
            return
        self._store.add_clipboard(
            {
                "ts": _iso(_now()),
                "chars": int(item.get("chars") or 0),
                "truncated": bool(item.get("truncated")),
                "text": str(item.get("text") or ""),
            }
        )

    def _capture_screen(self, config: dict[str, Any]) -> bool:
        """采集一帧屏幕：变化检测 -> 缩略图/全图编码 -> OCR -> 存内存。"""
        capturer = self._capturer
        if not _safe_available(capturer):
            return False
        try:
            image = capturer.grab()
        except Exception as e:  # noqa: BLE001 - 截屏失败不中断调度
            self._note_screen_failure(f"截屏异常: {e}")
            return False
        if image is None:
            self._note_screen_failure("未获取到屏幕图像")
            return False
        try:
            ratio = (
                1.0
                if self._last_saved_image is None
                else float(capturer.change_ratio(self._last_saved_image, image))
            )
        except Exception as e:  # noqa: BLE001 - 计算失败按变化处理
            logger.warning("计算画面变化失败，按变化处理: %s", e)
            ratio = 1.0
        threshold = float(config.get("min_change_ratio", DEFAULT_MIN_CHANGE_RATIO))
        if self._last_saved_image is not None and ratio < threshold:
            self._store.inc_skipped_frames()
            return False
        try:
            thumb = capturer.to_data_url(
                capturer.encode_jpeg(image, THUMB_MAX_WIDTH, THUMB_QUALITY)
            )
            full_jpeg = capturer.encode_jpeg(image, FULL_MAX_WIDTH, FULL_QUALITY)
        except Exception as e:  # noqa: BLE001 - 编码失败不保存该帧
            self._note_screen_failure(f"编码屏幕图像失败: {e}")
            return False
        process, title = self._foreground()
        width, height = image.size
        frame = {
            "ts": _iso(_now()),
            "thumb": thumb,
            "width": int(width),
            "height": int(height),
            "change_ratio": round(float(ratio), 4),
            "process": process,
            "title": title,
            "ocr": self._recognize(full_jpeg, config),
        }
        self._store.add_frame(frame, jpeg=full_jpeg)
        self._last_saved_image = image
        self._last_screen_error = ""
        return True

    def _recognize(self, image_bytes: bytes, config: dict[str, Any]) -> dict[str, Any] | None:
        """对全图做一次本地 OCR；关闭或失败时返回 None。"""
        sources = config.get("sources") or {}
        if not sources.get("ocr"):
            return None
        try:
            result = self._ocr.recognize(image_bytes)
        except Exception as e:  # noqa: BLE001 - OCR 失败不影响帧保存
            logger.warning("本地 OCR 调用异常: %s", e)
            return None
        if result is None or result.error:
            return None
        return {
            "engine": str(result.engine or ""),
            "ms": int(result.ms),
            "lang": str(result.lang or ""),
            "chars": len(result.text),
            "truncated": bool(result.truncated),
            "text": result.text,
        }

    def _foreground(self) -> tuple[str, str]:
        """取当前前台进程名与窗口标题；不可用时返回空串。"""
        if not _safe_available(self._apps):
            return "", ""
        try:
            current = self._apps.current()
        except Exception as e:  # noqa: BLE001 - 元信息失败不影响帧
            logger.debug("读取当前前台窗口失败: %s", e)
            return "", ""
        if not isinstance(current, dict):
            return "", ""
        return str(current.get("process") or ""), str(current.get("title") or "")

    def _note_screen_failure(self, message: str) -> None:
        """记录截屏失败原因；同一原因只告警一次，避免日志刷屏。"""
        if message != self._last_screen_error:
            self._last_screen_error = message
            logger.warning("本地预览截屏失败: %s", message)

    # ---- 快照 ----

    def status(self) -> dict[str, Any]:
        """状态快照（字段名与预览契约一致）。"""
        with self._lock:
            config = copy.deepcopy(self._config)
        sources = config.get("sources") or {}
        try:
            ocr_status = self._ocr.status()
        except Exception as e:  # noqa: BLE001 - OCR 状态失败不影响整体状态
            logger.warning("读取 OCR 状态失败: %s", e)
            ocr_status = {"available": False, "engine": "", "detail": f"OCR 状态读取失败: {e}"}
        return {
            "ok": True,
            "enabled": bool(config.get("enabled")),
            "interval_seconds": int(config.get("interval_seconds") or 0),
            "platform": sys.platform,
            "privacy": PRIVACY_NOTICE,
            "sources": {
                "screen": _source_entry(
                    sources.get("screen"),
                    _safe_available(self._capturer),
                    getattr(self._capturer, "engine", ""),
                    getattr(self._capturer, "detail", ""),
                ),
                "ocr": _source_entry(
                    sources.get("ocr"),
                    bool(ocr_status.get("available")),
                    str(ocr_status.get("engine") or ""),
                    str(ocr_status.get("detail") or ""),
                ),
                "apps": _source_entry(
                    sources.get("apps"),
                    _safe_available(self._apps),
                    detail=str(getattr(self._apps, "detail", "") or ""),
                ),
                "clipboard": _source_entry(
                    sources.get("clipboard"),
                    _safe_available(self._clipboard),
                    detail=str(getattr(self._clipboard, "detail", "") or ""),
                ),
                "activity": _source_entry(
                    sources.get("activity"),
                    _safe_available(self._activity),
                    detail=str(getattr(self._activity, "detail", "") or ""),
                ),
            },
            "counters": self._store.counters(),
            "last_frame_at": self._store.last_frame_at(),
        }

    def frames(self, limit: int = 12) -> dict[str, Any]:
        """最近若干帧（含缩略图与 OCR 文本，不含全图）。"""
        count = _clamp_int(limit, 1, FRAMES_LIMIT_MAX, 12)
        return {
            "ok": True,
            "frames": self._store.frames(count),
            "total": self._store.frame_count(),
        }

    def frame_image(self, frame_id: str) -> bytes | None:
        """按帧 id 取全图 JPEG；不存在或已淘汰返回 None。"""
        return self._store.frame_bytes(frame_id)

    def apps(self, limit: int = 50) -> dict[str, Any]:
        """前台应用时间线快照。"""
        count = _clamp_int(limit, 1, APP_EVENT_LIMIT, 50)
        available = _safe_available(self._apps)
        current = None
        if available:
            try:
                current = self._apps.current()
            except Exception as e:  # noqa: BLE001 - 当前窗口读取失败返回空
                logger.debug("读取当前前台窗口失败: %s", e)
        return {
            "ok": True,
            "available": available,
            "current": current,
            "events": self._store.app_events(count) if available else [],
            "today": self._store.apps_today() if available else [],
            "total_seconds": self._store.apps_total_seconds() if available else 0,
        }

    def clipboard(self, limit: int = 20) -> dict[str, Any]:
        """剪贴板记录快照（关闭时 items 为空，enabled=false）。"""
        count = _clamp_int(limit, 1, CLIPBOARD_LIMIT_MAX, 20)
        with self._lock:
            config = copy.deepcopy(self._config)
        sources = config.get("sources") or {}
        return {
            "ok": True,
            "available": _safe_available(self._clipboard),
            "enabled": bool(sources.get("clipboard")),
            "items": self._store.clipboard(count),
        }

    def activity(self, minutes: int = 30) -> dict[str, Any]:
        """活跃度分钟桶快照（只保留最近 60 分钟）。"""
        count = _clamp_int(minutes, 1, ACTIVITY_RETAIN_MINUTES, 30)
        return {
            "ok": True,
            "available": _safe_available(self._activity),
            "idle_seconds": int(round(self._store.idle_seconds())),
            "minutes": self._store.activity(count),
        }

    def export(self, agent_id: str = "default-agent", version: str = "") -> dict[str, Any]:
        """导出预览快照（手动触发；只含缩略图与 OCR，不含全图）。"""
        config = self.config
        frames_limit = _clamp_int(config.get("max_frames"), 1, FRAMES_LIMIT_MAX, 12)
        return {
            "ok": True,
            "generated_at": _iso(_now()),
            "agent_id": str(agent_id or "default-agent"),
            "version": str(version or ""),
            "config": config,
            "status": self.status(),
            "frames": self.frames(frames_limit)["frames"],
            "apps": self.apps(50),
            "clipboard": self.clipboard(20),
            "activity": self.activity(30),
        }
