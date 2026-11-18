# -*- coding: utf-8 -*-
"""剪贴板文本读取（本地数据预览，仅内存）。

Windows 走 ctypes 原生剪贴板 API，Linux 走 xclip / wl-paste / xsel，
macOS 走 pbpaste；其他平台不可用。读取结果只保存在内存，不落盘、不上传。
"""

import ctypes
import hashlib
import logging
import os
import shutil
import subprocess
import sys
from typing import Any, Callable

logger = logging.getLogger("pc_sensor.preview.clipboard")

# 单条剪贴板文本上限（超出截断并标记）
CLIPBOARD_MAX_CHARS = 2000
# 读取子进程超时（秒）
CLIPBOARD_TIMEOUT = 3.0
# Windows 剪贴板文本格式
CF_UNICODETEXT = 13


class ClipboardReader:
    """剪贴板读取器：按文本 sha1 去重，空文本忽略，超长截断。"""

    def __init__(self, read_text: Callable[[], str | None] | None = None) -> None:
        self._backend = ""
        self._detail = ""
        self._available = False
        self._last_hash = ""
        self._read_text: Callable[[], str | None] | None = None
        self._user32: Any = None
        self._kernel32: Any = None
        if read_text is not None:
            # 注入假读取器（测试用），不触碰真实剪贴板
            self._read_text = read_text
            self._backend = "custom"
            self._available = True
            return
        if sys.platform == "win32":
            self._init_windows()
        elif sys.platform.startswith("linux"):
            self._init_linux()
        elif sys.platform == "darwin":
            self._init_darwin()
        else:
            self._detail = "当前平台不支持剪贴板读取"

    def _init_windows(self) -> None:
        """初始化 Windows 原生剪贴板 API；失败时如实标记不可用。"""
        try:
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            user32.OpenClipboard.argtypes = [wintypes.HWND]
            user32.OpenClipboard.restype = wintypes.BOOL
            user32.GetClipboardData.argtypes = [wintypes.UINT]
            user32.GetClipboardData.restype = wintypes.HANDLE
            user32.CloseClipboard.argtypes = []
            user32.CloseClipboard.restype = wintypes.BOOL
            kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalLock.restype = wintypes.LPVOID
            kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalUnlock.restype = wintypes.BOOL
        except Exception as e:  # noqa: BLE001 - 初始化失败降级为不可用
            self._detail = f"初始化 Windows 剪贴板 API 失败: {e}"
            logger.warning("%s", self._detail)
            return
        self._user32 = user32
        self._kernel32 = kernel32
        self._read_text = self._read_windows
        self._backend = "win32"
        self._available = True

    def _read_windows(self) -> str | None:
        """读取 CF_UNICODETEXT 剪贴板文本。"""
        user32 = self._user32
        kernel32 = self._kernel32
        if user32 is None or kernel32 is None:
            return None
        if not user32.OpenClipboard(None):
            return None
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return None
            try:
                return str(ctypes.wstring_at(pointer))
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def _init_linux(self) -> None:
        """选择 Linux 剪贴板命令（xclip -> wl-paste -> xsel）。"""
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            self._detail = "当前会话没有图形显示（DISPLAY / WAYLAND_DISPLAY 未设置）"
            return
        xclip = shutil.which("xclip")
        if xclip:
            self._read_text = lambda: self._run(
                [xclip, "-selection", "clipboard", "-o"]
            )
            self._backend = "xclip"
            self._available = True
            return
        wl_paste = shutil.which("wl-paste")
        if wl_paste:
            self._read_text = lambda: self._run([wl_paste, "-n"])
            self._backend = "wl-paste"
            self._available = True
            return
        xsel = shutil.which("xsel")
        if xsel:
            self._read_text = lambda: self._run(
                [xsel, "--clipboard", "--output"]
            )
            self._backend = "xsel"
            self._available = True
            return
        self._detail = "未检测到 xclip / wl-paste / xsel"

    def _init_darwin(self) -> None:
        """选择 macOS pbpaste。"""
        pbpaste = shutil.which("pbpaste")
        if pbpaste:
            self._read_text = lambda: self._run([pbpaste])
            self._backend = "pbpaste"
            self._available = True
            return
        self._detail = "未检测到 pbpaste"

    def _run(self, command: list[str]) -> str:
        """执行本地剪贴板命令并返回 stdout（失败返回空串）。"""
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=CLIPBOARD_TIMEOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if completed.returncode != 0:
            logger.debug(
                "读取剪贴板命令退出码 %s: %s",
                completed.returncode,
                (completed.stderr or "").strip(),
            )
            return ""
        return completed.stdout or ""

    @property
    def available(self) -> bool:
        """是否有可用的剪贴板读取后端。"""
        return self._available

    @property
    def backend(self) -> str:
        """当前剪贴板后端名。"""
        return self._backend

    @property
    def detail(self) -> str:
        """不可用原因；可用时为空串。"""
        return self._detail

    def poll(self) -> dict[str, Any] | None:
        """读取一次剪贴板；无新文本时返回 None。

        返回 ``{"text", "chars", "truncated"}``，文本已按上限截断。
        """
        if not self._available or self._read_text is None:
            return None
        try:
            raw = self._read_text()
        except Exception as e:  # noqa: BLE001 - 读取失败不中断预览循环
            message = f"读取剪贴板失败: {e}"
            self._detail = message
            logger.warning("%s", message)
            return None
        if not raw:
            return None
        text = str(raw)
        if not text.strip():
            return None
        digest = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()
        if digest == self._last_hash:
            return None
        self._last_hash = digest
        truncated = len(text) > CLIPBOARD_MAX_CHARS
        if truncated:
            text = text[:CLIPBOARD_MAX_CHARS]
        return {"text": text, "chars": len(text), "truncated": truncated}
