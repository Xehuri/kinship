# -*- coding: utf-8 -*-
"""可选上传（契约 §2）：默认关闭、逐帧投递、payload 体积与状态字段。

覆盖点：
1. 默认值：``upload_enabled=false``、``ocr_min_chars=0``、``ocr_min_lines=7``；
2. 关闭时不投递（sink 一次都不被调用）；
3. 打开后每成功存一帧投递一次，事件形状 ``{type, t, t_iso, payload}``；
4. 去重命中不投递；
5. sink 抛异常不影响存帧，也不写 ``last_error``；
6. sink 返回 False 记 ``last_error``，成功投递后清空；
7. payload 只有文本与元数据，绝不含缩略图/JPEG/base64；
8. 单条事件 ≤16 KiB，超长正文逐轮截断并置 ``truncated=true``；
9. ``preview.status.upload`` 六个字段与数据来源（组合根拼装）；
10. 关闭开关后统计保留（不清零）；
11. manager ``enqueue_preview`` / ``upload_stats`` 与上报队列批次结果回调。
"""

import json
import time

from pc_sensor.manager import SensorManager
from pc_sensor.uploader import Uploader

import pc_sensor_app

from pc_sensor.preview.service import (
    DEFAULT_PREVIEW_CONFIG,
    MIN_UIA_CHARS,
    PRIVACY_NOTICE,
    UPLOAD_EVENT_MAX_BYTES,
    UPLOAD_TEXT_MAX_CHARS,
    build_upload_event,
    frame_summary,
)
from test_pc_preview_fakes import (
    FakeCapturer,
    FakeOcrChain,
    FakeUia,
    make_service,
    solid_image,
)

WHITE = (255, 255, 255)
GRAY = (128, 128, 128)

# 契约 §2.2 的 payload 字段（顺序固定；frame_id 是全局唯一 uid，frame_local_id 是短号）
PAYLOAD_FIELDS = [
    "frame_id",
    "frame_local_id",
    "ts",
    "process",
    "title",
    "url",
    "trigger",
    "trigger_detail",
    "text_source",
    "text",
    "text_chars",
    "ocr_engine",
    "ocr_text",
    "ocr_ms",
    "ocr_skip",
    "elements",
    "change_ratio",
    "aligned",
    "deduped_hits",
    "width",
    "height",
    "truncated",
]

# 契约 §2.3 的 upload 状态字段（顺序固定；配置回显在前，截图统计两字段在末尾追加）
UPLOAD_STATUS_FIELDS = [
    "enabled",
    "images_enabled",
    "image_quality",
    "enqueued",
    "pending",
    "last_enqueue_at",
    "last_upload_at",
    "last_error",
    "images_enqueued",
    "last_image_at",
]


class FakeSink:
    """假投递回调：记录事件、可控制返回值或抛异常。"""

    def __init__(self, *, accept=True, raises=False) -> None:
        self.accept = accept
        self.raises = raises
        self.events: list[dict] = []

    def __call__(self, event: dict):
        if self.raises:
            raise RuntimeError("sink boom")
        self.events.append(event)
        return self.accept


def _service(tmp_path, sink=None, **overrides):
    """构造带假数据源的预览服务；默认关掉行数门槛便于稳定出帧。"""
    overrides.setdefault("capturer", FakeCapturer(repeat=solid_image(WHITE)))
    service = make_service(tmp_path, **overrides)
    service.update_config({"ocr_min_lines": 0})
    if sink is not None:
        service.set_upload_sink(sink)
    return service


# ============================================================
# 默认值
# ============================================================


def test_upload_defaults_off_with_new_ocr_gates(tmp_path):
    """默认：上传关闭；OCR 触发默认 0 字 / 7 行。"""
    # 这里不用 _service 助手的门槛覆盖，直接看出厂默认
    service = make_service(tmp_path)

    assert DEFAULT_PREVIEW_CONFIG["upload_enabled"] is False
    assert DEFAULT_PREVIEW_CONFIG["ocr_min_chars"] == MIN_UIA_CHARS == 0
    assert DEFAULT_PREVIEW_CONFIG["ocr_min_lines"] == 7
    assert service.config["upload_enabled"] is False
    assert service.status()["ocr"]["trigger"] == {
        "mode": "auto",
        "min_chars": 0,
        "min_lines": 7,
        "force_processes": [],
    }


def test_privacy_notice_mentions_optional_upload():
    """隐私说明必须同时讲清「默认只存本机」与「可选上传只传文本与元数据」。"""
    assert "默认只保存在本机内存" in PRIVACY_NOTICE
    assert "不上传截图或缩略图" in PRIVACY_NOTICE


# ============================================================
# 投递门控
# ============================================================


def test_upload_disabled_never_delivers(tmp_path):
    """开关关闭：即使配了 sink 也不投递，统计保持 0。"""
    sink = FakeSink()
    service = _service(tmp_path, sink=sink)

    assert service.capture_once("manual") is True
    assert service.capture_once("manual") is True

    assert sink.events == []
    stats = service.upload_stats()
    assert stats["enabled"] is False
    assert stats["delivered"] == 0
    assert stats["last_delivered_at"] == ""


def test_upload_enabled_without_sink_is_noop(tmp_path):
    """没有注入 sink 时打开开关也不报错、不计数。"""
    service = _service(tmp_path)
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    assert service.upload_stats()["delivered"] == 0
    assert service.upload_stats()["last_error"] == ""


def test_upload_delivers_one_event_per_saved_frame(tmp_path):
    """打开后每成功存一帧投递一次，事件形状与帧一致。"""
    sink = FakeSink()
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    assert service.capture_once("manual") is True

    assert len(sink.events) == 2
    frames = list(reversed(service.frames(5)["frames"]))  # 存帧顺序（旧 -> 新）
    assert frames[0]["id"] != frames[1]["id"]
    for event, frame in zip(sink.events, frames):
        assert event["type"] == "pc_preview"
        assert len(event["t"].split(":")) == 3
        assert event["t_iso"] == frame["ts"]
        assert event["payload"]["frame_id"] == frame["uid"]
        assert event["payload"]["frame_local_id"] == frame["id"]
        assert event["payload"]["ts"] == frame["ts"]
        assert event["payload"]["trigger"] == "manual"
        assert set(event["payload"]) == set(PAYLOAD_FIELDS)
        assert "thumb" not in event["payload"]

    stats = service.upload_stats()
    assert stats["delivered"] == 2
    assert stats["last_delivered_at"]


def test_upload_skips_deduped_frames(tmp_path):
    """去重命中（只把触发挂到上一帧）不投递。"""
    sink = FakeSink()
    capturer = FakeCapturer([solid_image(WHITE), solid_image(GRAY)])
    service = _service(
        tmp_path,
        sink=sink,
        capturer=capturer,
        uia=FakeUia(text="同一段文本"),
        ocr_chain=FakeOcrChain(text=""),
    )
    service.update_config({"upload_enabled": True})

    assert service.capture_once("visual_change") is True
    # 文本没变 -> 去重命中：不存新帧，capture_once 返回 False
    assert service.capture_once("visual_change") is False

    assert service.frames(5)["total"] == 1
    assert service.status()["counters"]["deduped_frames"] == 1
    assert len(sink.events) == 1
    assert service.upload_stats()["delivered"] == 1


def test_upload_sink_exception_does_not_block_frame(tmp_path):
    """sink 抛异常：只记日志，帧照常保存，也不把异常写进 last_error。"""
    sink = FakeSink(raises=True)
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True

    assert service.frames(5)["total"] == 1
    assert service.history()["frames"][0]["id"].startswith("f")
    stats = service.upload_stats()
    assert stats["delivered"] == 0
    assert stats["last_error"] == ""


def test_upload_sink_false_records_error_and_success_clears_it(tmp_path):
    """sink 返回 False 记 last_error；下一次投递成功清空。"""
    sink = FakeSink(accept=False)
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    stats = service.upload_stats()
    assert stats["delivered"] == 0
    assert "上报通道未就绪" in stats["last_error"]

    sink.accept = True
    assert service.capture_once("manual") is True
    stats = service.upload_stats()
    assert stats["delivered"] == 1
    assert stats["last_error"] == ""


# ============================================================
# payload 字段与体积
# ============================================================


def test_upload_payload_fields_and_no_image(tmp_path):
    """payload 只有文本与元数据：字段齐、字数自洽、绝不含图像。"""
    sink = FakeSink()
    service = _service(
        tmp_path,
        sink=sink,
        uia=FakeUia(text="", app="chrome.exe", title="示例页面"),
        ocr_chain=FakeOcrChain(text="屏幕上的正文"),
    )
    service.update_config({"upload_enabled": True, "ocr_min_lines": 0})

    assert service.capture_once("app_switch", "Code.exe → chrome.exe") is True
    event = sink.events[0]
    payload = event["payload"]

    assert list(payload) == PAYLOAD_FIELDS
    assert payload["process"] == "chrome.exe"
    assert payload["title"] == "示例页面"
    assert payload["url"] == "https://example.com/page"
    assert payload["trigger"] == "app_switch"
    assert payload["trigger_detail"] == "Code.exe → chrome.exe"
    assert payload["text_source"] == "ocr"
    assert payload["text"] == "屏幕上的正文"
    assert payload["text_chars"] == len(payload["text"])
    assert payload["ocr_engine"] == "fake-ocr"
    assert payload["ocr_text"] == "屏幕上的正文"
    assert payload["ocr_ms"] == 7
    assert payload["ocr_skip"] == ""
    assert payload["elements"] == 2
    assert isinstance(payload["change_ratio"], float)
    assert payload["aligned"] is True
    assert payload["deduped_hits"] == 0
    assert payload["width"] == 1600
    assert payload["height"] == 900
    assert payload["truncated"] is False

    serialized = json.dumps(event, ensure_ascii=False)
    for forbidden in ("thumb", "data:image", "/9j/", "base64"):
        assert forbidden not in serialized


def test_upload_payload_truncated_to_fit_16_kib():
    """4000 字中文正文 + 4000 字 OCR 正文：序列化超 16 KiB 时继续收缩并置 truncated。"""
    frame = {
        "id": "f42",
        "ts": "2026-11-25T11:26:21+08:00",
        "process": "chrome.exe",
        "title": "很长的窗口标题" * 40,
        "trigger": "app_switch",
        "trigger_detail": "Code.exe → chrome.exe",
        "text_source": "hybrid",
        "text": "正" * 4000,
        "text_chars": 4000,
        "aligned": True,
        "deduped_hits": 0,
        "change_ratio": 0.0312,
        "width": 1920,
        "height": 1080,
        "uia": {"url": "https://example.com/" + "x" * 500, "elements": 128},
        "ocr": {"engine": "winsdk", "ms": 25, "text": "文" * 4000},
        "ocr_skip": "",
    }

    event = build_upload_event(frame)

    size = len(json.dumps(event, ensure_ascii=False).encode("utf-8"))
    payload = event["payload"]
    assert size <= UPLOAD_EVENT_MAX_BYTES, f"单条事件过大: {size} 字节"
    assert payload["truncated"] is True
    assert len(payload["text"]) <= UPLOAD_TEXT_MAX_CHARS
    assert len(payload["ocr_text"]) <= UPLOAD_TEXT_MAX_CHARS
    assert payload["text_chars"] == len(payload["text"])
    assert payload["text"].startswith("正")
    assert payload["ocr_text"].startswith("文")


def test_upload_payload_short_text_is_untouched():
    """短文本不触发截断，truncated 保持 false。"""
    event = build_upload_event({"id": "f1", "ts": "2026-11-25T10:00:00+08:00"})

    payload = event["payload"]
    assert payload["text"] == ""
    assert payload["ocr_text"] == ""
    assert payload["truncated"] is False
    assert event["type"] == "pc_preview"


def test_build_upload_event_tolerates_missing_fields():
    """纯函数对缺失/异常字段降级为空值，不抛异常。"""
    event = build_upload_event({})
    payload = event["payload"]

    assert list(payload) == PAYLOAD_FIELDS
    assert payload["frame_id"] == ""
    assert payload["change_ratio"] == 0.0
    assert event["t_iso"]
    assert len(event["t"].split(":")) == 3


# ============================================================
# status.upload（组合根拼装）
# ============================================================


class _FakeUploadStatsManager:
    """假管理器：只提供 upload_stats 与 enqueue_preview（组合根统计用）。"""

    def __init__(self, *, pending=0, last_upload_at="", last_error="", accept=True):
        self.pending = pending
        self.last_upload_at = last_upload_at
        self.last_error = last_error
        self.accept = accept
        self.events: list[dict] = []

    def upload_stats(self):
        return {
            "pending": self.pending,
            "last_upload_at": self.last_upload_at,
            "last_error": self.last_error,
        }

    def enqueue_preview(self, event):
        self.events.append(event)
        return self.accept


def test_status_upload_block_has_contract_fields(tmp_path, monkeypatch):
    """status.upload 八个字段齐全（含截图两项），数据来自预览统计 + 上报队列统计。"""
    manager = _FakeUploadStatsManager(
        pending=2, last_upload_at="2026-11-25T11:30:00+08:00"
    )
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", manager)
    sink = FakeSink()
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.set_upload_status_provider(lambda: pc_sensor_app.preview_upload_status(service))
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    upload = service.status()["upload"]

    assert list(upload) == UPLOAD_STATUS_FIELDS
    assert upload["enabled"] is True
    assert upload["enqueued"] == 1
    assert upload["pending"] == 2
    assert upload["last_enqueue_at"]
    assert upload["last_upload_at"] == "2026-11-25T11:30:00+08:00"
    assert upload["last_error"] == ""


def test_status_upload_prefers_send_error(tmp_path, monkeypatch):
    """上报队列的发送失败原因优先于预览投递失败原因显示。"""
    manager = _FakeUploadStatsManager(last_error="预览数据上报失败，等待重试")
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", manager)
    sink = FakeSink(accept=False)
    service = _service(tmp_path, sink=sink)
    service.set_upload_status_provider(lambda: pc_sensor_app.preview_upload_status(service))
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    upload = service.status()["upload"]

    assert upload["last_error"] == "预览数据上报失败，等待重试"


def test_status_upload_without_provider_keeps_config_fields(tmp_path):
    """没有组合根注入时只有开关与配置回显（桌面端按缺字段给安全默认）。"""
    service = _service(tmp_path)
    service.update_config({"upload_enabled": True})

    upload = service.status()["upload"]

    assert upload == {
        "enabled": True,
        "images_enabled": False,
        "image_quality": "full",
    }


def test_upload_stats_survive_disable(tmp_path):
    """关闭开关后统计保留（不清零），也不再新增投递。"""
    sink = FakeSink()
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.set_upload_status_provider(lambda: pc_sensor_app.preview_upload_status(service))
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    assert service.capture_once("manual") is True
    before = service.status()["upload"]
    assert before["enqueued"] == 2

    service.update_config({"upload_enabled": False})
    assert service.capture_once("manual") is True

    after = service.status()["upload"]
    assert after["enabled"] is False
    assert after["enqueued"] == 2
    assert after["last_enqueue_at"] == before["last_enqueue_at"]
    assert len(sink.events) == 2


def test_upload_enabled_patch_persists(tmp_path):
    """upload_enabled 走 preview.config.set 的 patch 并落盘。"""
    service = _service(tmp_path)

    updated = service.update_config({"upload_enabled": True})
    assert updated["upload_enabled"] is True

    saved = json.loads((tmp_path / "preview_config.json").read_text(encoding="utf-8"))
    assert saved["upload_enabled"] is True

    assert service.update_config({"upload_enabled": 0})["upload_enabled"] is False


# ============================================================
# manager：enqueue_preview / upload_stats / 批次结果
# ============================================================


def _make_manager(tmp_path) -> SensorManager:
    """最小配置的 SensorManager（没有上报目标，不会触发网络）。"""
    path = tmp_path / "pc_sensor_config.json"
    path.write_text(
        json.dumps({"enabled": False, "window_enabled": False, "idle_enabled": False}),
        encoding="utf-8",
    )
    return SensorManager(config_path=str(path))


class _FakeQueue:
    """假上报队列：可控制 destination_configured 与缓冲大小。"""

    def __init__(self, *, configured=True, size=0) -> None:
        self.destination_configured = configured
        self.buffer_size = size
        self.events: list[dict] = []

    def enqueue(self, data):
        self.events.append(data)
        self.buffer_size += 1


def test_manager_enqueue_preview_requires_destination(tmp_path):
    """未配置上报目标时 enqueue_preview 返回 False 并记可展示的原因。"""
    manager = _make_manager(tmp_path)
    queue = _FakeQueue(configured=False)
    manager.uploader = queue

    accepted = manager.enqueue_preview({"type": "pc_preview", "payload": {}})

    assert accepted is False
    assert queue.events == []
    stats = manager.upload_stats()
    assert stats["pending"] == 0
    assert "未配置上报服务器地址" in stats["last_error"]


def test_manager_enqueue_preview_pushes_into_queue(tmp_path):
    """配置了上报目标后入队成功，pending 来自队列缓冲大小。"""
    manager = _make_manager(tmp_path)
    queue = _FakeQueue(configured=True, size=3)
    manager.uploader = queue
    event = {"type": "pc_preview", "t": "11:26:21", "t_iso": "x", "payload": {}}

    assert manager.enqueue_preview(event) is True
    assert queue.events == [event]
    assert manager.upload_stats()["pending"] == 4


def test_manager_enqueue_preview_swallows_queue_exception(tmp_path):
    """队列异常只记原因并返回 False，不抛异常。"""

    class _BrokenQueue(_FakeQueue):
        def enqueue(self, data):
            raise RuntimeError("queue boom")

    manager = _make_manager(tmp_path)
    manager.uploader = _BrokenQueue()

    assert manager.enqueue_preview({"type": "pc_preview"}) is False
    assert "入队异常" in manager.upload_stats()["last_error"]


def test_manager_upload_batch_tracks_via_callback(tmp_path):
    """含预览事件的批次：成功记时间并清错，失败记原因；其它批次不参与。"""
    manager = _make_manager(tmp_path)
    preview_event = {"type": "pc_preview", "payload": {}}

    manager._on_upload_batch([preview_event], False)
    stats = manager.upload_stats()
    assert stats["last_upload_at"] == ""
    assert stats["last_error"] == "预览数据上报失败，等待重试"

    manager._on_upload_batch([preview_event], True)
    stats = manager.upload_stats()
    assert stats["last_upload_at"]
    assert stats["last_error"] == ""

    manager._on_upload_batch([{"type": "pc_window", "payload": {}}], False)
    assert manager.upload_stats()["last_error"] == ""


def test_uploader_reports_batch_result_to_callback(monkeypatch):
    """Uploader.flush 把批次与结果交给回调（含预览批次由上层自行判断）。"""
    monkeypatch.setattr(Uploader, "_login", lambda self: True)
    seen: list[tuple[list[dict], bool]] = []

    def _on_result(batch, sent):
        seen.append((batch, sent))

    up = Uploader(
        "https://example.invalid",
        "u",
        "p",
        "agent",
        on_batch_result=_on_result,
    )
    up._token = "tok"
    up._token_expiry = time.monotonic() + 3600
    up.enqueue({"type": "pc_preview"})

    up._send_batch = lambda batch: True
    up.flush()
    assert seen[0][1] is True
    assert seen[0][0] == [{"type": "pc_preview"}]

    seen.clear()
    up.enqueue({"type": "pc_preview"})
    up._send_batch = lambda batch: False
    up.flush()
    assert seen[0][1] is False


# ============================================================
# 组合根：pc_sensor_app 的 sink 与状态拼装
# ============================================================


def test_app_sink_without_manager_returns_false(monkeypatch):
    """管理器尚未创建时 sink 返回 False，不抛异常。"""
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", None)

    assert pc_sensor_app.preview_upload_sink({"type": "pc_preview"}) is False


def test_app_sink_swallows_manager_exception(monkeypatch):
    """管理器投递抛异常时 sink 返回 False，不影响预览采集。"""

    class _BrokenManager:
        def enqueue_preview(self, event):
            raise RuntimeError("boom")

    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", _BrokenManager())

    assert pc_sensor_app.preview_upload_sink({"type": "pc_preview"}) is False


def test_app_sink_forwards_event_to_manager(monkeypatch):
    """正常路径：sink 把事件原样交给 manager.enqueue_preview。"""
    manager = _FakeUploadStatsManager()
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", manager)
    event = {"type": "pc_preview", "payload": {"frame_id": "f1"}}

    assert pc_sensor_app.preview_upload_sink(event) is True
    assert manager.events == [event]


def test_app_sink_reports_false_when_manager_rejects(monkeypatch):
    """manager 明确拒绝（未配置上报目标）时 sink 返回 False。"""
    manager = _FakeUploadStatsManager(accept=False)
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", manager)

    assert pc_sensor_app.preview_upload_sink({"type": "pc_preview"}) is False


def test_app_wiring_delivers_into_manager_queue(tmp_path, monkeypatch):
    """组合根真实接线：预览 sink -> manager.enqueue_preview -> 真实 Uploader 缓冲。"""
    manager = _make_manager(tmp_path)
    # 真实 Uploader：静态 Token 不触发网络，只验证入队与队列计数
    manager.uploader = Uploader(
        "https://example.invalid", "", "", "agent", auth_token="static-token"
    )
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", manager)
    service = _service(
        tmp_path,
        sink=pc_sensor_app.preview_upload_sink,
        uia=FakeUia(text="界面文本"),
    )
    service.set_upload_status_provider(lambda: pc_sensor_app.preview_upload_status(service))
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    upload = service.status()["upload"]

    assert manager.uploader.buffer_size == 1
    with manager.uploader._lock:
        assert manager.uploader._buffer[0]["type"] == "pc_preview"
    assert upload["enqueued"] == 1
    assert upload["pending"] == 1
    assert upload["last_enqueue_at"]
    assert upload["last_upload_at"] == ""
    assert upload["last_error"] == ""


def test_app_wiring_reports_missing_destination(tmp_path, monkeypatch):
    """没有上报目标时：不投递、不发请求，last_error 给出中文原因。"""
    manager = _make_manager(tmp_path)  # 真实 Uploader，未配置 server_url
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", manager)
    service = _service(
        tmp_path,
        sink=pc_sensor_app.preview_upload_sink,
        uia=FakeUia(text="界面文本"),
    )
    service.set_upload_status_provider(lambda: pc_sensor_app.preview_upload_status(service))
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    upload = service.status()["upload"]

    assert manager.uploader.buffer_size == 0
    assert upload["enqueued"] == 0
    assert upload["pending"] == 0
    assert "未配置上报服务器地址" in upload["last_error"]


def test_frame_summary_unchanged_by_upload():
    """上传不改变帧摘要字段（守线：摘要仍不含 thumb/正文）。"""
    summary = frame_summary({})

    assert "thumb" not in summary
    assert "upload" not in summary
