# -*- coding: utf-8 -*-
"""空闲兜底双闸测试：画面变化闸（事件模式）与 idle 帧不附截图。

覆盖点：
1. 事件模式下画面没变 -> 兜底不落新帧，只推进 ``_last_capture_at``，
   ``_last_image`` / ``_last_text_hash`` / ``_pending`` 都不动，idle 触发计数 +1；
2. 画面明显变化 -> 兜底正常落一帧（trigger=idle）；
3. ``min_change_ratio = 0`` 时同一张图也照旧落帧（后门有效）；
4. ``capture_mode = "interval"`` 同一张图也照旧落帧（固定间隔不受这道闸影响）；
5. 上传 + 截图都开启时，事件模式走兜底路径（`_tick_once`）的 idle 帧不附图
   （写 ``image_skip``），窗口焦点事件帧与固定间隔模式的定时帧仍照常附图；
6. 慢变化按「最后一帧已落盘的画面」累计，累计超过阈值后才落一帧。
"""

import time

from pc_sensor.preview.service import IMAGE_SKIP_IDLE_FRAME, PreviewService
from test_pc_preview_fakes import (
    FakeCapturer,
    FakeUia,
    make_service,
    solid_image,
)

WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
DARK = (4, 4, 4)
LESS_DARK = (12, 12, 12)


class RecordingSink:
    """假投递回调：记录上传事件并一律接收。"""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def __call__(self, event: dict):
        self.events.append(event)
        return True


def _idle_service(tmp_path, capturer: FakeCapturer) -> PreviewService:
    """事件模式服务：兜底间隔 5 秒；关掉 OCR 行数门槛便于稳定出帧。"""
    service = make_service(tmp_path, capturer=capturer)
    service.update_config({"interval_seconds": 5, "ocr_min_lines": 0})
    return service


def _tick_idle(service: PreviewService) -> None:
    """把兜底间隔拉到期，并跳过画面探针，只走空闲兜底这条路径。"""
    service._last_probe_at = time.monotonic()
    service._last_capture_at = time.monotonic() - 10
    service._tick_once()


def _image_keys(payload: dict) -> list[str]:
    """payload 上所有 image_ 开头的字段（按出现顺序）。"""
    return [key for key in payload if key.startswith("image_")]


def test_idle_gate_skips_when_screen_unchanged(tmp_path):
    """画面没变：兜底不落新帧，只推进时间戳，基线与待处理触发保持不变。"""
    capturer = FakeCapturer(repeat=solid_image(WHITE))
    service = _idle_service(tmp_path, capturer)
    assert service.capture_once("app_switch", "建立基线") is True

    baseline_image = service._last_image
    baseline_hash = service._last_text_hash
    # 一个被最小间隔挡住的软触发：闸门跳过时不得把它吞掉
    service.update_config({"min_interval_seconds": 60})
    service._queue_trigger("visual_change", "画面变化 0.030")

    service._last_probe_at = time.monotonic()
    service._last_capture_at = time.monotonic() - 10
    stale_capture_at = service._last_capture_at
    service._tick_once()

    assert service.frames(10)["total"] == 1
    assert service._last_capture_at > stale_capture_at
    assert service._last_image is baseline_image
    assert service._last_text_hash == baseline_hash
    assert service._pending.get("visual_change") == "画面变化 0.030"
    triggers = {item["name"]: item["count"] for item in service.status()["triggers"]}
    assert triggers["idle"] == 1
    assert "画面没有明显变化" in service._last_capture_error


def test_idle_gate_captures_when_screen_changed(tmp_path):
    """画面明显变化：兜底正常落一帧，trigger=idle。"""
    capturer = FakeCapturer(repeat=solid_image(WHITE))
    service = _idle_service(tmp_path, capturer)
    assert service.capture_once("app_switch", "建立基线") is True
    capturer.repeat = solid_image(BLACK)

    _tick_idle(service)

    frames = service.frames(5)["frames"]
    assert len(frames) == 2
    assert frames[0]["trigger"] == "idle"
    assert frames[0]["trigger_detail"] == "空闲兜底"
    assert frames[0]["change_ratio"] >= 0.02


def test_zero_change_threshold_keeps_idle_capture(tmp_path):
    """``min_change_ratio = 0`` 等于关掉闸门：同一张图也照旧落帧。"""
    capturer = FakeCapturer(repeat=solid_image(WHITE))
    service = _idle_service(tmp_path, capturer)
    assert service.capture_once("app_switch", "建立基线") is True
    service.update_config({"min_change_ratio": 0})

    _tick_idle(service)

    frames = service.frames(5)["frames"]
    assert len(frames) == 2
    assert frames[0]["trigger"] == "idle"
    assert frames[0]["change_ratio"] == 0.0


def test_interval_mode_ignores_change_gate(tmp_path):
    """固定间隔模式是用户明确要求的定时采集，不受画面变化闸影响。"""
    capturer = FakeCapturer(repeat=solid_image(WHITE))
    service = _idle_service(tmp_path, capturer)
    assert service.capture_once("app_switch", "建立基线") is True
    service.update_config({"capture_mode": "interval"})
    service._last_capture_at = time.monotonic() - 10

    service._tick_once()

    frames = service.frames(5)["frames"]
    assert len(frames) == 2
    assert frames[0]["trigger"] == "idle"
    assert frames[0]["trigger_detail"] == "固定间隔采集"
    assert frames[0]["change_ratio"] == 0.0


def test_idle_frame_upload_omits_image(tmp_path):
    """事件模式兜底路径：idle 帧不附图（写 image_skip），事件帧仍带图。"""
    sink = RecordingSink()
    capturer = FakeCapturer(repeat=solid_image(WHITE))
    service = make_service(
        tmp_path, capturer=capturer, uia=FakeUia(text="界面文本")
    )
    service.update_config(
        {
            "interval_seconds": 5,
            "ocr_min_lines": 0,
            "upload_enabled": True,
            "upload_images_enabled": True,
        }
    )
    service.set_upload_sink(sink)

    # 窗口焦点帧（事件帧）照常带截图
    assert service.capture_once("window_focus", "标题变化") is True
    window_payload = sink.events[0]["payload"]
    assert window_payload["trigger"] == "window_focus"
    assert bool(window_payload.get("image_base64")) is True
    assert "image_skip" not in window_payload

    # 空闲兜底帧：走 _tick_once 的兜底检查点路径，画面确实变了（能落帧），但不附图
    capturer.repeat = solid_image(BLACK)
    _tick_idle(service)
    idle_payload = sink.events[1]["payload"]
    assert idle_payload["trigger"] == "idle"
    assert idle_payload["trigger_detail"] == "空闲兜底"
    assert "image_base64" not in idle_payload
    assert idle_payload["image_skip"] == IMAGE_SKIP_IDLE_FRAME
    assert _image_keys(idle_payload) == ["image_skip"]
    # 只有事件帧计入截图投递
    assert service.upload_stats()["images_delivered"] == 1


def test_interval_mode_frames_keep_image(tmp_path):
    """固定间隔模式的定时帧不是兜底检查点：上传 + 截图开启时照常附图。"""
    sink = RecordingSink()
    capturer = FakeCapturer(repeat=solid_image(WHITE))
    service = make_service(
        tmp_path, capturer=capturer, uia=FakeUia(text="界面文本")
    )
    service.update_config(
        {
            "capture_mode": "interval",
            "interval_seconds": 5,
            "ocr_min_lines": 0,
            "upload_enabled": True,
            "upload_images_enabled": True,
        }
    )
    service.set_upload_sink(sink)
    service._last_capture_at = time.monotonic() - 10

    service._tick_once()

    frame = service.frames(5)["frames"][0]
    assert frame["trigger"] == "idle"
    assert frame["trigger_detail"] == "固定间隔采集"
    payload = sink.events[0]["payload"]
    assert payload["trigger"] == "idle"
    assert bool(payload.get("image_base64")) is True
    assert "image_skip" not in payload
    assert service.upload_stats()["images_delivered"] == 1


def test_idle_gate_accumulates_slow_changes(tmp_path):
    """慢变化按最后一帧已落盘的画面累计，累计超过阈值后才落一帧。"""
    capturer = FakeCapturer([solid_image(DARK), solid_image(LESS_DARK)])
    service = _idle_service(tmp_path, capturer)
    service._last_image = solid_image(BLACK)  # 已落盘的基线：纯黑

    _tick_idle(service)  # 4/255 ≈ 0.0157 低于默认阈值 0.02 -> 跳过
    assert service.frames(5)["total"] == 0
    assert service._last_image.getpixel((0, 0)) == BLACK

    _tick_idle(service)  # 相对基线累计 12/255 ≈ 0.047 -> 落帧
    frames = service.frames(5)["frames"]
    assert len(frames) == 1
    assert frames[0]["trigger"] == "idle"
    assert frames[0]["change_ratio"] > 0.02
