# -*- coding: utf-8 -*-
"""本地数据预览测试替身：假抓屏 / 假 OCR / 假剪贴板 / 假活跃度 / 假应用源。"""

from PIL import Image

from pc_sensor.preview.capture import ScreenCapturer
from pc_sensor.preview.ocr import OCRResult
from pc_sensor.preview.service import PreviewService


class FakeCapturer:
    """假截屏器：按序返回预置图像；编码与变化检测复用真实实现。"""

    engine = "fake"
    detail = ""
    available = True

    def __init__(self, images=None) -> None:
        self.images = list(images or [])
        self.grab_calls = 0
        self.closed = False

    def grab(self):
        self.grab_calls += 1
        if not self.images:
            return None
        return self.images.pop(0)

    change_ratio = staticmethod(ScreenCapturer.change_ratio)
    encode_jpeg = staticmethod(ScreenCapturer.encode_jpeg)
    to_data_url = staticmethod(ScreenCapturer.to_data_url)

    def close(self) -> None:
        self.closed = True


class FakeOcrChain:
    """假 OCR 链：按预置文本 / 错误返回结果。"""

    def __init__(self, text: str = "屏幕文本", error: str = "", truncated: bool = False) -> None:
        self.text = text
        self.error = error
        self.truncated = truncated
        self.calls = 0
        self._available = True

    @property
    def available(self) -> bool:
        return self._available

    def status(self):
        return {"available": True, "engine": "fake-ocr", "detail": ""}

    def recognize(self, image_bytes: bytes) -> OCRResult:
        self.calls += 1
        if self.error:
            return OCRResult(engine="fake-ocr", error=self.error)
        return OCRResult(
            text=self.text,
            engine="fake-ocr",
            ms=7,
            lang="zh-Hans",
            truncated=self.truncated,
        )


class FakeClipboard:
    """假剪贴板：按序返回预置条目。"""

    available = True
    detail = ""

    def __init__(self, items=None) -> None:
        self.items = list(items or [])

    def poll(self):
        if not self.items:
            return None
        return self.items.pop(0)


class FakeActivity:
    """假活跃度采样器：固定空闲秒数与分钟键。"""

    available = True
    detail = ""
    interval_seconds = 2.0

    def __init__(self, idle_seconds: float = 10.0, minute: str = "12:30") -> None:
        self.idle_seconds = idle_seconds
        self.minute = minute

    def sample(self, now=None):
        return {
            "available": True,
            "idle_seconds": self.idle_seconds,
            "active": self.idle_seconds <= 60,
            "minute": self.minute,
        }


class FakeApps:
    """假前台应用源：返回固定当前窗口与预置增量 / 事件。"""

    available = True
    detail = ""

    def __init__(self, current=None, elapsed=None, event=None) -> None:
        self._current = (
            current
            if current is not None
            else {"process": "chrome.exe", "title": "示例页面", "seconds": 12}
        )
        self._elapsed = list(elapsed or [])
        self._event = event
        self.poll_calls = 0

    def poll(self, now=None):
        self.poll_calls += 1
        result = {
            "changed": self._event is not None,
            "event": self._event,
            "elapsed": list(self._elapsed),
            "current": dict(self._current) if self._current else None,
        }
        self._event = None
        return result

    def current(self, now=None):
        return dict(self._current) if self._current else None


def solid_image(color=(240, 240, 240), size=(1600, 900)) -> Image.Image:
    """生成纯色测试图像（只在内存中，不落盘）。"""
    return Image.new("RGB", size, color)


def make_service(tmp_path, **overrides) -> PreviewService:
    """构造带全套假数据源的预览服务（配置写入临时目录）。"""
    overrides.setdefault("capturer", FakeCapturer([solid_image()]))
    overrides.setdefault("ocr_chain", FakeOcrChain())
    overrides.setdefault("clipboard", FakeClipboard())
    overrides.setdefault("activity", FakeActivity())
    overrides.setdefault("apps", FakeApps())
    return PreviewService(
        str(tmp_path / "preview_config.json"),
        **overrides,
    )
