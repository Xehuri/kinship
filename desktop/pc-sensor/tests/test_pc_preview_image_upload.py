# -*- coding: utf-8 -*-
"""可选上传截图（契约 §2.1–§2.3）：配置、载荷字段、三条跳过规则与统计。

覆盖点：
1. 两项配置（``upload_images_enabled`` / ``upload_image_quality``）默认值、
   patch 持久化、大小写归一化与非法值回退默认；
2. ``preview.status.upload`` 回显配置真值（``images_enabled`` / ``image_quality``）；
3. 关闭截图时保持上一轮的纯文本载荷（绝不出现任何 ``image_*`` 字段）；
4. 只有 ``upload_enabled=true`` 时截图开关才生效；
5. ``full`` 的 base64 来自采集时编码的整图 JPEG（1280 宽），``thumb`` 与帧上
   缩略图 data URL 逐字节一致；
6. 三条跳过规则：原始图 >1 MiB、上报队列待发 >100（含组合根回调缺失/异常）、
   含 base64 的整条事件 >2 MiB；
7. ``images_enqueued`` / ``last_image_at`` 计数口径与关闭后保留。
"""

import base64
import json

import pc_sensor.preview.service as service_module
from pc_sensor.preview.capture import FULL_MAX_WIDTH, FULL_QUALITY, ScreenCapturer
from pc_sensor.preview.service import (
    DEFAULT_PREVIEW_CONFIG,
    IMAGE_SKIP_EVENT_TOO_LARGE,
    IMAGE_SKIP_QUEUE_BACKLOG,
    IMAGE_SKIP_TOO_LARGE,
    UPLOAD_IMAGE_EVENT_MAX_BYTES,
    UPLOAD_IMAGE_MAX_BYTES,
    UPLOAD_IMAGE_PENDING_LIMIT,
    PreviewService,
    build_upload_event,
)

import pc_sensor_app

from test_pc_preview_fakes import (
    FakeCapturer,
    FakeUia,
    make_service,
    solid_image,
)
from test_pc_preview_upload import PAYLOAD_FIELDS, UPLOAD_STATUS_FIELDS

WHITE = (255, 255, 255)

# 附图时追加在 21 个文本字段之后的四个截图字段（顺序固定）
IMAGE_FIELDS = ["image_mime", "image_quality", "image_bytes", "image_base64"]


class RecordingSink:
    """假投递回调：记录事件，可控制是否被接收（False = 入队失败）。"""

    def __init__(self, *, accept=True) -> None:
        self.accept = accept
        self.events: list[dict] = []

    def __call__(self, event: dict):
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


def _image_keys(payload: dict) -> list[str]:
    """payload 上所有 image_ 开头的字段（按出现顺序）。"""
    return [key for key in payload if key.startswith("image_")]


# ============================================================
# 配置
# ============================================================


def test_image_config_defaults(tmp_path):
    """默认：截图关闭、质量 full；体积/队列/事件三条上限与契约一致。"""
    service = make_service(tmp_path)

    assert DEFAULT_PREVIEW_CONFIG["upload_images_enabled"] is False
    assert DEFAULT_PREVIEW_CONFIG["upload_image_quality"] == "full"
    assert service.config["upload_images_enabled"] is False
    assert service.config["upload_image_quality"] == "full"

    assert UPLOAD_IMAGE_MAX_BYTES == 1024 * 1024
    assert UPLOAD_IMAGE_PENDING_LIMIT == 100
    assert UPLOAD_IMAGE_EVENT_MAX_BYTES == 2 * 1024 * 1024

    upload = service.status()["upload"]
    assert upload["images_enabled"] is False
    assert upload["image_quality"] == "full"


def test_image_config_patch_persists_and_normalizes(tmp_path):
    """两项配置走 preview.config.set 的 patch 并落盘；大小写归一、非法值回退默认。"""
    service = make_service(tmp_path)

    updated = service.update_config(
        {"upload_images_enabled": True, "upload_image_quality": "thumb"}
    )
    assert updated["upload_images_enabled"] is True
    assert updated["upload_image_quality"] == "thumb"

    saved = json.loads((tmp_path / "preview_config.json").read_text(encoding="utf-8"))
    assert saved["upload_images_enabled"] is True
    assert saved["upload_image_quality"] == "thumb"

    # 大小写归一化到小写枚举
    assert (
        service.update_config({"upload_image_quality": "THUMB"})["upload_image_quality"]
        == "thumb"
    )
    # 非法值回退默认 full
    for bad in ("huge", 3, "", None):
        assert (
            service.update_config({"upload_image_quality": bad})["upload_image_quality"]
            == "full"
        )
    # 非真值按关闭处理
    assert service.update_config({"upload_images_enabled": 0})["upload_images_enabled"] is False


def test_legacy_config_file_defaults_images_off(tmp_path):
    """旧配置（没有截图两项）合并到新默认值：关闭 + full。"""
    path = tmp_path / "preview_config.json"
    path.write_text(
        json.dumps({"interval_seconds": 20, "upload_enabled": True}),
        encoding="utf-8",
    )
    service = PreviewService(str(path))

    assert service.config["interval_seconds"] == 20
    assert service.config["upload_enabled"] is True
    assert service.config["upload_images_enabled"] is False
    assert service.config["upload_image_quality"] == "full"


def test_status_echoes_images_config_after_patch(tmp_path, monkeypatch):
    """补齐契约缺口：status.upload 回显截图开关与质量（配置真值，不是统计）。"""
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", None)
    sink = RecordingSink()
    service = _service(tmp_path, sink=sink)
    service.set_upload_status_provider(
        lambda: pc_sensor_app.preview_upload_status(service)
    )

    service.update_config(
        {"upload_images_enabled": True, "upload_image_quality": "thumb"}
    )
    upload = service.status()["upload"]

    assert list(upload) == UPLOAD_STATUS_FIELDS
    assert upload["images_enabled"] is True
    assert upload["image_quality"] == "thumb"
    assert upload["images_enqueued"] == 0
    assert upload["last_image_at"] == ""

    # 关闭上传后仍按配置回显（不是统计字段）
    service.update_config({"upload_enabled": False})
    upload = service.status()["upload"]
    assert upload["images_enabled"] is True
    assert upload["image_quality"] == "thumb"


# ============================================================
# 门控：关闭截图 / 只看 upload_enabled
# ============================================================


def test_images_disabled_keeps_text_only_payload(tmp_path):
    """upload_enabled 开着但截图关着：payload 仍是 22 字段，无任何 image_*。"""
    sink = RecordingSink()
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    payload = sink.events[0]["payload"]

    assert list(payload) == PAYLOAD_FIELDS
    assert _image_keys(payload) == []
    assert service.upload_stats()["images_delivered"] == 0
    assert service.upload_stats()["last_image_delivered_at"] == ""


def test_images_enabled_without_upload_does_not_deliver(tmp_path):
    """截图开关单独打开（upload_enabled 关闭）不投递一条事件。"""
    sink = RecordingSink()
    service = _service(tmp_path, sink=sink)
    service.update_config(
        {"upload_enabled": False, "upload_images_enabled": True}
    )

    assert service.capture_once("manual") is True

    assert sink.events == []
    assert service.upload_stats()["delivered"] == 0
    assert service.upload_stats()["images_delivered"] == 0


# ============================================================
# 载荷字段与 base64 来源
# ============================================================


def test_full_image_uses_captured_jpeg(tmp_path):
    """full：base64 就是采集时编码的整图 JPEG（1280 宽、质量 65）。"""
    white = solid_image(WHITE)
    sink = RecordingSink()
    service = _service(
        tmp_path,
        sink=sink,
        capturer=FakeCapturer(repeat=white),
        uia=FakeUia(text="界面文本"),
    )
    service.update_config(
        {
            "upload_enabled": True,
            "upload_images_enabled": True,
            "upload_image_quality": "full",
        }
    )

    assert service.capture_once("manual") is True
    payload = sink.events[0]["payload"]

    expected = ScreenCapturer.encode_jpeg(white, FULL_MAX_WIDTH, FULL_QUALITY)
    assert expected[:3] == b"\xff\xd8\xff", "整图必须是 JPEG 魔数开头"
    assert list(payload) == PAYLOAD_FIELDS + IMAGE_FIELDS
    assert payload["image_mime"] == "image/jpeg"
    assert payload["image_quality"] == "full"
    assert payload["image_bytes"] == len(expected)
    assert base64.b64decode(payload["image_base64"]) == expected
    # 缩略图是 800 宽的另一份编码，不能拿来充数
    frame = service.frames(1)["frames"][0]
    assert payload["image_base64"] != frame["thumb"].split(",", 1)[1]


def test_thumb_image_matches_frame_thumbnail(tmp_path):
    """thumb：base64 与帧上缩略图 data URL 完全一致（同一份 JPEG）。"""
    sink = RecordingSink()
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.update_config(
        {
            "upload_enabled": True,
            "upload_images_enabled": True,
            "upload_image_quality": "thumb",
        }
    )

    assert service.capture_once("manual") is True
    payload = sink.events[0]["payload"]
    frame = service.frames(1)["frames"][0]
    thumb = str(frame["thumb"])

    assert thumb.startswith("data:image/jpeg;base64,")
    thumb_base64 = thumb.split(",", 1)[1]
    assert payload["image_quality"] == "thumb"
    assert payload["image_mime"] == "image/jpeg"
    assert payload["image_base64"] == thumb_base64
    assert payload["image_bytes"] == len(base64.b64decode(thumb_base64))


def test_image_fields_are_inside_payload_not_event(tmp_path):
    """截图字段只在 payload 里；事件顶层仍是 type / t / t_iso / payload。"""
    sink = RecordingSink()
    service = _service(tmp_path, sink=sink)
    service.update_config({"upload_enabled": True, "upload_images_enabled": True})

    assert service.capture_once("manual") is True
    event = sink.events[0]

    assert list(event) == ["type", "t", "t_iso", "payload"]
    assert event["type"] == "pc_preview"
    serialized = json.dumps(event, ensure_ascii=False)
    assert "thumb" not in serialized
    assert "data:image" not in serialized


def test_missing_image_source_attaches_nothing(tmp_path):
    """full 却没给整图 / thumb 却没有缩略图：不附图片，也不写 image_skip。"""
    frame = {"id": "f1", "ts": "2026-11-26T15:10:07+08:00"}

    full_event = build_upload_event(
        frame, images_enabled=True, image_quality="full"
    )
    assert list(full_event["payload"]) == PAYLOAD_FIELDS
    assert _image_keys(full_event["payload"]) == []

    thumb_event = build_upload_event(
        frame, images_enabled=True, image_quality="thumb"
    )
    assert list(thumb_event["payload"]) == PAYLOAD_FIELDS


# ============================================================
# 跳过规则
# ============================================================


def test_skip_when_image_over_1_mib():
    """规则一：原始 JPEG 字节 > 1 MiB 时只写 image_skip；恰好 1 MiB 仍附图。"""
    frame = {"id": "f1", "ts": "2026-11-26T15:10:07+08:00"}
    too_big = b"\xff\xd8\xff" + b"x" * (UPLOAD_IMAGE_MAX_BYTES + 1)

    event = build_upload_event(
        frame, full_jpeg=too_big, images_enabled=True, image_quality="full"
    )
    payload = event["payload"]
    assert IMAGE_SKIP_TOO_LARGE == "截图超过 1 MiB，本次跳过"
    assert payload["image_skip"] == IMAGE_SKIP_TOO_LARGE
    assert _image_keys(payload) == ["image_skip"]
    assert list(payload) == PAYLOAD_FIELDS + ["image_skip"]

    exact = b"\xff\xd8\xff" + b"x" * (UPLOAD_IMAGE_MAX_BYTES - 3)
    event = build_upload_event(
        frame, full_jpeg=exact, images_enabled=True, image_quality="full"
    )
    assert event["payload"]["image_bytes"] == UPLOAD_IMAGE_MAX_BYTES
    assert "image_skip" not in event["payload"]


def test_skip_when_queue_backlog_over_100():
    """规则二：上报队列待发 >100 条时跳过；恰好 100 条不跳过。"""
    frame = {"id": "f2", "ts": "2026-11-26T15:10:07+08:00"}
    jpeg = b"\xff\xd8\xff" + b"y" * 1024

    event = build_upload_event(
        frame,
        full_jpeg=jpeg,
        images_enabled=True,
        pending=UPLOAD_IMAGE_PENDING_LIMIT + 1,
    )
    payload = event["payload"]
    assert IMAGE_SKIP_QUEUE_BACKLOG == "上报队列积压，本次跳过截图"
    assert payload["image_skip"] == IMAGE_SKIP_QUEUE_BACKLOG
    assert _image_keys(payload) == ["image_skip"]

    event = build_upload_event(
        frame,
        full_jpeg=jpeg,
        images_enabled=True,
        pending=UPLOAD_IMAGE_PENDING_LIMIT,
    )
    assert "image_skip" not in event["payload"]
    assert event["payload"]["image_bytes"] == len(jpeg)


def test_backlog_comes_from_status_provider(tmp_path):
    """pending 由组合根注入的回调提供；恢复后同一服务立即恢复附图。"""
    sink = RecordingSink()
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.set_upload_status_provider(lambda: {"pending": 101})
    service.update_config({"upload_enabled": True, "upload_images_enabled": True})

    assert service.capture_once("manual") is True
    payload = sink.events[0]["payload"]
    assert payload["image_skip"] == IMAGE_SKIP_QUEUE_BACKLOG
    assert "image_base64" not in payload
    # 事件照常投递，只是不带图
    assert service.upload_stats()["delivered"] == 1
    assert service.upload_stats()["images_delivered"] == 0

    service.set_upload_status_provider(lambda: {"pending": 0})
    assert service.capture_once("manual") is True
    assert "image_base64" in sink.events[1]["payload"]
    assert service.upload_stats()["images_delivered"] == 1


def test_backlog_without_provider_or_broken_provider_treated_as_zero(tmp_path):
    """没有注入回调按 0 处理；回调异常也按 0 处理（不因统计失败丢截图）。"""
    sink = RecordingSink()
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.update_config({"upload_enabled": True, "upload_images_enabled": True})

    assert service.capture_once("manual") is True
    assert "image_base64" in sink.events[0]["payload"]

    def _broken():
        raise RuntimeError("provider boom")

    service.set_upload_status_provider(_broken)
    assert service.capture_once("manual") is True
    assert "image_base64" in sink.events[1]["payload"]


def test_skip_when_event_over_2_mib(monkeypatch):
    """规则三：含 base64 的整条事件 >2 MiB 时回退为纯文本 + image_skip。

    为了单独验证这一条，把原图上限放宽到 4 MiB（跳过规则二不受影响），
    让 2 MiB 的事件体积规则成为唯一命中项。
    """
    monkeypatch.setattr(
        service_module, "UPLOAD_IMAGE_MAX_BYTES", 4 * 1024 * 1024
    )
    frame = {
        "id": "f3",
        "ts": "2026-11-26T15:10:07+08:00",
        "text": "正文" * 100,
        "text_chars": 200,
    }
    # base64 约为原始字节的 4/3：2 MiB + 1 KiB 的图编码后已超过 2 MiB
    jpeg = b"\xff\xd8\xff" + b"z" * (2 * 1024 * 1024 + 1024)

    event = build_upload_event(
        frame, full_jpeg=jpeg, images_enabled=True, image_quality="full"
    )
    payload = event["payload"]

    assert IMAGE_SKIP_EVENT_TOO_LARGE == "事件体积超过 2 MiB，本次跳过截图"
    assert payload["image_skip"] == IMAGE_SKIP_EVENT_TOO_LARGE
    assert _image_keys(payload) == ["image_skip"]
    # 文本部分原样保留（16 KiB 文本规则不变）
    assert payload["text"] == "正文" * 100
    assert len(json.dumps(event, ensure_ascii=False).encode("utf-8")) < 2 * 1024 * 1024


# ============================================================
# 统计：images_enqueued / last_image_at
# ============================================================


def test_images_enqueued_and_last_image_at(tmp_path, monkeypatch):
    """带图投递成功计一次；只投文本不计截图数。"""
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", None)
    sink = RecordingSink()
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.set_upload_status_provider(
        lambda: pc_sensor_app.preview_upload_status(service)
    )
    service.update_config({"upload_enabled": True, "upload_images_enabled": True})

    assert service.capture_once("manual") is True
    first = service.status()["upload"]
    assert first["enqueued"] == 1
    assert first["images_enqueued"] == 1
    assert first["last_image_at"]
    assert first["last_image_at"] == first["last_enqueue_at"]

    # 关掉截图后投递的纯文本帧：enqueued 继续涨，截图计数不动
    service.update_config({"upload_images_enabled": False})
    assert service.capture_once("manual") is True
    second = service.status()["upload"]
    assert second["enqueued"] == 2
    assert second["images_enqueued"] == 1
    assert second["last_image_at"] == first["last_image_at"]
    assert "image_base64" not in sink.events[1]["payload"]


def test_image_stats_survive_disable(tmp_path, monkeypatch):
    """关闭两个开关后统计保留（不清零），也不再新增带图投递。"""
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", None)
    sink = RecordingSink()
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.set_upload_status_provider(
        lambda: pc_sensor_app.preview_upload_status(service)
    )
    service.update_config({"upload_enabled": True, "upload_images_enabled": True})

    assert service.capture_once("manual") is True
    assert service.capture_once("manual") is True
    before = service.status()["upload"]
    assert before["images_enqueued"] == 2

    service.update_config({"upload_images_enabled": False, "upload_enabled": False})
    assert service.capture_once("manual") is True
    after = service.status()["upload"]

    assert len(sink.events) == 2
    assert after["enabled"] is False
    assert after["images_enabled"] is False
    assert after["images_enqueued"] == 2
    assert after["last_image_at"] == before["last_image_at"]
    assert after["enqueued"] == 2


def test_image_counter_not_incremented_when_rejected(tmp_path, monkeypatch):
    """投递被拒（sink 返回 False）时既不增加总投递数，也不增加截图数。"""
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", None)
    sink = RecordingSink(accept=False)
    service = _service(tmp_path, sink=sink, uia=FakeUia(text="界面文本"))
    service.set_upload_status_provider(
        lambda: pc_sensor_app.preview_upload_status(service)
    )
    service.update_config({"upload_enabled": True, "upload_images_enabled": True})

    assert service.capture_once("manual") is True
    upload = service.status()["upload"]

    assert upload["enqueued"] == 0
    assert upload["images_enqueued"] == 0
    assert upload["last_image_at"] == ""
    assert "上报通道未就绪" in upload["last_error"]
