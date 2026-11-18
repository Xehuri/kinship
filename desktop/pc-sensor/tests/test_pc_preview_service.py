# -*- coding: utf-8 -*-
"""预览服务：配置持久化/夹紧、生命周期幂等与快照形状。"""

import json

from pc_sensor.preview.capture import DEFAULT_MIN_CHANGE_RATIO
from pc_sensor.preview.service import (
    DEFAULT_PREVIEW_CONFIG,
    PRIVACY_NOTICE,
    PreviewService,
)
from test_pc_preview_fakes import (
    FakeActivity,
    FakeApps,
    FakeCapturer,
    FakeClipboard,
    FakeOcrChain,
    make_service,
    solid_image,
)


def _config_path(tmp_path):
    return tmp_path / "preview_config.json"


def test_default_config_values(tmp_path):
    service = make_service(tmp_path)
    config = service.config
    assert config == DEFAULT_PREVIEW_CONFIG
    assert config["enabled"] is True
    assert config["interval_seconds"] == 20
    assert config["min_change_ratio"] == DEFAULT_MIN_CHANGE_RATIO
    assert config["max_frames"] == 20
    assert config["max_clipboard"] == 30
    assert config["sources"] == {
        "screen": True,
        "ocr": True,
        "apps": True,
        "clipboard": False,
        "activity": True,
    }
    # 只读加载不应主动创建配置文件
    assert not _config_path(tmp_path).exists()


def test_corrupt_config_falls_back_to_defaults(tmp_path):
    path = _config_path(tmp_path)
    path.write_text("{ not json", encoding="utf-8")
    service = make_service(tmp_path)
    assert service.config == DEFAULT_PREVIEW_CONFIG


def test_partial_config_merges_with_defaults(tmp_path):
    path = _config_path(tmp_path)
    path.write_text(
        json.dumps(
            {
                "enabled": False,
                "interval_seconds": 15,
                "sources": {"clipboard": True},
            }
        ),
        encoding="utf-8",
    )
    service = make_service(tmp_path)
    config = service.config
    assert config["enabled"] is False
    assert config["interval_seconds"] == 15
    assert config["min_change_ratio"] == DEFAULT_MIN_CHANGE_RATIO
    assert config["max_frames"] == 20
    assert config["sources"]["clipboard"] is True
    assert config["sources"]["screen"] is True


def test_update_config_clamps_and_persists(tmp_path):
    service = make_service(tmp_path)
    updated = service.update_config({"interval_seconds": 1})
    assert updated["interval_seconds"] == 5
    updated = service.update_config({"interval_seconds": 9999})
    assert updated["interval_seconds"] == 600
    updated = service.update_config(
        {
            "interval_seconds": "30",
            "min_change_ratio": 5,
            "max_frames": 0,
            "max_clipboard": 999,
        }
    )
    assert updated["interval_seconds"] == 30
    assert updated["min_change_ratio"] == 1.0
    assert updated["max_frames"] == 1
    assert updated["max_clipboard"] == 100
    path = _config_path(tmp_path)
    assert path.exists()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["interval_seconds"] == 30
    assert saved["max_frames"] == 1
    assert not path.with_suffix(".json.tmp").exists()


def test_update_config_partial_sources_keeps_other_sources(tmp_path):
    service = make_service(tmp_path)
    updated = service.update_config({"sources": {"clipboard": True}})
    assert updated["sources"]["clipboard"] is True
    assert updated["sources"]["screen"] is True
    assert updated["sources"]["ocr"] is True
    assert updated["sources"]["apps"] is True
    assert updated["sources"]["activity"] is True


def test_update_config_ignores_unknown_fields(tmp_path):
    service = make_service(tmp_path)
    updated = service.update_config({"unknown": "value", "enabled": False})
    assert "unknown" not in updated
    assert updated["enabled"] is False


def test_update_config_applies_frame_limit_to_store(tmp_path):
    service = make_service(tmp_path)
    service.update_config({"max_frames": 2})
    for _ in range(5):
        service._store.add_frame({"ts": "t"})
    assert service._store.frame_count() == 2


def test_start_stop_are_idempotent(tmp_path):
    service = make_service(tmp_path)
    assert service.running is False
    assert service.stop() is False
    assert service.start() is True
    assert service.start() is False
    assert service.running is True
    assert service.stop() is True
    assert service.stop() is False
    assert service.running is False


def test_status_shape_and_privacy_notice(tmp_path):
    service = make_service(tmp_path)
    status = service.status()
    assert status["ok"] is True
    assert status["enabled"] is True
    assert status["interval_seconds"] == 20
    assert status["privacy"] == PRIVACY_NOTICE
    assert set(status["sources"]) == {"screen", "ocr", "apps", "clipboard", "activity"}
    assert set(status["sources"]["screen"]) == {"enabled", "available", "engine", "detail"}
    assert status["sources"]["screen"]["engine"] == "fake"
    assert status["sources"]["ocr"]["engine"] == "fake-ocr"
    for key in ("apps", "clipboard", "activity"):
        assert set(status["sources"][key]) == {"enabled", "available", "detail"}
    assert set(status["counters"]) == {
        "frames",
        "skipped_frames",
        "ocr_texts",
        "clipboard_items",
        "app_events",
        "activity_minutes",
    }
    assert status["last_frame_at"] is None


def test_capture_saves_frame_and_skips_unchanged(tmp_path):
    image = solid_image((200, 200, 200))
    capturer = FakeCapturer([image, image.copy()])
    ocr = FakeOcrChain(text="屏幕上的字")
    service = make_service(tmp_path, capturer=capturer, ocr_chain=ocr)
    assert service.capture_once() is True
    assert service.capture_once() is False
    payload = service.frames(12)
    assert payload["total"] == 1
    frame = payload["frames"][0]
    assert frame["id"] == "f1"
    assert frame["width"] == 1600
    assert frame["height"] == 900
    assert frame["change_ratio"] == 1.0
    assert frame["process"] == "chrome.exe"
    assert frame["title"] == "示例页面"
    assert frame["ocr"]["engine"] == "fake-ocr"
    assert frame["ocr"]["chars"] == len("屏幕上的字")
    counters = service.status()["counters"]
    assert counters["frames"] == 1
    assert counters["skipped_frames"] == 1
    assert counters["ocr_texts"] == 1
    assert service.status()["last_frame_at"] is not None


def test_frame_ring_eviction_and_newest_first(tmp_path):
    images = [
        solid_image((255, 255, 255) if index % 2 == 0 else (0, 0, 0))
        for index in range(25)
    ]
    service = make_service(tmp_path, capturer=FakeCapturer(images))
    for _ in range(25):
        service.capture_once()
    frames = service.frames(30)["frames"]
    assert len(frames) == 20
    assert frames[0]["id"] == "f25"
    assert frames[-1]["id"] == "f6"
    assert service.frames(12)["total"] == 20
    assert service.frame_image("f25") is not None
    assert service.frame_image("f1") is None


def test_ocr_disabled_produces_frame_without_ocr(tmp_path):
    ocr = FakeOcrChain()
    service = make_service(tmp_path, ocr_chain=ocr)
    service.update_config({"sources": {"ocr": False}})
    assert service.capture_once() is True
    frame = service.frames(1)["frames"][0]
    assert frame["ocr"] is None
    assert ocr.calls == 0


def test_ocr_failure_does_not_block_frame(tmp_path):
    service = make_service(tmp_path, ocr_chain=FakeOcrChain(error="识别失败"))
    assert service.capture_once() is True
    frame = service.frames(1)["frames"][0]
    assert frame["ocr"] is None


def test_poll_once_accumulates_activity_buckets(tmp_path):
    activity = FakeActivity(idle_seconds=10.0, minute="12:30")
    service = make_service(tmp_path, activity=activity)
    service.poll_once()
    service.poll_once()
    payload = service.activity(30)
    assert payload["available"] is True
    assert payload["idle_seconds"] == 10
    assert payload["minutes"] == [{"minute": "12:30", "active_seconds": 4}]


def test_poll_once_aggregates_apps_today(tmp_path):
    apps = FakeApps(
        elapsed=[{"process": "chrome.exe", "title": "页面", "seconds": 12.0}],
        event={"ts": "2026-11-18T12:00:00+08:00", "process": "code.exe", "title": "编辑器", "seconds": 30},
    )
    service = make_service(tmp_path, apps=apps)
    service.poll_once()
    payload = service.apps(50)
    assert payload["ok"] is True
    assert payload["available"] is True
    assert payload["current"]["process"] == "chrome.exe"
    assert payload["today"][0]["process"] == "chrome.exe"
    assert payload["today"][0]["seconds"] == 12
    assert payload["today"][0]["share"] == 1.0
    assert payload["total_seconds"] == 12
    assert payload["events"][0]["process"] == "code.exe"


def test_poll_once_adds_clipboard_item_when_enabled(tmp_path):
    clipboard = FakeClipboard([{"text": "复制的文字", "chars": 5, "truncated": False}])
    service = make_service(tmp_path, clipboard=clipboard)
    service.poll_once()
    assert service.clipboard(20)["items"] == []
    service.update_config({"sources": {"clipboard": True}})
    service.poll_once()
    payload = service.clipboard(20)
    assert payload["enabled"] is True
    assert payload["items"][0]["text"] == "复制的文字"
    assert payload["items"][0]["id"] == "c1"


def test_apps_unavailable_returns_empty_snapshot(tmp_path):
    class _UnavailableApps:
        available = False
        detail = "当前平台不支持前台应用采集"

        def current(self, now=None):
            return None

        def poll(self, now=None):
            return {"changed": False, "event": None, "elapsed": [], "current": None}

    service = make_service(tmp_path, apps=_UnavailableApps())
    payload = service.apps(50)
    assert payload["available"] is False
    assert payload["current"] is None
    assert payload["events"] == []
    assert payload["today"] == []
    assert payload["total_seconds"] == 0
    assert service.status()["sources"]["apps"]["detail"]


def test_export_contains_contract_sections_without_full_image(tmp_path):
    service = make_service(tmp_path)
    service.capture_once()
    payload = service.export(agent_id="unit-agent", version="9.9.9")
    assert payload["ok"] is True
    assert payload["agent_id"] == "unit-agent"
    assert payload["version"] == "9.9.9"
    assert set(payload) == {
        "ok",
        "generated_at",
        "agent_id",
        "version",
        "config",
        "status",
        "frames",
        "apps",
        "clipboard",
        "activity",
    }
    assert payload["frames"][0]["thumb"].startswith("data:image/jpeg;base64,")
    assert "jpeg" not in payload["frames"][0]
    assert payload["config"]["interval_seconds"] == 20


def test_empty_config_path_does_not_write_file(tmp_path):
    service = PreviewService(
        "",
        capturer=FakeCapturer([solid_image()]),
        ocr_chain=FakeOcrChain(),
        clipboard=FakeClipboard(),
        activity=FakeActivity(),
        apps=FakeApps(),
    )
    updated = service.update_config({"interval_seconds": 10})
    assert updated["interval_seconds"] == 10
    assert list(tmp_path.iterdir()) == []
