# -*- coding: utf-8 -*-
"""前台应用时间线（本地数据预览，仅内存）。

每 2 秒采样一次前台窗口：Windows 复用 window_tracker.get_foreground_window，
Linux 回退 xdotool + psutil，其他平台不可用。窗口键变化时结算上一段时长
并产出一条事件；增量时长由预览服务写入内存存储做今日聚合。
"""

import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

logger = logging.getLogger("pc_sensor.preview.apps")

# 采样间隔（秒）
APPS_POLL_INTERVAL = 2.0
# 窗口键里保留的标题长度（避免标题微小变化频繁切段）
APP_TITLE_KEY_CHARS = 120
# 调用 xdotool 的超时（秒）
XDOTOOL_TIMEOUT = 2.0
# 连续读不到前台窗口多少次后，在 detail 里如实说明（available 语义保持不变）
APPS_MISSING_WINDOW_THRESHOLD = 3
# 连续失败时的中文原因（Windows 锁屏 / Linux 缺窗口管理器 / 权限不足都可能）
_MISSING_WINDOW_DETAIL = (
    "读不到前台窗口（连续 3 次）：可能缺少窗口管理器"
    "（Linux 的 _NET_ACTIVE_WINDOW）、处于锁屏，或权限不足"
)


@dataclass
class WindowSnapshot:
    """一次前台窗口快照。"""

    process: str = ""
    title: str = ""
    pid: int = 0


def _iso(moment: datetime) -> str:
    """把时间转成本地 ISO 字符串（带时区偏移）。"""
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.isoformat(timespec="seconds")


def _safe_int(value: Any) -> int:
    """尽力把值转成 int，失败返回 0。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class AppTimelineTracker:
    """前台应用时间线追踪器；窗口来源可注入（测试用）。"""

    def __init__(self, window_provider: Callable[[], Any] | None = None) -> None:
        self._provider = window_provider
        self._backend = ""
        self._detail = ""
        self._available = False
        self._current: dict[str, Any] | None = None
        self._last_poll: datetime | None = None
        self._xdotool = ""
        self._consecutive_misses = 0
        if window_provider is not None:
            self._backend = "custom"
            self._available = True
            return
        if sys.platform == "win32":
            try:
                from pc_sensor.window_tracker import get_foreground_window

                self._provider = get_foreground_window
                self._backend = "window_tracker"
                self._available = True
            except Exception as e:  # noqa: BLE001 - 导入失败降级为不可用
                self._detail = f"导入前台窗口采集失败: {e}"
                logger.warning("%s", self._detail)
            return
        if sys.platform.startswith("linux"):
            tool = shutil.which("xdotool")
            if tool and (
                os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
            ):
                self._xdotool = tool
                self._provider = self._read_linux
                self._backend = "xdotool"
                self._available = True
            elif tool:
                self._detail = (
                    "当前会话没有图形显示（DISPLAY / WAYLAND_DISPLAY 未设置）"
                )
            else:
                self._detail = "未检测到 xdotool（前台应用时间线仅 Windows 完整支持）"
            return
        self._detail = "当前平台不支持前台应用采集"

    @property
    def available(self) -> bool:
        """是否可以采集前台窗口。"""
        return self._available

    @property
    def backend(self) -> str:
        """当前采集后端名。"""
        return self._backend

    @property
    def detail(self) -> str:
        """不可用原因；可用时为空串。"""
        return self._detail

    def _snapshot(self) -> WindowSnapshot | None:
        """调用窗口来源并归一化为 WindowSnapshot。

        连续读不到窗口时累计失败次数，达到阈值后在 detail 里如实说明；
        成功读到一次立即清零并清除该说明（available 语义不变）。
        """
        provider = self._provider
        if provider is None:
            return None
        try:
            raw = provider()
        except Exception as e:  # noqa: BLE001 - 采集失败不中断预览循环
            logger.warning("获取前台窗口失败: %s", e)
            self._note_missing_window()
            return None
        if raw is None:
            self._note_missing_window()
            return None
        self._note_window_ok()
        if isinstance(raw, dict):
            return WindowSnapshot(
                process=str(raw.get("process") or ""),
                title=str(raw.get("title") or ""),
                pid=_safe_int(raw.get("pid")),
            )
        return WindowSnapshot(
            process=str(getattr(raw, "process", "") or ""),
            title=str(getattr(raw, "title", "") or ""),
            pid=_safe_int(getattr(raw, "pid", 0)),
        )

    def _note_missing_window(self) -> None:
        """累计连续读不到窗口的次数，达到阈值后在 detail 里说明原因。"""
        self._consecutive_misses += 1
        if self._consecutive_misses >= APPS_MISSING_WINDOW_THRESHOLD and not self._detail:
            self._detail = _MISSING_WINDOW_DETAIL
            logger.warning("%s", self._detail)

    def _note_window_ok(self) -> None:
        """成功读到窗口后清零失败计数，并清除连续失败说明。"""
        self._consecutive_misses = 0
        if self._detail == _MISSING_WINDOW_DETAIL:
            self._detail = ""

    def _read_linux(self) -> WindowSnapshot | None:
        """用 xdotool + psutil 读取 Linux 前台窗口。"""
        window_id = self._xdotool_run(["getactivewindow"])
        if not window_id:
            return None
        title = self._xdotool_run(["getwindowname", window_id]) or ""
        pid = _safe_int(self._xdotool_run(["getwindowpid", window_id]))
        process = ""
        if pid > 0:
            try:
                import psutil

                process = str(psutil.Process(pid).name() or "")
            except Exception as e:  # noqa: BLE001 - 进程已退出等情形忽略
                logger.debug("获取前台进程名失败: %s", e)
        return WindowSnapshot(process=process, title=title, pid=pid)

    def _xdotool_run(self, args: list[str]) -> str:
        """执行一条 xdotool 子命令，返回 stdout（失败返回空串）。"""
        command = [self._xdotool, *args]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=XDOTOOL_TIMEOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except Exception as e:  # noqa: BLE001 - 无 X 会话等情形忽略
            logger.debug("调用 xdotool 失败: %s", e)
            return ""
        if completed.returncode != 0:
            return ""
        return (completed.stdout or "").strip()

    def poll(self, now: datetime | None = None) -> dict[str, Any]:
        """采样一次前台窗口。

        返回 ``{"changed", "event", "elapsed", "current"}``：

        - ``elapsed``：自上次采样以来的增量时长（用于今日聚合，避免重复计数）
        - ``event``：仅在窗口键变化时产生，``seconds`` 为上一整段时长
        - ``current``：当前窗口与实时累计秒数
        """
        at = now or datetime.now()
        result: dict[str, Any] = {
            "changed": False,
            "event": None,
            "elapsed": [],
            "current": None,
        }
        if not self._available:
            return result
        snapshot = self._snapshot()
        if snapshot is None:
            # 窗口不可见（锁屏/桌面临时切换）：沿用上一段，不产生切换事件
            if self._current is not None:
                result["elapsed"].append(self._elapsed_since_last(at))
            self._last_poll = at
            result["current"] = self.current(at)
            return result

        key = (snapshot.process, snapshot.title[:APP_TITLE_KEY_CHARS])
        if self._current is None:
            self._current = {
                "process": snapshot.process,
                "title": snapshot.title,
                "pid": snapshot.pid,
                "start": at,
            }
            self._last_poll = at
            result["current"] = self.current(at)
            return result

        current_key = (
            str(self._current.get("process") or ""),
            str(self._current.get("title") or "")[:APP_TITLE_KEY_CHARS],
        )
        if key == current_key:
            result["elapsed"].append(self._elapsed_since_last(at))
            self._current["pid"] = snapshot.pid
            self._last_poll = at
            result["current"] = self.current(at)
            return result

        # 窗口切换：结算上一整段时长（事件），增量只补上次采样到当前的部分
        start = self._current.get("start") or at
        segment_seconds = max(0.0, (at - start).total_seconds()) if isinstance(start, datetime) else 0.0
        result["changed"] = True
        result["event"] = {
            "ts": _iso(start) if isinstance(start, datetime) else _iso(at),
            "process": str(self._current.get("process") or ""),
            "title": str(self._current.get("title") or ""),
            "seconds": int(round(segment_seconds)),
        }
        result["elapsed"].append(self._elapsed_since_last(at))
        self._current = {
            "process": snapshot.process,
            "title": snapshot.title,
            "pid": snapshot.pid,
            "start": at,
        }
        self._last_poll = at
        result["current"] = self.current(at)
        return result

    def _elapsed_since_last(self, at: datetime) -> dict[str, Any]:
        """计算自上次采样以来的增量时长。"""
        last = self._last_poll or at
        seconds = max(0.0, (at - last).total_seconds())
        process = str(self._current.get("process") or "") if self._current else ""
        title = str(self._current.get("title") or "") if self._current else ""
        return {"process": process, "title": title, "seconds": seconds}

    def current(self, now: datetime | None = None) -> dict[str, Any] | None:
        """返回当前窗口与实时累计秒数；尚无窗口时返回 None。"""
        current = self._current
        if current is None:
            return None
        at = now or datetime.now()
        start = current.get("start") or at
        seconds = max(0.0, (at - start).total_seconds()) if isinstance(start, datetime) else 0.0
        return {
            "process": str(current.get("process") or ""),
            "title": str(current.get("title") or ""),
            "seconds": int(round(seconds)),
        }
