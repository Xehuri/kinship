# -*- coding: utf-8 -*-
"""预览 OCR：文本规范化、图像归一化与预处理、引擎选择语义、真实 tesseract 冒烟。"""

import io
import os
import shutil
import sys
import time
import types
from array import array

import pytest
from PIL import Image, ImageDraw, ImageFont

from pc_sensor.preview import ocr as ocr_module
from pc_sensor.preview.ocr import (
    MAX_SCALED_PIXELS,
    OCR_MAX_CHARS,
    TESSERACT_LANG,
    NullOcr,
    OCRChain,
    OcrProvider,
    OCRResult,
    RapidOcr,
    TesseractCli,
    WinsdkOcr,
    _finalize,
    normalize_text,
    prepare_image,
    to_pil_image,
)

_TESSERACT_AVAILABLE = bool(shutil.which("tesseract"))
_CJK_FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
)


# ---------------------------------------------------------------- 测试替身


class _FakeProvider(OcrProvider):
    """可配置的假 OCR 提供方：记录调用次数与收到的参数。"""

    def __init__(
        self,
        name,
        available=True,
        text="",
        error="",
        detail="",
        label="",
        lang="zh-Hans",
        raises=False,
    ):
        self.name = name
        self.label = label or name
        self._available = available
        self._text = text
        self._error = error
        self._detail = detail
        self._lang = lang
        self._raises = raises
        self.calls = 0
        self.calls_args = []

    @property
    def available(self):
        return self._available

    def status(self):
        return {
            "available": self._available,
            "detail": self._detail or self._error,
            "lang": self._lang,
        }

    def recognize(self, image, *, lang="", scale=0.0):
        self.calls += 1
        self.calls_args.append((lang, scale))
        if self._raises:
            raise RuntimeError("模拟识别崩溃")
        if self._error:
            return OCRResult(engine=self.name, error=self._error)
        return OCRResult(text=self._text, engine=self.name, ms=1, lang=self._lang)


# ---------------------------------------------------------------- 图像辅助


def _test_image(size=(160, 60), color=(255, 255, 255)):
    return Image.new("RGB", size, color)


def _png_bytes(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _jpeg_bytes(image):
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def _render_with_default_font(text, size=(520, 140)):
    """用 Pillow 内置字体画一张含英文/数字的图（只在内存里）。"""
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default(size=48)
    except TypeError:  # Pillow < 10.1 不支持 size 参数
        font = ImageFont.load_default()
    draw.text((20, 40), text, fill="black", font=font)
    return image


def _find_cjk_font():
    for path in _CJK_FONT_CANDIDATES:
        if os.path.exists(path):
            return path
    return ""


def _rapidocr_installed():
    """本机是否真的装了 rapidocr_onnxruntime（安装包会带，开发机不一定）。"""
    import importlib.util

    try:
        return importlib.util.find_spec("rapidocr_onnxruntime") is not None
    except Exception:  # noqa: BLE001 - 查找失败按未安装处理
        return False


def _simulate_missing_rapidocr(monkeypatch):
    """让 ``import rapidocr_onnxruntime`` 抛 ModuleNotFoundError，模拟未安装。"""
    real_import = ocr_module.importlib.import_module

    def _fake_import(name, *args, **kwargs):
        if name == "rapidocr_onnxruntime":
            raise ModuleNotFoundError(
                "No module named 'rapidocr_onnxruntime'", name="rapidocr_onnxruntime"
            )
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(ocr_module.importlib, "import_module", _fake_import)


# ================================================================ 文本规范化


def test_normalize_text_collapses_whitespace_and_blank_lines():
    raw = "  第一行   有 空格 \n\n\n\n 第二行\t制表 \n"
    assert normalize_text(raw) == "第一行 有 空格\n\n第二行 制表"


def test_normalize_text_unifies_crlf_and_fullwidth_space():
    raw = "第一行\r\n\u3000\u3000第二行\r第三行\u3000值"
    assert normalize_text(raw) == "第一行\n第二行\n第三行 值"


def test_normalize_text_empty():
    assert normalize_text("") == ""
    assert normalize_text("   \n\t\n   ") == ""


def test_finalize_truncates_long_text_and_marks_truncated():
    started = time.monotonic()
    result = _finalize("字" * (OCR_MAX_CHARS + 100), "tesseract", "chi_sim+eng", started)
    assert len(result.text) == OCR_MAX_CHARS
    assert result.truncated is True
    assert result.engine == "tesseract"
    assert result.lang == "chi_sim+eng"
    assert result.ms >= 0


def test_finalize_keeps_short_text_untruncated():
    result = _finalize("  短  文本 \n", "tesseract", "chi_sim+eng", time.monotonic())
    assert result.text == "短 文本"
    assert result.truncated is False


# ================================================================ 图像归一化


def test_to_pil_image_accepts_jpeg_bytes():
    source = _test_image((120, 40), (10, 20, 30))
    pil = to_pil_image(_jpeg_bytes(source))
    assert isinstance(pil, Image.Image)
    assert pil.size == (120, 40)


def test_to_pil_image_accepts_png_bytes():
    source = _test_image((77, 33), (200, 100, 50))
    pil = to_pil_image(_png_bytes(source))
    assert isinstance(pil, Image.Image)
    assert pil.size == (77, 33)


def test_to_pil_image_passes_pil_image_through():
    source = _test_image((31, 17))
    assert to_pil_image(source) is source


def test_to_pil_image_returns_none_for_unparsable_input():
    assert to_pil_image(b"\xff\xd8not-a-real-image") is None
    assert to_pil_image(None) is None
    assert to_pil_image("不是图像") is None


def test_prepare_image_returns_original_when_scale_is_zero():
    source = _test_image((80, 40))
    assert prepare_image(source, 0) is source
    assert prepare_image(source, 0.0) is source
    assert prepare_image(source, -1.0) is source


def test_prepare_image_scales_and_converts_to_grayscale():
    prepared = prepare_image(_test_image((80, 40)), 2.0)
    assert prepared.size == (160, 80)
    assert prepared.mode == "L"


def test_prepare_image_caps_huge_images():
    huge = _test_image((3000, 3000))
    prepared = prepare_image(huge, 2.0)
    assert prepared.mode == "L"
    assert prepared.size[0] * prepared.size[1] <= MAX_SCALED_PIXELS
    assert prepared.size[0] < 6000


# ================================================================ 引擎链语义


def test_chain_selects_first_available_provider():
    unavailable = _FakeProvider("winsdk", False, detail="仅 Windows 支持系统 OCR")
    tesseract = _FakeProvider("tesseract", True, text="识别成功")
    chain = OCRChain([unavailable, tesseract])
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.text == "识别成功"
    assert result.engine == "tesseract"
    assert unavailable.calls == 0
    status = chain.status()
    assert status["selected"] == "auto"
    assert status["available"] is True
    assert status["engine"] == "tesseract"
    assert status["detail"] == ""


def test_chain_falls_through_on_provider_error():
    broken = _FakeProvider("winsdk", True, error="系统 OCR 识别失败")
    healthy = _FakeProvider("tesseract", True, text="降级成功")
    chain = OCRChain([broken, healthy])
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert result.text == "降级成功"
    assert broken.calls == 1
    assert healthy.calls == 1


def test_chain_falls_through_when_provider_raises():
    raising = _FakeProvider("winsdk", True, raises=True)
    healthy = _FakeProvider("tesseract", True, text="仍可用")
    chain = OCRChain([raising, healthy])
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.text == "仍可用"


def test_chain_returns_error_when_all_providers_fail():
    broken = _FakeProvider("winsdk", True, error="系统 OCR 识别失败")
    chain = OCRChain([broken])
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.error == "系统 OCR 识别失败"
    assert chain.status()["available"] is True
    assert "最近一次识别失败" in chain.status()["detail"]


def test_chain_without_available_provider_reports_reason():
    chain = OCRChain(
        [_FakeProvider("winsdk", False, detail="仅 Windows 支持系统 OCR")],
        selected="auto",
    )
    status = chain.status()
    assert status["available"] is False
    assert status["engine"] == ""
    assert status["detail"].startswith("未检测到本地 OCR 引擎")
    assert "仅 Windows" in status["detail"]
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.error
    assert "未检测到" in result.error


def test_chain_truncates_long_text():
    provider = _FakeProvider("tesseract", True, text="字" * (OCR_MAX_CHARS + 100))
    result = OCRChain([provider]).recognize(_png_bytes(_test_image()))
    assert len(result.text) == OCR_MAX_CHARS
    assert result.truncated is True


def test_chain_normalizes_provider_text():
    provider = _FakeProvider("tesseract", True, text="  a   b \n\n\n c ")
    result = OCRChain([provider]).recognize(_png_bytes(_test_image()))
    assert result.text == "a b\n\nc"


def test_chain_does_not_mark_short_text_truncated():
    provider = _FakeProvider("tesseract", True, text="短文本")
    result = OCRChain([provider]).recognize(_png_bytes(_test_image()))
    assert result.text == "短文本"
    assert result.truncated is False


def test_auto_falls_back_in_contract_order():
    winsdk = _FakeProvider("winsdk", True, error="系统 OCR 识别失败")
    rapidocr = _FakeProvider("rapidocr", True, error="rapidocr 识别失败")
    tesseract = _FakeProvider("tesseract", True, text="最后兜底成功")
    # 注入顺序无关：auto 固定按 winsdk -> rapidocr -> tesseract
    chain = OCRChain([tesseract, rapidocr, winsdk])
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.text == "最后兜底成功"
    assert result.engine == "tesseract"
    assert (winsdk.calls, rapidocr.calls, tesseract.calls) == (1, 1, 1)


def test_auto_skips_unavailable_providers():
    winsdk = _FakeProvider("winsdk", False, detail="仅 Windows 支持系统 OCR")
    rapidocr = _FakeProvider("rapidocr", False, detail="未安装 rapidocr_onnxruntime")
    tesseract = _FakeProvider("tesseract", True, text="直接命中 tesseract")
    chain = OCRChain([winsdk, rapidocr, tesseract])
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.text == "直接命中 tesseract"
    assert (winsdk.calls, rapidocr.calls, tesseract.calls) == (0, 0, 1)


def test_selected_engine_does_not_touch_other_providers():
    winsdk = _FakeProvider("winsdk", True, text="系统 OCR 文本")
    tesseract = _FakeProvider("tesseract", True, text="tesseract 文本")
    chain = OCRChain([winsdk, tesseract], selected="tesseract")
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.engine == "tesseract"
    assert result.text == "tesseract 文本"
    assert winsdk.calls == 0
    assert tesseract.calls == 1
    status = chain.status()
    assert status["selected"] == "tesseract"
    assert status["engine"] == "tesseract"
    assert status["available"] is True


def test_selected_unavailable_engine_returns_error_without_fallback():
    rapidocr = _FakeProvider(
        "rapidocr",
        False,
        detail="未安装 rapidocr_onnxruntime（pip 包名为 rapidocr-onnxruntime）",
    )
    tesseract = _FakeProvider("tesseract", True, text="不该被调用")
    chain = OCRChain([rapidocr, tesseract], selected="rapidocr")
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.engine == "rapidocr"
    assert "未安装" in result.error
    assert tesseract.calls == 0
    status = chain.status()
    assert status["available"] is False
    assert status["engine"] == ""
    assert "未安装" in status["detail"]


def test_selected_off_returns_disabled_error():
    chain = OCRChain([_FakeProvider("tesseract", True, text="不该被调用")], selected="off")
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.error == "OCR 已关闭"
    assert result.engine == "off"
    status = chain.status()
    assert status["available"] is False
    assert status["engine"] == ""
    assert status["detail"] == "OCR 已关闭"
    assert status["engines"][-1] == {
        "id": "off",
        "label": "关闭 OCR",
        "available": True,
        "detail": "",
        "lang": "",
    }


def test_invalid_selected_normalizes_to_auto():
    chain = OCRChain([_FakeProvider("tesseract", True, text="ok")], selected="神秘引擎")
    assert chain.selected == "auto"
    assert chain.status()["selected"] == "auto"
    chain.set_selected("tesseract")
    assert chain.selected == "tesseract"
    assert chain.status()["engine"] == "tesseract"
    chain.set_selected("也不存在")
    assert chain.selected == "auto"


def test_chain_forwards_lang_and_scale():
    fake = _FakeProvider("tesseract", True, text="识别成功")
    chain = OCRChain([fake], selected="tesseract")
    chain.recognize(_png_bytes(_test_image()), lang="chi_sim", scale=1.5)
    assert fake.calls_args == [("chi_sim", 1.5)]


def test_chain_tolerates_provider_with_broken_status():
    class _Broken(OcrProvider):
        name = "winsdk"

        def status(self):
            raise RuntimeError("状态读取崩溃")

        @property
        def available(self):
            raise RuntimeError("状态读取崩溃")

        def recognize(self, image, *, lang="", scale=0.0):
            raise AssertionError("不可用提供方不应被调用")

    chain = OCRChain([_Broken(), _FakeProvider("tesseract", True, text="可用")])
    status = chain.status()
    assert status["available"] is True
    assert status["engine"] == "tesseract"
    assert chain.recognize(_png_bytes(_test_image())).text == "可用"


# ================================================================ 引擎列表 / 状态


def test_engines_shape_and_order():
    chain = OCRChain()
    engines = chain.engines()
    assert [item["id"] for item in engines] == list(OCRChain.ENGINES)
    assert [item["id"] for item in engines] == ["auto", "winsdk", "tesseract", "rapidocr", "off"]
    for item in engines:
        assert set(item) == {"id", "label", "available", "detail", "lang"}
        assert isinstance(item["label"], str) and item["label"]
        assert isinstance(item["available"], bool)
        assert isinstance(item["detail"], str)
    by_id = {item["id"]: item for item in engines}
    assert by_id["auto"]["available"] is True
    assert by_id["off"]["available"] is True


def test_real_chain_construction_is_safe_on_this_platform():
    chain = OCRChain()
    status = chain.status()
    assert set(status) == {"available", "engine", "selected", "detail", "engines"}
    assert isinstance(status["available"], bool)
    assert status["selected"] == "auto"
    assert status["engines"] == chain.engines()
    assert status["engine"] in {"", "winsdk", "rapidocr", "tesseract"}


@pytest.mark.skipif(sys.platform == "win32", reason="断言非 Windows 分支")
def test_winsdk_detail_is_chinese_on_non_windows():
    info = WinsdkOcr().status()
    assert info["available"] is False
    assert "仅 Windows 支持系统 OCR" in info["detail"]


@pytest.mark.skipif(sys.platform == "win32", reason="断言非 Windows 分支")
def test_winsdk_recognize_returns_chinese_error_on_non_windows():
    result = WinsdkOcr().recognize(_png_bytes(_test_image()))
    assert result.error
    assert "仅 Windows" in result.error


def test_rapidocr_unavailable_detail_mentions_missing_package(monkeypatch):
    # 安装包会带 rapidocr_onnxruntime，这里用 monkeypatch 模拟未安装分支
    _simulate_missing_rapidocr(monkeypatch)
    provider = RapidOcr()
    info = provider.status()
    assert info["available"] is False
    assert "未安装" in info["detail"]
    assert "rapidocr" in info["detail"]
    result = provider.recognize(_png_bytes(_test_image()))
    assert result.error
    assert "未安装" in result.error


@pytest.mark.skipif(not _rapidocr_installed(), reason="本机未安装 rapidocr_onnxruntime")
def test_rapidocr_real_install_reports_available():
    """真装了 rapidocr 的机器（安装包环境）走「已安装」分支。"""
    provider = RapidOcr()
    info = provider.status()
    assert info["available"] is True
    # 模型加载推迟到首次识别，构造时 detail 为空
    assert info["detail"] == ""


def test_null_provider_exposes_reason():
    provider = NullOcr()
    assert provider.status()["available"] is False
    assert "未检测到本地 OCR 引擎" in provider.status()["detail"]
    assert provider.recognize(_png_bytes(_test_image())).error


# ================================================================ 真实 tesseract 冒烟


@pytest.mark.skipif(not _TESSERACT_AVAILABLE, reason="本机没有 tesseract 命令")
def test_real_tesseract_recognizes_english(monkeypatch):
    # 有系统 tesseract 时不应被 PC_SENSOR_TESSERACT 干扰
    monkeypatch.delenv("PC_SENSOR_TESSERACT", raising=False)
    provider = TesseractCli()
    assert provider.available is True
    result = provider.recognize(_png_bytes(_render_with_default_font("Kinship 123")))
    assert result.error == ""
    assert result.engine == "tesseract"
    assert result.text.strip()
    assert "Kinship" in result.text
    assert "123" in result.text
    assert result.lang == TESSERACT_LANG


@pytest.mark.skipif(
    not (_TESSERACT_AVAILABLE and _find_cjk_font()),
    reason="本机缺少 tesseract 或中文字体",
)
def test_real_tesseract_recognizes_chinese():
    font = ImageFont.truetype(_find_cjk_font(), 48)
    image = Image.new("RGB", (560, 140), "white")
    ImageDraw.Draw(image).text((20, 40), "健康监测 Kinship", fill="black", font=font)
    result = TesseractCli().recognize(_png_bytes(image))
    assert result.error == ""
    assert "健康监测" in result.text


@pytest.mark.skipif(not _TESSERACT_AVAILABLE, reason="本机没有 tesseract 命令")
def test_real_tesseract_chain_accepts_pil_image():
    chain = OCRChain(selected="tesseract")
    result = chain.recognize(_render_with_default_font("Kinship 123"))
    assert result.error == ""
    assert result.engine == "tesseract"
    assert "Kinship" in result.text
    status = chain.status()
    assert status["selected"] == "tesseract"
    assert status["engine"] == "tesseract"
    assert status["available"] is True


@pytest.mark.skipif(not _TESSERACT_AVAILABLE, reason="本机没有 tesseract 命令")
def test_real_tesseract_rejects_unparsable_bytes():
    chain = OCRChain(selected="tesseract")
    result = chain.recognize(b"\xff\xd8not-a-real-image")
    assert result.engine == "tesseract"
    assert result.error
    assert "无法解析" in result.error


# ================================================================ Windows 系统 OCR（假 winsdk）


def _install_fake_winsdk(
    monkeypatch,
    *,
    init_error=False,
    recognize_error=False,
    reject_array=False,
    with_language_api=False,
):
    """把假 winsdk 模块注入 sys.modules，模拟 Windows 系统 OCR 依赖。

    ``with_language_api`` 为真时同时注入 ``winsdk.windows.globalization``，
    用于覆盖「按指定语言创建引擎」分支。返回记录容器，用于断言写入类型与内容。
    """
    recorded = {"write_types": [], "payloads": [], "seek": None, "languages": []}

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

        @staticmethod
        def try_create_from_language(language):
            recorded["languages"].append(getattr(language, "language_tag", ""))
            if init_error:
                raise RuntimeError("模拟按语言创建失败")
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
            recorded["payloads"].append(bytes(value))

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
    if with_language_api:
        modules["winsdk.windows.globalization"] = types.ModuleType(
            "winsdk.windows.globalization"
        )

        class _LanguageTag:
            def __init__(self, tag):
                self.language_tag = tag

        modules["winsdk.windows.globalization"].Language = _LanguageTag
    modules["winsdk.windows.media.ocr"].OcrEngine = _Engine
    modules["winsdk.windows.graphics.imaging"].BitmapDecoder = _BitmapDecoder
    modules["winsdk.windows.storage.streams"].InMemoryRandomAccessStream = (
        _InMemoryRandomAccessStream
    )
    modules["winsdk.windows.storage.streams"].DataWriter = _DataWriter
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return recorded


def test_winsdk_writes_png_bytes_as_uint8_array(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    recorded = _install_fake_winsdk(monkeypatch)
    provider = WinsdkOcr()
    assert provider.available is True
    result = provider.recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert result.text == "系统 OCR 文本"
    assert result.lang == "zh-Hans"
    assert recorded["write_types"] == ["array"]
    assert recorded["payloads"][0].startswith(b"\x89PNG")
    assert recorded["seek"] == 0


def test_winsdk_accepts_pil_image_without_jpeg_recompression(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    recorded = _install_fake_winsdk(monkeypatch)
    image = Image.new("RGB", (321, 123), (200, 210, 220))
    result = WinsdkOcr().recognize(image)
    assert result.error == ""
    payload = recorded["payloads"][0]
    assert payload.startswith(b"\x89PNG")
    assert Image.open(io.BytesIO(payload)).size == (321, 123)
    assert recorded["write_types"] == ["array"]


def test_winsdk_retries_with_list_when_array_rejected(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    recorded = _install_fake_winsdk(monkeypatch, reject_array=True)
    provider = WinsdkOcr()
    result = provider.recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert recorded["write_types"] == ["list"]


def test_winsdk_uses_requested_language_when_available(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    recorded = _install_fake_winsdk(monkeypatch, with_language_api=True)
    result = WinsdkOcr().recognize(_png_bytes(_test_image()), lang="en-US")
    assert result.error == ""
    assert recorded["languages"] == ["en-US"]


def test_winsdk_falls_back_to_default_language_without_language_api(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    recorded = _install_fake_winsdk(monkeypatch, with_language_api=False)
    result = WinsdkOcr().recognize(_png_bytes(_test_image()), lang="en-US")
    assert result.error == ""
    # 语言 API 缺失时忽略指定语言，回退系统默认语言，不影响识别
    assert recorded["languages"] == []
    assert result.lang == "zh-Hans"


def test_chain_falls_back_to_tesseract_when_winsdk_init_fails(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    _install_fake_winsdk(monkeypatch, init_error=True)
    windows_provider = WinsdkOcr()
    assert windows_provider.available is False
    assert "初始化系统 OCR 失败" in windows_provider.error
    assert "初始化系统 OCR 失败" in windows_provider.status()["detail"]
    tesseract = _FakeProvider("tesseract", True, text="降级后的 tesseract 文本")
    chain = OCRChain([windows_provider, tesseract])
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert result.text == "降级后的 tesseract 文本"


def test_chain_falls_back_to_tesseract_when_winsdk_recognize_fails(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    _install_fake_winsdk(monkeypatch, recognize_error=True)
    windows_provider = WinsdkOcr()
    assert windows_provider.available is True
    tesseract = _FakeProvider("tesseract", True, text="仍然可用")
    chain = OCRChain([windows_provider, tesseract])
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert result.text == "仍然可用"


def test_winsdk_tolerates_missing_recognizer_language(monkeypatch):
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
    provider = WinsdkOcr()
    assert provider.available is True
    assert provider.status()["lang"] == ""
    result = provider.recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert result.text == "无语言标签的识别结果"
    assert result.lang == ""
    assert recorded["write_types"] == ["array"]
