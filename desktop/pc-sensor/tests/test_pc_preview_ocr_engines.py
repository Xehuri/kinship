# -*- coding: utf-8 -*-
"""预览 OCR 引擎细节：tesseract 命令行/倍率/退出码、RapidOCR 懒加载与过滤。"""

import io
import pathlib
import shutil
import subprocess
import sys
import types

import pytest
from PIL import Image

from pc_sensor.preview import ocr as ocr_module
from pc_sensor.preview.ocr import (
    TESSERACT_LANG,
    TESSERACT_PSM,
    TESSERACT_TIMEOUT,
    OCRChain,
    OCRResult,
    OffOcr,
    RapidOcr,
    TesseractCli,
    _creation_flags,
    _no_window_kwargs,
    prepare_image,
)


def _test_image(size=(80, 40), color=(255, 255, 255)):
    return Image.new("RGB", size, color)


def _png_bytes(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _fake_run(monkeypatch, *, returncode=0, stdout=b"", stderr=b"", raises=None):
    """替换 subprocess.run，记录调用参数并按需返回/抛错。"""
    calls = []

    def _run(command, **kwargs):
        calls.append({"command": command, **kwargs})
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    monkeypatch.setattr(ocr_module.subprocess, "run", _run)
    return calls


def _require_tesseract(monkeypatch):
    """确保 provider 找得到系统 tesseract（不受本机环境变量影响）。"""
    monkeypatch.delenv("PC_SENSOR_TESSERACT", raising=False)
    if not shutil.which("tesseract"):
        pytest.skip("本机没有 tesseract 命令")


# ================================================================ tesseract


def test_tesseract_default_command_uses_psm3_and_chi_sim_eng(monkeypatch):
    _require_tesseract(monkeypatch)
    calls = _fake_run(monkeypatch, stdout="识别文本".encode("utf-8"))
    provider = TesseractCli()
    result = provider.recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert result.text == "识别文本"
    assert result.lang == TESSERACT_LANG
    command = calls[0]["command"]
    assert command[1:3] == ["stdin", "stdout"]
    assert command[command.index("-l") + 1] == TESSERACT_LANG
    assert command[command.index("--psm") + 1] == TESSERACT_PSM
    assert TESSERACT_PSM == "3"
    assert calls[0]["timeout"] == TESSERACT_TIMEOUT


def test_tesseract_default_scale_is_two_and_grayscale(monkeypatch):
    _require_tesseract(monkeypatch)
    calls = _fake_run(monkeypatch, stdout=b"ok")
    image = _test_image((60, 30))
    TesseractCli().recognize(_png_bytes(image))
    sent = Image.open(io.BytesIO(calls[0]["input"]))
    assert sent.size == (120, 60)
    assert sent.mode == "L"


def test_tesseract_explicit_scale_overrides_default(monkeypatch):
    _require_tesseract(monkeypatch)
    calls = _fake_run(monkeypatch, stdout=b"ok")
    image = _test_image((60, 30))
    TesseractCli().recognize(_png_bytes(image), scale=1.0)
    sent = Image.open(io.BytesIO(calls[0]["input"]))
    assert sent.size == (60, 30)
    assert sent.mode == "L"


def test_tesseract_accepts_custom_language(monkeypatch):
    _require_tesseract(monkeypatch)
    calls = _fake_run(monkeypatch, stdout=b"ok")
    result = TesseractCli().recognize(_png_bytes(_test_image()), lang="eng")
    assert result.lang == "eng"
    command = calls[0]["command"]
    assert command[command.index("-l") + 1] == "eng"


def test_tesseract_exit_code_is_reported_in_chinese(monkeypatch):
    _require_tesseract(monkeypatch)
    _fake_run(monkeypatch, returncode=1, stderr=b"Failed loading language 'xyz'")
    result = TesseractCli().recognize(_png_bytes(_test_image()))
    assert result.error
    assert "退出码 1" in result.error
    assert "Failed loading language" in result.error


def test_tesseract_timeout_is_reported_in_chinese(monkeypatch):
    _require_tesseract(monkeypatch)
    _fake_run(
        monkeypatch,
        raises=subprocess.TimeoutExpired(cmd=["tesseract"], timeout=TESSERACT_TIMEOUT),
    )
    result = TesseractCli().recognize(_png_bytes(_test_image()))
    assert result.error
    assert "超时" in result.error


def test_tesseract_unparsable_image_reports_chinese_reason(monkeypatch):
    _require_tesseract(monkeypatch)
    calls = _fake_run(monkeypatch)
    result = TesseractCli().recognize(b"\xff\xd8broken")
    assert result.error
    assert "无法解析" in result.error
    assert calls == []


def test_tesseract_missing_command_reports_reason(monkeypatch):
    monkeypatch.delenv("PC_SENSOR_TESSERACT", raising=False)
    monkeypatch.setattr(ocr_module.shutil, "which", lambda name: None)
    provider = TesseractCli()
    assert provider.available is False
    assert "未检测到 tesseract 命令" in provider.status()["detail"]
    result = provider.recognize(_png_bytes(_test_image()))
    assert result.error
    assert "未检测到" in result.error


def test_tesseract_env_override_is_used(monkeypatch):
    alternative = shutil.which("true")
    if not alternative:
        pytest.skip("本机没有 true 命令可用作替身")
    monkeypatch.setenv("PC_SENSOR_TESSERACT", alternative)
    calls = _fake_run(monkeypatch, stdout=b"ok")
    provider = TesseractCli()
    assert provider.available is True
    assert provider.recognize(_png_bytes(_test_image())).error == ""
    assert calls[0]["command"][0] == alternative


def test_tesseract_invalid_env_override_reports_reason(monkeypatch):
    monkeypatch.setenv("PC_SENSOR_TESSERACT", "/nonexistent/tesseract-binary")
    provider = TesseractCli()
    assert provider.available is False
    assert "PC_SENSOR_TESSERACT" in provider.status()["detail"]
    assert "不可用" in provider.status()["detail"]


def test_creation_flags_are_windows_only(monkeypatch):
    monkeypatch.setattr(ocr_module, "_IS_WINDOWS", False)
    assert _creation_flags() == 0
    assert _no_window_kwargs() == {}
    monkeypatch.setattr(ocr_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    assert _creation_flags() == 0x08000000
    assert _no_window_kwargs() == {"creationflags": 0x08000000}


def test_tesseract_passes_creation_flags_to_subprocess(monkeypatch):
    _require_tesseract(monkeypatch)
    calls = _fake_run(monkeypatch, stdout=b"ok")
    provider = TesseractCli()
    monkeypatch.setattr(ocr_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    provider.recognize(_png_bytes(_test_image()))
    assert calls[0]["creationflags"] == 0x08000000


# ================================================================ rapidocr


def _install_fake_rapidocr(monkeypatch, *, results=None, raise_on_create=False):
    """注入假 rapidocr_onnxruntime 与假 numpy（本机未装时也能覆盖识别路径）。"""
    created = {"count": 0, "inputs": []}

    class _FakeRapidOcr:
        def __init__(self):
            if raise_on_create:
                raise RuntimeError("模型加载失败")
            created["count"] += 1

        def __call__(self, image):
            created["inputs"].append(image)
            return results

    module = types.ModuleType("rapidocr_onnxruntime")
    module.RapidOCR = _FakeRapidOcr
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", module)
    numpy_module = types.ModuleType("numpy")
    numpy_module.array = lambda value: value
    monkeypatch.setitem(sys.modules, "numpy", numpy_module)
    return created


def test_rapidocr_lazy_loads_and_filters_by_score(monkeypatch):
    results = [
        [[[0, 0], [1, 1]], "第一行", 0.98],
        [[[0, 0], [1, 1]], "低置信度", 0.42],
        [[[0, 0], [1, 1]], "第二行", 0.5],
    ]
    created = _install_fake_rapidocr(monkeypatch, results=results)
    provider = RapidOcr()
    assert provider.status()["available"] is True
    assert created["count"] == 0  # 懒加载：构造时不建模型
    result = provider.recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert result.text == "第一行\n第二行"
    assert created["count"] == 1
    provider.recognize(_png_bytes(_test_image()))
    assert created["count"] == 1  # 实例复用，不重复加载模型
    assert created["inputs"][0].mode == "RGB"


def test_rapidocr_accepts_tuple_output(monkeypatch):
    # RapidOCR() 实际返回 (res, elapse)，res 是 [[box, text, score], ...]
    results = ([[[[0, 0], [1, 1]], "单独一行", 0.9]], 0.12)
    _install_fake_rapidocr(monkeypatch, results=results)
    result = RapidOcr().recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert result.text == "单独一行"


def test_rapidocr_empty_result_is_not_an_error(monkeypatch):
    _install_fake_rapidocr(monkeypatch, results=None)
    result = RapidOcr().recognize(_png_bytes(_test_image()))
    assert result.error == ""
    assert result.text == ""


def test_rapidocr_create_failure_marks_provider_unavailable(monkeypatch):
    _install_fake_rapidocr(monkeypatch, raise_on_create=True)
    provider = RapidOcr()
    assert provider.status()["available"] is True
    result = provider.recognize(_png_bytes(_test_image()))
    assert "初始化失败" in result.error
    info = provider.status()
    assert info["available"] is False
    assert "初始化失败" in info["detail"]
    # 失败后不再尝试加载，直接返回原因
    again = provider.recognize(_png_bytes(_test_image()))
    assert "初始化失败" in again.error


def test_rapidocr_uses_scale_preprocessing(monkeypatch):
    created = _install_fake_rapidocr(monkeypatch, results=None)
    image = _test_image((50, 20))
    RapidOcr().recognize(_png_bytes(image), scale=2.0)
    assert created["inputs"][0].size == (100, 40)
    assert created["inputs"][0].mode == "RGB"


def test_rapidocr_does_not_depend_on_cv2():
    source = pathlib.Path(ocr_module.__file__).read_text(encoding="utf-8")
    assert "import cv2" not in source
    assert "from cv2" not in source


def test_rapidocr_keeps_protocol_stdout_clean(monkeypatch, capsys):
    """采集引擎 stdout 只放 JSON-RPC 协议行：第三方库的打印必须被挡到 stderr。"""

    class _NoisyRapidOcr:
        def __init__(self):
            print("模型加载日志")

        def __call__(self, image):
            print("推理日志")
            return None

    module = types.ModuleType("rapidocr_onnxruntime")
    module.RapidOCR = _NoisyRapidOcr
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", module)
    numpy_module = types.ModuleType("numpy")
    numpy_module.array = lambda value: value
    monkeypatch.setitem(sys.modules, "numpy", numpy_module)
    capsys.readouterr()
    result = RapidOcr().recognize(_png_bytes(_test_image()))
    captured = capsys.readouterr()
    assert result.error == ""
    assert captured.out == ""
    assert "模型加载日志" in captured.err
    assert "推理日志" in captured.err


# ================================================================ 兼容与边界


class _LegacyProvider:
    """老式提供方：只有 available 属性、没有 status()。"""

    name = "tesseract"
    label = "旧式引擎"

    def __init__(self, available=True):
        self.available = available
        self.calls = 0

    def recognize(self, image, *, lang="", scale=0.0):
        self.calls += 1
        return OCRResult(text="旧式引擎文本", engine=self.name, ms=1, lang="")


def test_chain_reads_legacy_provider_without_status():
    legacy = _LegacyProvider(True)
    chain = OCRChain([legacy], selected="tesseract")
    result = chain.recognize(_png_bytes(_test_image()))
    assert result.text == "旧式引擎文本"
    entry = {item["id"]: item for item in chain.engines()}["tesseract"]
    assert entry["available"] is True
    assert entry["label"] == "旧式引擎"


def test_off_provider_status_and_recognize():
    provider = OffOcr()
    assert provider.name == "off"
    assert provider.status()["available"] is False
    assert provider.status()["detail"] == "OCR 已关闭"
    result = provider.recognize(_png_bytes(_test_image()))
    assert result.error == "OCR 已关闭"
    chain = OCRChain([_LegacyProvider()], selected="off")
    assert chain.engine == ""
    assert chain.available is False


def test_prepare_image_odd_scale_rounds_sizes():
    prepared = prepare_image(_test_image((81, 41)), 1.5)
    assert prepared.size == (122, 62)
    assert prepared.mode == "L"


def test_prepare_image_ignores_non_finite_scale():
    image = _test_image((40, 20))
    assert prepare_image(image, float("nan")) is image
    assert prepare_image(image, "不是数字") is image
    assert prepare_image(None, 2.0) is None
