# -*- coding: utf-8 -*-
"""本地 OCR 引擎链（Windows 系统 OCR -> Tesseract CLI -> 不可用）。

识别结果只保存在本机内存，不写文件、不上传。Windows 系统 OCR 依赖
winsdk，仅在 Windows 可用；导入或调用失败时自动降级到下一个提供方，
失败原因写入 ``OCRResult.error`` 与状态 detail，便于诊断。
"""

import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from array import array
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("pc_sensor.preview.ocr")

# 单次识别文本上限（超出截断并标记）
OCR_MAX_CHARS = 4000
# Tesseract 语言与版面参数
TESSERACT_LANG = "chi_sim+eng"
TESSERACT_PSM = "6"
TESSERACT_TIMEOUT = 60.0
_WINDOWS_ONLY_DETAIL = "仅 Windows 支持系统 OCR"


@dataclass
class OCRResult:
    """一次 OCR 识别结果（字段名与预览契约一致）。"""

    text: str = ""
    engine: str = ""
    ms: int = 0
    lang: str = ""
    error: str = ""
    truncated: bool = False


def normalize_text(raw: str) -> str:
    """规范化 OCR 文本：统一换行、压缩行内空白、去除多余空行。"""
    if not raw:
        return ""
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for line in text.split("\n"):
        cleaned = re.sub(r"[ \t\f\v\u00a0]+", " ", line).strip()
        if not cleaned:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        lines.append(cleaned)
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def _finalize(text: str, engine: str, lang: str, started: float) -> OCRResult:
    """规范化并截断文本，生成最终结果。"""
    normalized = normalize_text(text)
    truncated = len(normalized) > OCR_MAX_CHARS
    if truncated:
        normalized = normalized[:OCR_MAX_CHARS]
    elapsed_ms = int(round((time.monotonic() - started) * 1000))
    return OCRResult(
        text=normalized,
        engine=engine,
        ms=elapsed_ms,
        lang=lang,
        truncated=truncated,
    )


def _apply_limits(result: OCRResult) -> None:
    """在链出口统一规范化并截断文本，保证契约不依赖提供方实现。"""
    normalized = normalize_text(result.text)
    if len(normalized) > OCR_MAX_CHARS:
        normalized = normalized[:OCR_MAX_CHARS]
        result.truncated = True
    result.text = normalized


class OcrProvider:
    """OCR 提供方接口（测试可注入同形状的假实现）。"""

    name = ""
    error = ""

    @property
    def available(self) -> bool:
        """当前提供方是否可用。"""
        return False

    def recognize(self, image_bytes: bytes) -> OCRResult:
        """识别一帧图像（JPEG 字节）；实现方不应向外抛异常。"""
        raise NotImplementedError


def _write_image_bytes(writer: Any, image_bytes: bytes) -> None:
    """把 JPEG 字节写入 winsdk 的 DataWriter。

    winsdk 的 ``write_bytes`` 形参是 ``Array[UInt8]``，重载不接受原生
    ``bytes``，Windows 上直接传 bytes 会 TypeError；因此优先用
    ``array("B")``，失败再退回 ``list``，两次都失败才让上层降级。
    """
    try:
        writer.write_bytes(array("B", image_bytes))
    except Exception as first_error:  # noqa: BLE001 - 兼容不同 winsdk 版本
        logger.warning("winsdk write_bytes(array) 失败，改用 list 重试: %s", first_error)
        writer.write_bytes(list(image_bytes))


class WindowsMediaOcr(OcrProvider):
    """Windows.Media.Ocr（winsdk）系统 OCR，按用户配置语言识别。"""

    name = "winsdk"

    def __init__(self) -> None:
        self.error = ""
        self._available = False
        self._lang = ""
        if sys.platform != "win32":
            self.error = _WINDOWS_ONLY_DETAIL
            return
        try:
            from winsdk.windows.media.ocr import OcrEngine
        except Exception as e:  # noqa: BLE001 - winsdk 缺失时降级到下一个提供方
            self.error = f"winsdk 导入失败: {e}"
            logger.warning("winsdk 导入失败，系统 OCR 不可用: %s", e)
            return
        try:
            engine = OcrEngine.try_create_from_user_profile_languages()
            if engine is None:
                self.error = "系统 OCR 语言包不可用（安装 Windows 语言包后重试）"
                return
            # recognizer_language 可能为 None，语言只用于展示，不应影响可用性
            language = getattr(engine, "recognizer_language", None)
            self._lang = str(getattr(language, "language_tag", "") or "")
        except Exception as e:  # noqa: BLE001 - 初始化失败时降级
            self.error = f"初始化系统 OCR 失败: {e}"
            logger.warning("初始化系统 OCR 失败: %s", e)
            return
        self._available = True

    @property
    def available(self) -> bool:
        """系统 OCR 是否可用。"""
        return self._available

    def recognize(self, image_bytes: bytes) -> OCRResult:
        """用 Windows 系统 OCR 识别 JPEG 图像。"""
        started = time.monotonic()
        try:
            text = asyncio.run(self._recognize_async(image_bytes))
        except Exception as e:  # noqa: BLE001 - 识别失败只返回原因，不抛出
            message = f"系统 OCR 识别失败: {e}"
            logger.warning("%s", message)
            elapsed_ms = int(round((time.monotonic() - started) * 1000))
            return OCRResult(
                engine=self.name,
                lang=self._lang,
                error=message,
                ms=elapsed_ms,
            )
        return _finalize(text, self.name, self._lang, started)

    async def _recognize_async(self, image_bytes: bytes) -> str:
        """把 JPEG 字节送进 Windows.Media.Ocr 并汇总各行文本。"""
        from winsdk.windows.graphics.imaging import BitmapDecoder
        from winsdk.windows.media.ocr import OcrEngine
        from winsdk.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError("系统 OCR 引擎不可用")
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream)
        _write_image_bytes(writer, image_bytes)
        await writer.store_async()
        stream.seek(0)
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        result = await engine.recognize_async(bitmap)
        lines = [str(getattr(line, "text", "") or "") for line in result.lines]
        return "\n".join(lines)


class TesseractCli(OcrProvider):
    """Tesseract 命令行 OCR（chi_sim+eng，psm 6）。"""

    name = "tesseract"

    def __init__(self) -> None:
        self.error = ""
        self._path = shutil.which("tesseract") or ""
        if not self._path:
            self.error = "未检测到 tesseract 命令"

    @property
    def available(self) -> bool:
        """是否找到 tesseract 可执行文件。"""
        return bool(self._path)

    def recognize(self, image_bytes: bytes) -> OCRResult:
        """把 JPEG 字节经 stdin 交给 tesseract，从 stdout 取文本。"""
        started = time.monotonic()
        if not self._path:
            return OCRResult(engine=self.name, error=self.error or "tesseract 不可用")
        command = [
            self._path,
            "stdin",
            "stdout",
            "-l",
            TESSERACT_LANG,
            "--psm",
            TESSERACT_PSM,
        ]
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            # 无控制台打包时避免弹出黑窗
            kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            completed = subprocess.run(
                command,
                input=image_bytes,
                capture_output=True,
                timeout=TESSERACT_TIMEOUT,
                **kwargs,
            )
        except Exception as e:  # noqa: BLE001 - 子进程失败只返回原因
            message = f"调用 tesseract 失败: {e}"
            logger.warning("%s", message)
            elapsed_ms = int(round((time.monotonic() - started) * 1000))
            return OCRResult(
                engine=self.name,
                lang=TESSERACT_LANG,
                error=message,
                ms=elapsed_ms,
            )
        if completed.returncode != 0:
            detail = (completed.stderr or b"").decode("utf-8", "replace").strip()
            message = f"tesseract 退出码 {completed.returncode}: {detail[:200] or '无错误输出'}"
            logger.warning("%s", message)
            elapsed_ms = int(round((time.monotonic() - started) * 1000))
            return OCRResult(
                engine=self.name,
                lang=TESSERACT_LANG,
                error=message,
                ms=elapsed_ms,
            )
        text = (completed.stdout or b"").decode("utf-8", "replace")
        return _finalize(text, self.name, TESSERACT_LANG, started)


class NullOcr(OcrProvider):
    """占位提供方：始终不可用，用于把原因暴露到状态里。"""

    name = ""

    def __init__(self) -> None:
        self.error = "未检测到本地 OCR 引擎"

    def recognize(self, image_bytes: bytes) -> OCRResult:
        """直接返回错误结果。"""
        return OCRResult(error=self.error)


class OCRChain:
    """按顺序选择第一个可用 OCR 提供方；失败时继续尝试下一个。"""

    def __init__(self, providers: list[OcrProvider] | None = None) -> None:
        if providers is None:
            providers = [WindowsMediaOcr(), TesseractCli(), NullOcr()]
        self._providers = list(providers)
        self._last_error = ""
        summary = ", ".join(
            f"{getattr(provider, 'name', '') or 'null'}"
            f"={'可用' if _provider_available(provider) else '不可用'}"
            for provider in self._providers
        )
        logger.info("本地 OCR 引擎链: %s", summary)

    @property
    def available(self) -> bool:
        """是否存在可用提供方。"""
        return self._selected() is not None

    @property
    def engine(self) -> str:
        """当前选中的提供方名。"""
        provider = self._selected()
        return str(getattr(provider, "name", "")) if provider is not None else ""

    def _selected(self) -> OcrProvider | None:
        """返回第一个可用提供方。"""
        for provider in self._providers:
            if _provider_available(provider):
                return provider
        return None

    def status(self) -> dict[str, Any]:
        """返回 OCR 能力快照（available / engine / detail）。"""
        selected = self._selected()
        if selected is None:
            reasons = [
                str(getattr(provider, "error", "") or "")
                for provider in self._providers
                if getattr(provider, "error", "")
            ]
            detail = "未检测到本地 OCR 引擎"
            if reasons:
                detail = f"{detail}：{'；'.join(reasons)}"
            return {"available": False, "engine": "", "detail": detail}
        detail = ""
        if self._last_error:
            detail = f"最近一次识别失败: {self._last_error}"
        return {
            "available": True,
            "engine": str(getattr(selected, "name", "") or ""),
            "detail": detail,
        }

    def recognize(self, image_bytes: bytes) -> OCRResult:
        """识别一帧图像；所有提供方都失败时返回带 error 的结果。"""
        last_error = ""
        for provider in self._providers:
            if not _provider_available(provider):
                continue
            try:
                result = provider.recognize(image_bytes)
            except Exception as e:  # noqa: BLE001 - 单个提供方异常继续降级
                last_error = f"{getattr(provider, 'name', '') or 'unknown'}: {e}"
                logger.warning("OCR 提供方异常: %s", last_error)
                continue
            if not result.error:
                self._last_error = ""
                _apply_limits(result)
                return result
            last_error = result.error
            logger.warning(
                "OCR 提供方 %s 失败，尝试下一个: %s",
                getattr(provider, "name", ""),
                result.error,
            )
        self._last_error = last_error or "未检测到本地 OCR 引擎"
        selected = self._selected()
        return OCRResult(
            engine=str(getattr(selected, "name", "")) if selected is not None else "",
            error=self._last_error,
        )


def _provider_available(provider: OcrProvider) -> bool:
    """安全读取提供方 available（异常视为不可用）。"""
    try:
        return bool(provider.available)
    except Exception:  # noqa: BLE001 - 状态读取失败不影响降级
        return False
