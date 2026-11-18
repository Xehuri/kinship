# -*- coding: utf-8 -*-
"""本地数据预览测试替身：假抓屏 / 假 UIA / 假 OCR / 假剪贴板 / 假活跃度 / 假应用源。"""

from PIL import Image

from pc_sensor.preview.capture import ScreenCapturer
from pc_sensor.preview.ocr import OCRResult
from pc_sensor.preview.service import PreviewService
from pc_sensor.preview.uia import UiaNode, UiaSnapshot


class FakeCapturer:
    """假截屏器：按序返回预置图像，可选重复同一帧（探针/多点采集用）。

    ``images`` 耗尽后若设置了 ``repeat``，每次 grab 都返回该图的新副本；
    否则返回 None（模拟抓不到屏幕）。
    """

    engine = "fake"
    detail = ""
    available = True

    def __init__(self, images=None, repeat=None) -> None:
        self.images = list(images or [])
        self.repeat = repeat
        self.grab_calls = 0
        self.closed = False

    def grab(self):
        self.grab_calls += 1
        if self.images:
            return self.images.pop(0)
        if self.repeat is not None:
            return self.repeat.copy()
        return None

    change_ratio = staticmethod(ScreenCapturer.change_ratio)
    encode_jpeg = staticmethod(ScreenCapturer.encode_jpeg)
    to_data_url = staticmethod(ScreenCapturer.to_data_url)

    def close(self) -> None:
        self.closed = True


class FakeOcrChain:
    """假 OCR 链：按预置文本 / 错误返回结果，可观测调用参数与选择状态。"""

    DEFAULT_ENGINES = [
        {"id": "auto", "label": "自动（优先系统 OCR）", "available": True, "detail": "", "lang": ""},
        {"id": "winsdk", "label": "Windows 系统 OCR", "available": True, "detail": "", "lang": ""},
        {"id": "tesseract", "label": "Tesseract", "available": True, "detail": "", "lang": ""},
        {"id": "rapidocr", "label": "RapidOCR（离线 PP-OCR，更准但更慢）", "available": False, "detail": "未安装", "lang": ""},
        {"id": "off", "label": "关闭 OCR", "available": True, "detail": "", "lang": ""},
    ]

    def __init__(self, text: str = "屏幕文本", error: str = "", truncated: bool = False) -> None:
        self.text = text
        self.error = error
        self.truncated = truncated
        self.calls = 0
        self.call_args: list[dict] = []
        self.selected = "auto"
        self.closed = False
        self._available = True

    @property
    def available(self) -> bool:
        return self._available

    def set_selected(self, name: str) -> None:
        self.selected = str(name or "auto")

    def engines(self):
        return [dict(item) for item in self.DEFAULT_ENGINES]

    def status(self):
        return {
            "available": self._available,
            "engine": "fake-ocr",
            "selected": self.selected,
            "detail": "",
            "engines": self.engines(),
        }

    def recognize(self, image, *, lang: str = "", scale: float = 0.0) -> OCRResult:
        self.calls += 1
        self.call_args.append(
            {
                "type": type(image).__name__,
                "size": getattr(image, "size", None),
                "lang": lang,
                "scale": scale,
            }
        )
        if self.error:
            return OCRResult(engine="fake-ocr", error=self.error)
        return OCRResult(
            text=self.text,
            engine="fake-ocr",
            ms=7,
            lang="zh-Hans",
            truncated=self.truncated,
        )

    def close(self) -> None:
        self.closed = True


class FakeUia:
    """假 UI Automation 读取器：返回预置快照，可模拟不可用 / 异常 / 超时。"""

    engine = "fake-uia"

    def __init__(
        self,
        nodes=None,
        text: str = "可访问性树文本：设置页 / 数据预览 / 采集开关",
        *,
        available: bool = True,
        detail: str = "",
        error: str = "",
        url: str = "https://example.com/page",
        app: str = "chrome.exe",
        title: str = "示例页面",
        hwnd: int = 1234,
        window_rect=None,
        probe_raises: bool = False,
        read_raises: bool = False,
    ) -> None:
        self.nodes = list(nodes or [])
        self.text = text
        self._available = bool(available)
        self.detail = detail
        self.error = error
        self.url = url
        self.app = app
        self.title = title
        self.hwnd = hwnd
        self.window_rect = window_rect
        self.probe_raises = probe_raises
        self.read_raises = read_raises
        self.read_calls = 0
        self.probe_calls = 0
        self.read_hwnds: list[int] = []
        self.closed = False

    @property
    def available(self) -> bool:
        return self._available

    def probe(self) -> dict:
        self.probe_calls += 1
        if self.probe_raises:
            raise RuntimeError("probe boom")
        if not self._available:
            return {}
        return {"hwnd": self.hwnd, "process": self.app, "title": self.title}

    def read(self, *, hwnd: int = 0, app: str = "", title: str = "") -> UiaSnapshot:
        self.read_calls += 1
        self.read_hwnds.append(int(hwnd or 0))
        if self.read_raises:
            raise RuntimeError("read boom")
        nodes = list(self.nodes)
        if not nodes:
            nodes = [
                UiaNode(role="Window", name=self.title, value="", rect=(0, 0, 1600, 900), depth=0),
                UiaNode(role="Document", name="正文", value=self.url, rect=(0, 80, 1600, 900), depth=1),
            ]
        return UiaSnapshot(
            app=self.app,
            title=self.title,
            url=self.url,
            hwnd=int(hwnd or self.hwnd),
            window_rect=self.window_rect,
            nodes=nodes,
            text=self.text,
            text_hash="abc123",
            chars=len(self.text),
            truncated=False,
            elapsed_ms=12,
            error=self.error,
        )

    def snapshot_dict(self, snapshot: UiaSnapshot, *, nodes_limit: int = 0) -> dict:
        nodes = snapshot.nodes if nodes_limit <= 0 else snapshot.nodes[:nodes_limit]
        return {
            "app": snapshot.app,
            "title": snapshot.title,
            "url": snapshot.url,
            "hwnd": snapshot.hwnd,
            "window_rect": list(snapshot.window_rect) if snapshot.window_rect else None,
            "elements": len(snapshot.nodes),
            "chars": snapshot.chars,
            "truncated": snapshot.truncated,
            "elapsed_ms": snapshot.elapsed_ms,
            "text_hash": snapshot.text_hash,
            "error": snapshot.error,
            "text": snapshot.text,
            "nodes": [
                {
                    "role": node.role,
                    "name": node.name,
                    "value": node.value,
                    "rect": list(node.rect) if node.rect else None,
                    "depth": node.depth,
                }
                for node in nodes
            ],
        }

    def close(self) -> None:
        self.closed = True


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


class FakeWindows:
    """假窗口枚举器：返回预置窗口列表，可模拟不可用 / 异常（preview.windows）。"""

    def __init__(self, windows=None, *, available=True, detail="", error="") -> None:
        self.windows = list(windows or [])
        self._available = bool(available)
        self.detail_text = str(detail)
        self.error = str(error)
        self.calls = 0
        self.limits: list[int] = []

    def list(self, limit=20):
        self.calls += 1
        self.limits.append(int(limit))
        if self.error:
            raise RuntimeError(self.error)
        if not self._available:
            return {"available": False, "detail": self.detail_text, "windows": []}
        return {
            "available": True,
            "detail": self.detail_text,
            "windows": [dict(item) for item in self.windows[: int(limit)]],
        }


def fake_window(hwnd: int, title: str, process: str, pid: int) -> dict:
    """构造一条窗口条目（字段顺序与契约 §1.4 一致）。"""
    return {"hwnd": hwnd, "title": title, "process": process, "pid": pid}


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
    overrides.setdefault("uia", FakeUia())
    overrides.setdefault("windows", FakeWindows())
    return PreviewService(
        str(tmp_path / "preview_config.json"),
        **overrides,
    )
