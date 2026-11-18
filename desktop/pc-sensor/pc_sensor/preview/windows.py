# -*- coding: utf-8 -*-
"""Windows 顶层窗口枚举（本地数据预览，仅内存）。

``preview.windows`` 的底层实现：用 ctypes 调 ``user32`` 的 ``EnumWindows`` /
``GetWindowTextW`` / ``GetWindowTextLengthW`` / ``GetWindowThreadProcessId`` /
``IsWindowVisible`` 列出**可见且有标题**的顶层窗口，再用 ``kernel32`` 的
``OpenProcess`` + ``QueryFullProcessImageNameW`` 取进程名（只取文件名，不带路径）。

硬约束（与预览契约一致）：

- 顶层不 import ``uiautomation`` / ``comtypes``，也不得在非 Windows 上碰
  ``ctypes.windll``（Linux 上该属性不存在，调用会直接崩进程）；
- 非 Windows 平台直接返回不可用 + 中文原因，不抛异常；
- 任何内部异常都转成 ``available=False`` 的中文原因，绝不向调用方抛出；
- 只读窗口句柄 / 标题 / 进程名 / 进程号，不读窗口内容、不写磁盘、不联网。

返回结构见 ``README.md`` 的 ``preview.windows``：``{"available", "detail",
"windows": [{"hwnd", "title", "process", "pid"}]}``，按「进程名 + 标题」去重。
"""

# 类里有个名为 list 的方法，注解必须延迟求值（否则 dict/list 标注会被同名方法遮蔽）
from __future__ import annotations

import ctypes
import logging
import os
import sys
from ctypes import wintypes
from typing import Any

logger = logging.getLogger("pc_sensor.preview.windows")

# 非 Windows 平台的可用性原因（契约要求是人能看懂的中文）
WINDOWS_ONLY_DETAIL = "窗口枚举仅 Windows 支持"
# 枚举失败时的中文原因前缀
WINDOWS_FAIL_DETAIL = "枚举窗口失败"
# 返回条数默认与上限（与 preview.windows 的 limit 契约一致）
WINDOWS_LIMIT_DEFAULT = 20
WINDOWS_LIMIT_MAX = 50
# 单个窗口标题 / 进程名的保留字符数（防止异常窗口撑爆 16 MiB 协议行）
WINDOW_TITLE_MAX_CHARS = 200
WINDOW_PROCESS_MAX_CHARS = 120
# OpenProcess 的最小权限：只查进程信息（PROCESS_QUERY_LIMITED_INFORMATION）
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
# 取进程全路径的缓冲区长度（UTF-16 字符数，足够容纳长路径）
PROCESS_PATH_BUFFER_CHARS = 1024


def _clamp_limit(limit: Any, default: int = WINDOWS_LIMIT_DEFAULT) -> int:
    """把 limit 夹紧到 1..WINDOWS_LIMIT_MAX；非法值用默认值。"""
    try:
        number = int(limit)
    except (TypeError, ValueError):
        return default
    return max(1, min(WINDOWS_LIMIT_MAX, number))


def _dedupe(windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按「进程名（不区分大小写）+ 标题」去重，保留首次出现的顺序。"""
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, Any]] = []
    for item in windows:
        key = (
            str(item.get("process") or "").strip().lower(),
            str(item.get("title") or "").strip(),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


class WindowEnumerator:
    """可见顶层窗口枚举器（Windows 专用，非 Windows 直接不可用）。"""

    def __init__(self, platform: str | None = None) -> None:
        """创建枚举器；``platform`` 可注入（测试用，缺省取 ``sys.platform``）。"""
        self._platform = str(sys.platform if platform is None else platform)

    # ---- 可用性 ----

    @property
    def available(self) -> bool:
        """当前平台是否支持窗口枚举。"""
        return self._platform.lower().startswith("win")

    @property
    def detail(self) -> str:
        """不可用时的中文原因；可用时为空串。"""
        return "" if self.available else WINDOWS_ONLY_DETAIL

    # ---- 对外接口 ----

    def list(self, limit: int = WINDOWS_LIMIT_DEFAULT) -> dict[str, Any]:
        """枚举可见且有标题的顶层窗口；失败返回不可用原因与空数组。"""
        count = _clamp_limit(limit)
        if not self.available:
            return {"available": False, "detail": WINDOWS_ONLY_DETAIL, "windows": []}
        try:
            items = self._enumerate()
        except Exception as e:  # noqa: BLE001 - 枚举失败只降级为不可用，不抛给调用方
            logger.warning("枚举顶层窗口失败: %s", e)
            return {
                "available": False,
                "detail": f"{WINDOWS_FAIL_DETAIL}: {e}",
                "windows": [],
            }
        if not isinstance(items, list):
            return {"available": False, "detail": WINDOWS_FAIL_DETAIL, "windows": []}
        return {"available": True, "detail": "", "windows": _dedupe(items)[:count]}

    # ---- Windows 实现 ----

    def _enumerate(self) -> list[dict[str, Any]]:
        """调用 user32 枚举窗口；只在 Windows 上执行，测试可覆盖。"""
        # ctypes.windll 只在 Windows 上存在，非 Windows 已在 list() 里拦掉
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self._declare_signatures(user32, kernel32, callback_type)
        results: list[dict[str, Any]] = []

        def _collect(hwnd: Any, _lparam: Any) -> bool:
            try:
                entry = self._describe(user32, kernel32, hwnd)
            except Exception as e:  # noqa: BLE001 - 单个窗口失败不影响整体枚举
                logger.debug("跳过窗口 %s: %s", hwnd, e)
                return True
            if entry is not None:
                results.append(entry)
            return True

        user32.EnumWindows(callback_type(_collect), 0)
        return results

    @staticmethod
    def _declare_signatures(user32: Any, kernel32: Any, callback_type: Any) -> None:
        """声明 ctypes 原型（否则 64 位句柄会被按 32 位 int 截断）。"""
        user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

    def _describe(
        self,
        user32: Any,
        kernel32: Any,
        hwnd: Any,
    ) -> dict[str, Any] | None:
        """把单个窗口压成契约条目；不可见或没有标题时返回 None。"""
        handle = int(hwnd or 0)
        if handle <= 0:
            return None
        if not user32.IsWindowVisible(handle):
            return None
        length = int(user32.GetWindowTextLengthW(handle) or 0)
        if length <= 0:
            return None
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(handle, buffer, length + 1)
        title = str(buffer.value or "").strip()
        if not title:
            return None
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        process_id = int(pid.value or 0)
        process = self._process_name(kernel32, process_id)
        return {
            "hwnd": handle,
            "title": title[:WINDOW_TITLE_MAX_CHARS],
            "process": process[:WINDOW_PROCESS_MAX_CHARS],
            "pid": process_id,
        }

    @staticmethod
    def _process_name(kernel32: Any, pid: int) -> str:
        """取进程可执行文件名（只取 basename）；取不到返回空串。"""
        if pid <= 0:
            return ""
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(PROCESS_PATH_BUFFER_CHARS)
            buffer = ctypes.create_unicode_buffer(PROCESS_PATH_BUFFER_CHARS)
            if not kernel32.QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(size)
            ):
                return ""
            return os.path.basename(str(buffer.value or ""))
        finally:
            kernel32.CloseHandle(handle)
