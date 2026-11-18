# -*- coding: utf-8 -*-
"""本地 OCR 多引擎（用户可切换）：Windows 系统 OCR / RapidOCR / Tesseract。

引擎按名字注册，``OCRChain`` 按用户选择分派：``auto`` 依次降级（winsdk ->
rapidocr -> tesseract），具体引擎只跑自己、失败不回退（用户选了 A 就必须是 A）。
识别只在本机内存完成，不写文件、不上传；失败原因一律是可直接展示的中文短句。
"""

import asyncio
import importlib
import importlib.util
import io
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import time
from array import array
from dataclasses import dataclass
from typing import Any

from PIL import Image

logger = logging.getLogger("pc_sensor.preview.ocr")

# 单次识别文本上限（超出截断并标记）
OCR_MAX_CHARS = 4000
# Tesseract：默认语言、版面分析（psm 3 = 全自动分页，实测优于 psm 6）、超时
TESSERACT_LANG = "chi_sim+eng"
TESSERACT_PSM = "3"
TESSERACT_TIMEOUT = 60.0
# 默认识别前放大倍率（scale=0 时生效）：tesseract 灰度 + 2 倍实测准确率明显提升
TESSERACT_SCALE = 2.0
TESSERACT_PATH_ENV = "PC_SENSOR_TESSERACT"
WINSDK_SCALE = 1.0
RAPIDOCR_SCALE = 1.0
# RapidOCR：模块名、pip 包名、置信度阈值
RAPIDOCR_MODULE = "rapidocr_onnxruntime"
RAPIDOCR_PIP = "rapidocr-onnxruntime"
RAPIDOCR_MIN_SCORE = 0.5
# 放大后允许的最大像素数（超过则自动降倍率，避免内存爆掉）
MAX_SCALED_PIXELS = 12_000_000

_WINDOWS_ONLY_DETAIL = "仅 Windows 支持系统 OCR"
_IMAGE_PARSE_DETAIL = "无法解析图像数据（需要 JPEG/PNG 字节或 PIL 图像）"
_OCR_OFF_DETAIL = "OCR 已关闭"
_NO_ENGINE_DETAIL = "未检测到本地 OCR 引擎"

_IS_WINDOWS = os.name == "nt"
_RESAMPLE = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)


@dataclass
class OCRResult:
    """一次 OCR 识别结果（字段名与预览契约一致）。"""

    text: str = ""
    engine: str = ""
    ms: int = 0
    lang: str = ""
    error: str = ""
    truncated: bool = False


# ---------------------------------------------------------------- 文本规范化


def normalize_text(raw: str) -> str:
    """规范化 OCR 文本：统一换行、压缩行内空白（含全角空格）、去除多余空行。"""
    if not raw:
        return ""
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for line in text.split("\n"):
        cleaned = re.sub(r"[ \t\f\v\u00a0\u3000]+", " ", line).strip()
        if not cleaned:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        lines.append(cleaned)
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def _module_available(name: str) -> bool:
    """判断模块能否导入，但**不真正导入**（避免启动时加载重依赖）。

    优先看 ``sys.modules``（测试注入的假模块也算可用），否则用
    ``importlib.util.find_spec`` 做纯路径查找：不会执行包内代码，因此
    onnxruntime / opencv 这类重依赖不会在引擎启动时为「可能用不到」的
    引擎付启动时间与常驻内存。真正的导入与模型加载推迟到首次识别。
    """
    if sys.modules.get(name) is not None:
        return True
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001 - 查找失败按未安装处理
        return False


def _elapsed_ms(started: float) -> int:
    """把单调时钟起点换算为耗时毫秒。"""
    return int(round((time.monotonic() - started) * 1000))


def _finalize(text: str, engine: str, lang: str, started: float) -> OCRResult:
    """规范化并截断文本，生成最终结果。"""
    normalized = normalize_text(text)
    truncated = len(normalized) > OCR_MAX_CHARS
    if truncated:
        normalized = normalized[:OCR_MAX_CHARS]
    return OCRResult(
        text=normalized,
        engine=engine,
        ms=_elapsed_ms(started),
        lang=lang,
        truncated=truncated,
    )


def _error_result(engine: str, message: str, started: float, lang: str = "") -> OCRResult:
    """构造带中文原因的失败结果（提供方不得向外抛异常）。"""
    return OCRResult(engine=engine, lang=lang, error=message, ms=_elapsed_ms(started))


def _apply_limits(result: OCRResult) -> None:
    """在链出口统一规范化并截断文本，保证契约不依赖提供方实现。"""
    normalized = normalize_text(result.text)
    if len(normalized) > OCR_MAX_CHARS:
        normalized = normalized[:OCR_MAX_CHARS]
        result.truncated = True
    result.text = normalized


# ---------------------------------------------------------------- 图像准备


def to_pil_image(image: Any) -> Any:
    """把 bytes（JPEG/PNG）或 PIL 图归一化为 ``PIL.Image.Image``。

    无法解析时返回 ``None``（调用方据此给出中文错误，不抛异常）。传入的
    ``bytes`` 可能是 JPEG 或 PNG，这里不假设格式，一律交给 Pillow 解码。
    """
    if image is None:
        return None
    if isinstance(image, Image.Image):
        return image
    if isinstance(image, (bytes, bytearray, memoryview)):
        try:
            with Image.open(io.BytesIO(bytes(image))) as opened:
                opened.load()
                return opened.copy()
        except Exception as e:  # noqa: BLE001 - 非法数据只记录，不抛给调用方
            logger.debug("OCR 图像解码失败: %s", e)
            return None
    return None


def _encode_png(pil: Any) -> bytes:
    """用 Pillow 把 PIL 图编码为 PNG 字节（不经过 JPEG 二次压缩）。"""
    image = pil
    if image.mode not in ("1", "L", "LA", "P", "RGB", "RGBA"):
        image = image.convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _resolve_scale(scale: float, default: float) -> float:
    """把入参 scale 归一化：<=0 或非法值取引擎默认倍率。"""
    try:
        value = float(scale or 0.0)
    except (TypeError, ValueError):
        return float(default)
    if value > 0:
        return value
    return float(default)


def prepare_image(pil: Any, scale: float) -> Any:
    """OCR 前预处理：``scale<=0`` 原样返回，否则灰度化 + Lanczos 放大。

    放大后总像素超过 ``MAX_SCALED_PIXELS`` 时自动下调有效倍率（必要时低于 1），
    避免超大截图放大后内存爆掉。只在内存中处理，不写盘。
    """
    if pil is None:
        return None
    try:
        value = float(scale or 0.0)
    except (TypeError, ValueError):
        return pil
    if not math.isfinite(value) or value <= 0:
        return pil
    width, height = pil.size
    if width <= 0 or height <= 0:
        return pil
    effective = value
    pixels = float(width) * float(height)
    if pixels * effective * effective > MAX_SCALED_PIXELS:
        effective = (MAX_SCALED_PIXELS / pixels) ** 0.5
    new_width = max(1, int(round(width * effective)))
    new_height = max(1, int(round(height * effective)))
    gray = pil.convert("L")
    if (new_width, new_height) == (width, height):
        return gray
    return gray.resize((new_width, new_height), _RESAMPLE)


# ---------------------------------------------------------------- 子进程工具


def _creation_flags() -> int:
    """Windows 打包后无控制台，返回 CREATE_NO_WINDOW 避免弹黑窗。"""
    if not _IS_WINDOWS:
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)


def _no_window_kwargs() -> dict[str, Any]:
    """给 ``subprocess.run`` 用的「无控制台窗口」参数（非 Windows 为空）。"""
    flags = _creation_flags()
    return {"creationflags": flags} if flags else {}


def _language_tag(engine: Any) -> str:
    """读取 winsdk 识别引擎的语言 tag（可能不存在，缺失时返回空串）。"""
    try:
        language = getattr(engine, "recognizer_language", None)
        return str(getattr(language, "language_tag", "") or "")
    except Exception:  # noqa: BLE001 - 语言只用于展示，读不到不算失败
        return ""


def _write_image_bytes(writer: Any, image_bytes: bytes) -> None:
    """把图像字节写入 winsdk 的 DataWriter。

    winsdk 的 ``write_bytes`` 形参是 ``Array[UInt8]``，重载不接受原生
    ``bytes``，Windows 上直接传 bytes 会 TypeError；因此优先用
    ``array("B")``，失败再退回 ``list``，两次都失败才让上层降级。
    """
    try:
        writer.write_bytes(array("B", image_bytes))
    except Exception as first_error:  # noqa: BLE001 - 兼容不同 winsdk 版本
        logger.warning("winsdk write_bytes(array) 失败，改用 list 重试: %s", first_error)
        writer.write_bytes(list(image_bytes))


# ---------------------------------------------------------------- 提供方接口


class OcrProvider:
    """OCR 提供方接口（测试可注入同形状的假实现）。"""

    name = ""
    label = ""
    error = ""

    def status(self) -> dict[str, Any]:
        """返回 ``{"available", "detail", "lang"}``；读状态不应抛异常。"""
        return {"available": False, "detail": "", "lang": ""}

    def recognize(self, image: Any, *, lang: str = "", scale: float = 0.0) -> OCRResult:
        """识别一帧图像；``image`` 可以是 JPEG/PNG 字节或 PIL 图像。"""
        raise NotImplementedError


class WinsdkOcr(OcrProvider):
    """Windows.Media.Ocr（winsdk）系统 OCR，按系统语言或指定语言识别。"""

    name = "winsdk"
    label = "Windows 系统 OCR"
    default_scale = WINSDK_SCALE

    def __init__(self) -> None:
        self.error = ""
        self._available = False
        self._lang = ""
        if sys.platform != "win32":
            self.error = _WINDOWS_ONLY_DETAIL
            return
        try:
            from winsdk.windows.media.ocr import OcrEngine
        except Exception as e:  # noqa: BLE001 - winsdk 缺失时标记不可用
            self.error = f"winsdk 导入失败: {e}"
            logger.warning("winsdk 导入失败，系统 OCR 不可用: %s", e)
            return
        try:
            engine = OcrEngine.try_create_from_user_profile_languages()
            if engine is None:
                self.error = "系统 OCR 语言包不可用（安装 Windows 语言包后重试）"
                return
            # recognizer_language 可能为 None，语言只用于展示，不应影响可用性
            self._lang = _language_tag(engine)
        except Exception as e:  # noqa: BLE001 - 初始化失败时标记不可用
            self.error = f"初始化系统 OCR 失败: {e}"
            logger.warning("初始化系统 OCR 失败: %s", e)
            return
        self._available = True

    @property
    def available(self) -> bool:
        """系统 OCR 是否可用。"""
        return self._available

    def status(self) -> dict[str, Any]:
        """返回系统 OCR 可用性与实际语言 tag。"""
        return {"available": self._available, "detail": self.error, "lang": self._lang}

    def recognize(self, image: Any, *, lang: str = "", scale: float = 0.0) -> OCRResult:
        """识别图像（字节或 PIL 图）；PIL 图统一编码成 PNG 送入。"""
        started = time.monotonic()
        target_lang = str(lang or "").strip()
        if not self._available:
            return _error_result(
                self.name,
                self.error or _WINDOWS_ONLY_DETAIL,
                started,
                target_lang or self._lang,
            )
        pil = to_pil_image(image)
        if pil is None:
            return _error_result(
                self.name,
                f"系统 OCR {_IMAGE_PARSE_DETAIL}",
                started,
                target_lang or self._lang,
            )
        try:
            payload = _encode_png(prepare_image(pil, _resolve_scale(scale, self.default_scale)))
        except Exception as e:  # noqa: BLE001 - 编码失败只返回原因
            return _error_result(
                self.name, f"系统 OCR 编码图像失败: {e}", started, target_lang or self._lang
            )
        try:
            text = asyncio.run(self._recognize_async(payload, target_lang))
        except Exception as e:  # noqa: BLE001 - 识别失败只返回原因，不抛出
            message = f"系统 OCR 识别失败: {e}"
            logger.warning("%s", message)
            return _error_result(self.name, message, started, target_lang or self._lang)
        return _finalize(text, self.name, self._lang, started)

    def _engine_for_lang(self, lang: str) -> Any:
        """按指定语言创建识别引擎；语言 API 缺失或失败时退回系统默认语言。"""
        from winsdk.windows.media.ocr import OcrEngine

        target = str(lang or "").strip()
        if target:
            try:
                from winsdk.windows.globalization import Language
            except Exception as e:  # noqa: BLE001 - 语言 API 缺失时忽略指定语言
                logger.debug("winsdk Language 导入失败，回退默认语言: %s", e)
                Language = None  # type: ignore[assignment]
            if Language is not None:
                try:
                    engine = OcrEngine.try_create_from_language(Language(target))
                except Exception as e:  # noqa: BLE001 - 指定语言失败回退默认
                    logger.warning("按语言 %s 创建系统 OCR 失败，回退默认语言: %s", target, e)
                    engine = None
                if engine is not None:
                    return engine
        return OcrEngine.try_create_from_user_profile_languages()

    async def _recognize_async(self, image_bytes: bytes, lang: str = "") -> str:
        """把 PNG 字节送进 Windows.Media.Ocr 并汇总各行文本。"""
        from winsdk.windows.graphics.imaging import BitmapDecoder
        from winsdk.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

        engine = self._engine_for_lang(lang)
        if engine is None:
            raise RuntimeError("系统 OCR 引擎不可用")
        # 记录实际生效的语言（指定语言可能被回退成系统默认语言）
        actual_lang = _language_tag(engine)
        if actual_lang:
            self._lang = actual_lang
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream)
        _write_image_bytes(writer, image_bytes)
        await writer.store_async()
        stream.seek(0)
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        result = await engine.recognize_async(bitmap)
        lines = [str(getattr(line, "text", "") or "") for line in getattr(result, "lines", [])]
        return "\n".join(lines)


# 兼容旧名（历史导入路径）
WindowsMediaOcr = WinsdkOcr


class TesseractCli(OcrProvider):
    """Tesseract 命令行 OCR（默认 chi_sim+eng、psm 3、灰度 + 2 倍放大）。"""

    name = "tesseract"
    label = "Tesseract"
    default_scale = TESSERACT_SCALE

    def __init__(self, path: str = "") -> None:
        self.error = ""
        self._lang = TESSERACT_LANG
        explicit = str(path or os.environ.get(TESSERACT_PATH_ENV, "") or "").strip()
        resolved = shutil.which(explicit) if explicit else ""
        if explicit and not resolved:
            # 显式指定路径优先：配错了就明确报错，不偷偷换成系统命令
            self._path = ""
            self.error = f"{TESSERACT_PATH_ENV} 指定的 tesseract 不可用: {explicit}"
            logger.warning("%s", self.error)
            return
        if not resolved:
            resolved = shutil.which("tesseract") or ""
        self._path = resolved
        if not resolved:
            self.error = "未检测到 tesseract 命令"

    @property
    def available(self) -> bool:
        """是否找到 tesseract 可执行文件。"""
        return bool(self._path)

    def status(self) -> dict[str, Any]:
        """返回 tesseract 可用性与默认语言。"""
        return {"available": bool(self._path), "detail": self.error, "lang": self._lang}

    def recognize(self, image: Any, *, lang: str = "", scale: float = 0.0) -> OCRResult:
        """把 PNG 字节经 stdin 交给 tesseract，从 stdout 取文本。"""
        started = time.monotonic()
        used_lang = str(lang or "").strip() or TESSERACT_LANG
        if not self._path:
            return _error_result(
                self.name, self.error or "未检测到 tesseract 命令", started, used_lang
            )
        pil = to_pil_image(image)
        if pil is None:
            return _error_result(
                self.name, f"tesseract {_IMAGE_PARSE_DETAIL}", started, used_lang
            )
        try:
            payload = _encode_png(prepare_image(pil, _resolve_scale(scale, self.default_scale)))
        except Exception as e:  # noqa: BLE001 - 预处理失败只返回原因
            return _error_result(self.name, f"tesseract 预处理图像失败: {e}", started, used_lang)
        command = [
            self._path,
            "stdin",
            "stdout",
            "-l",
            used_lang,
            "--psm",
            TESSERACT_PSM,
        ]
        try:
            completed = subprocess.run(
                command,
                input=payload,
                capture_output=True,
                timeout=TESSERACT_TIMEOUT,
                **_no_window_kwargs(),
            )
        except subprocess.TimeoutExpired:
            message = f"tesseract 超时（超过 {int(TESSERACT_TIMEOUT)} 秒）"
            logger.warning("%s", message)
            return _error_result(self.name, message, started, used_lang)
        except Exception as e:  # noqa: BLE001 - 子进程失败只返回原因
            message = f"调用 tesseract 失败: {e}"
            logger.warning("%s", message)
            return _error_result(self.name, message, started, used_lang)
        if completed.returncode != 0:
            detail = (completed.stderr or b"").decode("utf-8", "replace").strip()
            message = f"tesseract 退出码 {completed.returncode}: {detail[:200] or '无错误输出'}"
            logger.warning("%s", message)
            return _error_result(self.name, message, started, used_lang)
        text = (completed.stdout or b"").decode("utf-8", "replace")
        return _finalize(text, self.name, used_lang, started)


def _join_rapidocr_lines(output: Any) -> str:
    """把 RapidOCR 的 ``[[box, text, score], ...]`` 按顺序拼成多行文本。"""
    items = output
    if isinstance(output, tuple):
        items = output[0] if output else None
    if items is None:
        return ""
    try:
        if len(items) == 0:
            return ""
    except TypeError:
        return ""
    lines: list[str] = []
    for item in items:
        try:
            text = str(item[1] or "")
            score = float(item[2])
        except (IndexError, TypeError, ValueError):
            continue
        if not text or score < RAPIDOCR_MIN_SCORE:
            continue
        lines.append(text)
    return "\n".join(lines)


class RapidOcr(OcrProvider):
    """RapidOCR（离线 PP-OCR / onnxruntime）：懒加载、实例复用。

    第三方库（onnxruntime / opencv）可能直接往 stdout 打印，而采集引擎的
    stdout 是 stdio JSON-RPC 协议行专用；导入、建实例与推理三段都临时把
    ``sys.stdout`` 指向 stderr（协议写线程持有启动时捕获的二进制流，不受影响）。
    """

    name = "rapidocr"
    label = "RapidOCR（离线 PP-OCR，更准但更慢）"
    default_scale = RAPIDOCR_SCALE

    def __init__(self) -> None:
        self.error = ""
        self._lang = ""
        self._engine: Any = None
        # 只做路径探测：不导入 onnxruntime / opencv（启动时间与常驻内存都省下来）
        self._available = _module_available(RAPIDOCR_MODULE)
        if not self._available:
            self.error = f"未安装 {RAPIDOCR_MODULE}（pip 包名为 {RAPIDOCR_PIP}）"

    @property
    def available(self) -> bool:
        """rapidocr 依赖是否已安装（模型加载推迟到首次识别）。"""
        return self._available

    def status(self) -> dict[str, Any]:
        """返回 rapidocr 可用性；模型加载失败的原因写在这里。"""
        return {"available": self._available, "detail": self.error, "lang": self._lang}

    def _ensure_engine(self) -> str:
        """懒加载识别引擎；失败时永久标记不可用并返回中文原因。"""
        if self._engine is not None:
            return ""
        original_stdout = sys.stdout
        try:
            if sys.stderr is not None:
                sys.stdout = sys.stderr
            try:
                from rapidocr_onnxruntime import RapidOCR
            except Exception as e:  # noqa: BLE001 - 导入失败只返回原因
                self._available = False
                self.error = f"rapidocr 导入失败: {e}"
                logger.warning("%s", self.error)
                return self.error
            try:
                self._engine = RapidOCR()
            except Exception as e:  # noqa: BLE001 - 模型加载失败只返回原因
                self._available = False
                self.error = f"rapidocr 初始化失败: {e}"
                logger.warning("%s", self.error)
                return self.error
        finally:
            sys.stdout = original_stdout
        return ""

    def recognize(self, image: Any, *, lang: str = "", scale: float = 0.0) -> OCRResult:
        """识别图像；结果按 score >= 0.5 过滤后按返回顺序换行拼接。"""
        started = time.monotonic()
        used_lang = str(lang or "").strip()
        if not self._available:
            return _error_result(
                self.name,
                self.error or f"未安装 {RAPIDOCR_MODULE}（pip 包名为 {RAPIDOCR_PIP}）",
                started,
                used_lang,
            )
        load_error = self._ensure_engine()
        if load_error:
            return _error_result(self.name, load_error, started, used_lang)
        pil = to_pil_image(image)
        if pil is None:
            return _error_result(self.name, f"rapidocr {_IMAGE_PARSE_DETAIL}", started, used_lang)
        prepared = prepare_image(pil, _resolve_scale(scale, self.default_scale))
        try:
            import numpy
        except Exception as e:  # noqa: BLE001 - numpy 缺失只返回原因
            return _error_result(self.name, f"rapidocr 缺少 numpy: {e}", started, used_lang)
        try:
            # 不依赖 cv2：直接把 RGB 像素交给 numpy
            array_image = numpy.array(prepared.convert("RGB"))
        except Exception as e:  # noqa: BLE001 - 转换失败只返回原因
            return _error_result(self.name, f"rapidocr 图像转换失败: {e}", started, used_lang)
        original_stdout = sys.stdout
        try:
            if sys.stderr is not None:
                sys.stdout = sys.stderr
            output = self._engine(array_image)
        except Exception as e:  # noqa: BLE001 - 识别失败只返回原因
            message = f"rapidocr 识别失败: {e}"
            logger.warning("%s", message)
            return _error_result(self.name, message, started, used_lang)
        finally:
            sys.stdout = original_stdout
        return _finalize(_join_rapidocr_lines(output), self.name, used_lang, started)


class NullOcr(OcrProvider):
    """占位提供方：始终不可用，用于把原因暴露到状态里。"""

    name = ""

    def __init__(self) -> None:
        self.error = _NO_ENGINE_DETAIL

    def status(self) -> dict[str, Any]:
        """返回占位原因。"""
        return {"available": False, "detail": self.error, "lang": ""}

    def recognize(self, image: Any, *, lang: str = "", scale: float = 0.0) -> OCRResult:
        """直接返回错误结果。"""
        return OCRResult(engine=self.name, error=self.error)


class OffOcr(OcrProvider):
    """OCR 关闭：``selected="off"`` 时使用，识别一律返回「OCR 已关闭」。"""

    name = "off"
    label = "关闭 OCR"

    def __init__(self) -> None:
        self.error = _OCR_OFF_DETAIL

    def status(self) -> dict[str, Any]:
        """关闭状态下永远不可用。"""
        return {"available": False, "detail": self.error, "lang": ""}

    def recognize(self, image: Any, *, lang: str = "", scale: float = 0.0) -> OCRResult:
        """直接返回「OCR 已关闭」。"""
        return OCRResult(engine=self.name, error=self.error)


# ---------------------------------------------------------------- 引擎链

ENGINE_IDS = ("auto", "winsdk", "tesseract", "rapidocr", "off")
ENGINE_LABELS = {
    "auto": "自动（优先系统 OCR）",
    "winsdk": "Windows 系统 OCR",
    "tesseract": "Tesseract",
    "rapidocr": "RapidOCR（离线 PP-OCR，更准但更慢）",
    "off": "关闭 OCR",
}
# auto 的降级顺序（契约固定）
AUTO_ORDER = ("winsdk", "rapidocr", "tesseract")


def _normalize_selected(value: Any) -> str:
    """把用户选择归一化为合法引擎名；非法值一律按 ``auto`` 处理。"""
    text = str(value or "").strip().lower()
    if text in ENGINE_IDS:
        return text
    return "auto"


class OCRChain:
    """按用户选择分派 OCR 提供方：``auto`` 降级，具体引擎只跑自己。"""

    ENGINES = ENGINE_IDS

    def __init__(self, providers: list[Any] | None = None, selected: str = "auto") -> None:
        if providers is None:
            providers = [WinsdkOcr(), RapidOcr(), TesseractCli()]
        self._providers = list(providers)
        self._by_name: dict[str, Any] = {}
        for provider in self._providers:
            name = _provider_name(provider)
            if name:
                self._by_name.setdefault(name, provider)
        self._selected = _normalize_selected(selected)
        self._last_error = ""
        summary = ", ".join(
            f"{_provider_name(provider) or 'null'}"
            f"={'可用' if _provider_available(provider) else '不可用'}"
            for provider in self._providers
        )
        logger.info("本地 OCR 引擎链（选中 %s）: %s", self._selected, summary)

    # ---- 选择 ----

    @property
    def selected(self) -> str:
        """当前选中的引擎名（含 auto / off）。"""
        return self._selected

    def set_selected(self, name: str) -> None:
        """切换当前引擎；非法值归一为 ``auto``。"""
        normalized = _normalize_selected(name)
        if normalized != self._selected:
            self._selected = normalized
            self._last_error = ""
            logger.info("OCR 引擎切换为 %s", normalized)

    @property
    def available(self) -> bool:
        """当前选择下是否存在真正可用的提供方（``off`` 恒为 False）。"""
        return self._active() is not None

    @property
    def engine(self) -> str:
        """当前实际会使用的提供方名；没有可用提供方时为空串。"""
        provider = self._active()
        return _provider_name(provider) if provider is not None else ""

    def _ordered(self) -> list[Any]:
        """按 auto 约定顺序返回提供方，其余提供方按注入顺序追加。"""
        ordered: list[Any] = []
        seen: set[int] = set()
        for name in AUTO_ORDER:
            provider = self._by_name.get(name)
            if provider is not None and id(provider) not in seen:
                ordered.append(provider)
                seen.add(id(provider))
        for provider in self._providers:
            if id(provider) not in seen:
                ordered.append(provider)
                seen.add(id(provider))
        return ordered

    def _first_available(self) -> Any:
        """auto 模式下第一个可用提供方。"""
        for provider in self._ordered():
            if _provider_available(provider):
                return provider
        return None

    def _active(self) -> Any:
        """当前选择实际会用到的提供方（不可用返回 None）。"""
        if self._selected == "off":
            return None
        if self._selected == "auto":
            return self._first_available()
        provider = self._by_name.get(self._selected)
        if provider is None or not _provider_available(provider):
            return None
        return provider

    def _no_engine_detail(self) -> str:
        """汇总各引擎不可用原因，拼成一句可展示的中文说明。"""
        reasons: list[str] = []
        for name in AUTO_ORDER:
            provider = self._by_name.get(name)
            if provider is None:
                continue
            info = _provider_status(provider)
            if not info["available"] and info["detail"]:
                reasons.append(info["detail"])
        if reasons:
            return f"{_NO_ENGINE_DETAIL}：{'；'.join(reasons)}"
        return _NO_ENGINE_DETAIL

    # ---- 状态 ----

    def engines(self) -> list[dict[str, Any]]:
        """引擎列表（供 ``status.ocr.engines``）：auto/off 固定可用。"""
        items: list[dict[str, Any]] = [
            {
                "id": "auto",
                "label": ENGINE_LABELS["auto"],
                "available": True,
                "detail": "",
                "lang": "",
            }
        ]
        for name in ("winsdk", "tesseract", "rapidocr"):
            provider = self._by_name.get(name)
            if provider is None:
                items.append(
                    {
                        "id": name,
                        "label": ENGINE_LABELS[name],
                        "available": False,
                        "detail": "未接入该引擎",
                        "lang": "",
                    }
                )
                continue
            info = _provider_status(provider)
            items.append(
                {
                    "id": name,
                    "label": _provider_label(provider) or ENGINE_LABELS[name],
                    "available": info["available"],
                    "detail": info["detail"],
                    "lang": info["lang"],
                }
            )
        for provider in self._providers:
            name = _provider_name(provider)
            if not name or name in ENGINE_IDS:
                continue
            info = _provider_status(provider)
            items.append(
                {
                    "id": name,
                    "label": _provider_label(provider) or name,
                    "available": info["available"],
                    "detail": info["detail"],
                    "lang": info["lang"],
                }
            )
        items.append(
            {
                "id": "off",
                "label": ENGINE_LABELS["off"],
                "available": True,
                "detail": "",
                "lang": "",
            }
        )
        return items

    def status(self) -> dict[str, Any]:
        """OCR 能力快照：available / engine / selected / detail / engines。"""
        engines = self.engines()
        if self._selected == "off":
            return {
                "available": False,
                "engine": "",
                "selected": "off",
                "detail": _OCR_OFF_DETAIL,
                "engines": engines,
            }
        if self._selected == "auto":
            provider = self._first_available()
            if provider is None:
                return {
                    "available": False,
                    "engine": "",
                    "selected": "auto",
                    "detail": self._no_engine_detail(),
                    "engines": engines,
                }
            return {
                "available": True,
                "engine": _provider_name(provider),
                "selected": "auto",
                "detail": self._last_failure_detail(),
                "engines": engines,
            }
        provider = self._by_name.get(self._selected)
        if provider is None:
            return {
                "available": False,
                "engine": "",
                "selected": self._selected,
                "detail": f"未接入 {self._selected} 引擎",
                "engines": engines,
            }
        info = _provider_status(provider)
        if not info["available"]:
            return {
                "available": False,
                "engine": "",
                "selected": self._selected,
                "detail": info["detail"] or f"{self._selected} 引擎不可用",
                "engines": engines,
            }
        return {
            "available": True,
            "engine": _provider_name(provider) or self._selected,
            "selected": self._selected,
            "detail": self._last_failure_detail(),
            "engines": engines,
        }

    def _last_failure_detail(self) -> str:
        """最近一次识别失败的原因（成功时为空串）。"""
        if not self._last_error:
            return ""
        return f"最近一次识别失败: {self._last_error}"

    # ---- 识别 ----

    def recognize(self, image: Any, *, lang: str = "", scale: float = 0.0) -> OCRResult:
        """识别一帧图像；所有路径都不抛异常，失败原因写在 ``error``。"""
        if self._selected == "off":
            self._last_error = _OCR_OFF_DETAIL
            return OCRResult(engine="off", error=_OCR_OFF_DETAIL)
        if self._selected == "auto":
            return self._recognize_auto(image, lang=lang, scale=scale)
        return self._recognize_one(self._selected, image, lang=lang, scale=scale)

    def _recognize_auto(self, image: Any, *, lang: str, scale: float) -> OCRResult:
        """auto：按约定顺序取可用引擎，失败继续下一个。"""
        candidates = [provider for provider in self._ordered() if _provider_available(provider)]
        if not candidates:
            self._last_error = self._no_engine_detail()
            return OCRResult(error=self._last_error)
        last_error = ""
        last_engine = ""
        for provider in candidates:
            name = _provider_name(provider)
            last_engine = name
            result = self._call(provider, image, lang=lang, scale=scale)
            if result is None:
                last_error = f"{name or '未知引擎'} 未返回结果"
                continue
            if result.error:
                last_error = result.error
                logger.warning("OCR 引擎 %s 失败，继续下一个: %s", name, result.error)
                continue
            _apply_limits(result)
            self._last_error = ""
            return result
        self._last_error = last_error or _NO_ENGINE_DETAIL
        return OCRResult(engine=last_engine, error=self._last_error)

    def _recognize_one(
        self, name: str, image: Any, *, lang: str, scale: float
    ) -> OCRResult:
        """具体引擎：只用它，不可用或失败直接返回错误，不回退。"""
        provider = self._by_name.get(name)
        if provider is None:
            self._last_error = f"未接入 {name} 引擎"
            return OCRResult(engine=name, error=self._last_error)
        info = _provider_status(provider)
        if not info["available"]:
            self._last_error = info["detail"] or f"{name} 引擎不可用"
            return OCRResult(engine=name, error=self._last_error)
        result = self._call(provider, image, lang=lang, scale=scale)
        if result is None:
            self._last_error = f"{name} 未返回结果"
            return OCRResult(engine=name, error=self._last_error)
        if result.error:
            self._last_error = result.error
            return result
        _apply_limits(result)
        self._last_error = ""
        return result

    @staticmethod
    def _call(provider: Any, image: Any, *, lang: str, scale: float) -> OCRResult | None:
        """调用提供方并把异常转成中文错误结果（不中断降级链）。"""
        name = _provider_name(provider)
        try:
            return provider.recognize(image, lang=lang, scale=scale)
        except Exception as e:  # noqa: BLE001 - 单个提供方异常不阻断链
            logger.warning("OCR 提供方 %s 异常: %s", name, e)
            return OCRResult(engine=name, error=f"{name or 'OCR 引擎'} 识别异常: {e}")


# ---------------------------------------------------------------- 防御式读取


def _provider_name(provider: Any) -> str:
    """安全读取提供方名字（异常视为空串）。"""
    try:
        return str(getattr(provider, "name", "") or "")
    except Exception:  # noqa: BLE001 - 名字读取失败不影响降级
        return ""


def _provider_label(provider: Any) -> str:
    """安全读取提供方展示名（异常视为空串）。"""
    try:
        return str(getattr(provider, "label", "") or "")
    except Exception:  # noqa: BLE001 - 展示名读取失败不影响降级
        return ""


def _provider_status(provider: Any) -> dict[str, Any]:
    """安全读取提供方 status()；老式只有 ``available`` 的实现也能用。"""
    info: dict[str, Any] = {"available": False, "detail": "", "lang": ""}
    try:
        raw = provider.status()
    except Exception:  # noqa: BLE001 - 状态读取失败按不可用处理
        raw = None
    if isinstance(raw, dict):
        info["available"] = bool(raw.get("available"))
        info["detail"] = str(raw.get("detail") or "")
        info["lang"] = str(raw.get("lang") or "")
        return info
    try:
        info["detail"] = str(getattr(provider, "error", "") or "")
    except Exception:  # noqa: BLE001 - 错误原因读取失败就当没有
        info["detail"] = ""
    try:
        info["available"] = bool(provider.available)
    except Exception:  # noqa: BLE001 - 状态读取失败不影响降级
        info["available"] = False
    return info


def _provider_available(provider: Any) -> bool:
    """安全读取提供方可用性（任何异常视为不可用）。"""
    return _provider_status(provider)["available"]
