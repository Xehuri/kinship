# -*- coding: utf-8 -*-
"""预览 OCR：引擎链选择、降级、文本规范化与截断。"""

import sys
import types
from array import array

from pc_sensor.preview.ocr import (
    OCR_MAX_CHARS,
    OCRChain,
    OcrProvider,
    OCRResult,
    WindowsMediaOcr,
    normalize_text,
)


class _FakeProvider(OcrProvider):
    """可配置的假 OCR 提供方。"""

    def __init__(self, name, available, text="", error="", raises=False):
        self.name = name
        self._available = available
        self._text = text
        self._error = error
        self._raises = raises
        self.calls = 0

    @property
    def available(self):
        return self._available

    def recognize(self, image_bytes):
        self.calls += 1
        if self._raises:
            raise RuntimeError("模拟识别崩溃")
        if self._error:
            return OCRResult(engine=self.name, error=self._error)
        return OCRResult(text=self._text, engine=self.name, ms=1, lang="zh-Hans")


def test_normalize_text_collapses_whitespace_and_blank_lines():
    raw = "  第一行   有 空格 \n\n\n\n 第二行\t制表 \n"
    assert normalize_text(raw) == "第一行 有 空格\n\n第二行 制表"


def test_normalize_text_empty():
    assert normalize_text("") == ""
    assert normalize_text("   \n\t\n   ") == ""


def test_chain_selects_first_available_provider():
    unavailable = _FakeProvider("winsdk", False)
    tesseract = _FakeProvider("tesseract", True, text="识别成功")
    chain = OCRChain([unavailable, tesseract])
    result = chain.recognize(b"jpeg")
    assert result.text == "识别成功"
    assert result.engine == "tesseract"
    assert unavailable.calls == 0
    assert chain.status() == {"available": True, "engine": "tesseract", "detail": ""}


def test_chain_falls_through_on_provider_error():
    broken = _FakeProvider("winsdk", True, error="系统 OCR 识别失败")
    healthy = _FakeProvider("tesseract", True, text="降级成功")
    chain = OCRChain([broken, healthy])
    result = chain.recognize(b"jpeg")
    assert result.error == ""
    assert result.text == "降级成功"
    assert broken.calls == 1
    assert healthy.calls == 1


def test_chain_falls_through_when_provider_raises():
    raising = _FakeProvider("winsdk", True, raises=True)
    healthy = _FakeProvider("tesseract", True, text="仍可用")
    chain = OCRChain([raising, healthy])
    result = chain.recognize(b"jpeg")
    assert result.text == "仍可用"


def test_chain_returns_error_when_all_providers_fail():
    broken = _FakeProvider("winsdk", True, error="系统 OCR 识别失败")
    chain = OCRChain([broken])
    result = chain.recognize(b"jpeg")
    assert result.error == "系统 OCR 识别失败"
    assert chain.status()["available"] is True
    assert "最近一次识别失败" in chain.status()["detail"]


def test_chain_without_available_provider_reports_reason():
    chain = OCRChain([_FakeProvider("winsdk", False)])
    status = chain.status()
    assert status["available"] is False
    assert status["detail"].startswith("未检测到本地 OCR 引擎")
    result = chain.recognize(b"jpeg")
    assert result.error


def test_chain_truncates_long_text():
    provider = _FakeProvider("tesseract", True, text="字" * (OCR_MAX_CHARS + 100))
    result = OCRChain([provider]).recognize(b"jpeg")
    assert len(result.text) == OCR_MAX_CHARS
    assert result.truncated is True


def test_chain_normalizes_provider_text():
    provider = _FakeProvider("tesseract", True, text="  a   b \n\n\n c ")
    result = OCRChain([provider]).recognize(b"jpeg")
    assert result.text == "a b\n\nc"


def test_chain_does_not_mark_short_text_truncated():
    provider = _FakeProvider("tesseract", True, text="短文本")
    result = OCRChain([provider]).recognize(b"jpeg")
    assert result.text == "短文本"
    assert result.truncated is False


def test_real_chain_construction_is_safe_on_this_platform():
    chain = OCRChain()
    status = chain.status()
    assert set(status) == {"available", "engine", "detail"}
    assert isinstance(status["available"], bool)


def _install_fake_winsdk(
    monkeypatch,
    *,
    init_error: bool = False,
    recognize_error: bool = False,
    reject_array: bool = False,
):
    """把假 winsdk 模块注入 sys.modules，模拟 Windows 系统 OCR 依赖。

    返回记录容器，用于断言 write_bytes 实际收到的类型与 stream.seek 参数。
    """
    recorded = {"write_types": [], "seek": None}

    class _Language:
        language_tag = "zh-Hans"

    class _Line:
        text = "系统 OCR 文本"

    class _Result:
        lines = [_Line()]

    class _Engine:
        recognizer_language = _Language()

        @staticmethod
        def try_create_from_user_profile_languages():
            if init_error:
                raise RuntimeError("模拟 winsdk 初始化失败")
            return _Engine()

        async def recognize_async(self, bitmap):
            if recognize_error:
                raise RuntimeError("模拟系统 OCR 识别失败")
            return _Result()

    class _BitmapDecoder:
        @staticmethod
        async def create_async(stream):
            return _BitmapDecoder()

        async def get_software_bitmap_async(self):
            return object()

    class _InMemoryRandomAccessStream:
        def seek(self, position):
            recorded["seek"] = position

    class _DataWriter:
        def __init__(self, stream):
            self._stream = stream

        def write_bytes(self, value):
            if reject_array and isinstance(value, array):
                raise TypeError("write_bytes 不接受 array")
            recorded["write_types"].append(type(value).__name__)

        async def store_async(self):
            return None

    modules = {}
    for name in (
        "winsdk",
        "winsdk.windows",
        "winsdk.windows.graphics",
        "winsdk.windows.graphics.imaging",
        "winsdk.windows.media",
        "winsdk.windows.media.ocr",
        "winsdk.windows.storage",
        "winsdk.windows.storage.streams",
    ):
        modules[name] = types.ModuleType(name)
    modules["winsdk.windows.media.ocr"].OcrEngine = _Engine
    modules["winsdk.windows.graphics.imaging"].BitmapDecoder = _BitmapDecoder
    modules["winsdk.windows.storage.streams"].InMemoryRandomAccessStream = (
        _InMemoryRandomAccessStream
    )
    modules["winsdk.windows.storage.streams"].DataWriter = _DataWriter
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return recorded


def test_windows_provider_writes_bytes_as_uint8_array(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    recorded = _install_fake_winsdk(monkeypatch)
    provider = WindowsMediaOcr()
    assert provider.available is True
    result = provider.recognize(b"\xff\xd8jpeg")
    assert result.error == ""
    assert result.text == "系统 OCR 文本"
    assert result.lang == "zh-Hans"
    assert recorded["write_types"] == ["array"]
    assert recorded["seek"] == 0


def test_windows_provider_retries_with_list_when_array_rejected(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    recorded = _install_fake_winsdk(monkeypatch, reject_array=True)
    provider = WindowsMediaOcr()
    result = provider.recognize(b"\xff\xd8jpeg")
    assert result.error == ""
    assert recorded["write_types"] == ["list"]


def test_chain_falls_back_to_tesseract_when_winsdk_init_fails(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    _install_fake_winsdk(monkeypatch, init_error=True)
    windows_provider = WindowsMediaOcr()
    assert windows_provider.available is False
    assert "初始化系统 OCR 失败" in windows_provider.error
    tesseract = _FakeProvider("tesseract", True, text="降级后的 tesseract 文本")
    chain = OCRChain([windows_provider, tesseract])
    result = chain.recognize(b"jpeg")
    assert result.error == ""
    assert result.text == "降级后的 tesseract 文本"


def test_chain_falls_back_to_tesseract_when_winsdk_recognize_fails(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    _install_fake_winsdk(monkeypatch, recognize_error=True)
    windows_provider = WindowsMediaOcr()
    assert windows_provider.available is True
    tesseract = _FakeProvider("tesseract", True, text="仍然可用")
    chain = OCRChain([windows_provider, tesseract])
    result = chain.recognize(b"jpeg")
    assert result.error == ""
    assert result.text == "仍然可用"


def test_windows_provider_tolerates_missing_recognizer_language(monkeypatch):
    """recognizer_language 为 None 时只影响 lang 展示，不应禁用系统 OCR。"""
    monkeypatch.setattr(sys, "platform", "win32")
    recorded = _install_fake_winsdk(monkeypatch)

    class _EngineWithoutLanguage:
        recognizer_language = None

        @staticmethod
        def try_create_from_user_profile_languages():
            return _EngineWithoutLanguage()

        async def recognize_async(self, bitmap):
            class _Line:
                text = "无语言标签的识别结果"

            class _Result:
                lines = [_Line()]

            return _Result()

    setattr(
        sys.modules["winsdk.windows.media.ocr"],
        "OcrEngine",
        _EngineWithoutLanguage,
    )
    provider = WindowsMediaOcr()
    assert provider.available is True
    result = provider.recognize(b"\xff\xd8jpeg")
    assert result.error == ""
    assert result.text == "无语言标签的识别结果"
    assert result.lang == ""
    assert recorded["write_types"] == ["array"]
