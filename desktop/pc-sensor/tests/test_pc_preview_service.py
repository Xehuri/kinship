# -*- coding: utf-8 -*-
"""本地数据预览服务的配置 / 生命周期 / 状态 / 基础采集测试。"""

import json

import pytest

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
    FakeUia,
    make_service,
    solid_image,
)


def test_default_config_values(tmp_path):
    """默认配置：事件驱动、60 秒兜底、OCR 自动、UIA 开启。"""
    service = PreviewService(str(tmp_path / "preview_config.json"))
    config = service.config
    assert config["enabled"] is True
    assert config["capture_mode"] == "event"
    assert config["interval_seconds"] == 60
    assert config["min_interval_seconds"] == 3
    assert config["min_change_ratio"] == DEFAULT_MIN_CHANGE_RATIO
    assert config["max_frames"] == 20
    assert config["max_clipboard"] == 30
    assert config["ocr_engine"] == "auto"
    assert config["ocr_lang"] == ""
    assert config["ocr_scale"] == 0
    assert config["sources"] == {
        "screen": True,
        "ocr": True,
        "uia": True,
        "apps": True,
        "clipboard": False,
        "activity": True,
    }
    assert config["privacy"] == {"skip_processes": []}
    assert set(config) == set(DEFAULT_PREVIEW_CONFIG)


def test_corrupt_config_falls_back_to_defaults(tmp_path):
    """配置损坏时回退默认值，不抛异常。"""
    path = tmp_path / "preview_config.json"
    path.write_text("{不是合法 json", encoding="utf-8")
    service = PreviewService(str(path))
    assert service.config["interval_seconds"] == 60
    assert service.config["sources"]["uia"] is True


def test_partial_config_merges_with_defaults(tmp_path):
    """旧版配置（只有 interval/max_frames/sources）能合并到新默认值。"""
    path = tmp_path / "preview_config.json"
    path.write_text(
        json.dumps(
            {
                "interval_seconds": 20,
                "max_frames": 8,
                "sources": {"screen": True, "ocr": False, "clipboard": True},
            }
        ),
        encoding="utf-8",
    )
    service = PreviewService(str(path))
    config = service.config
    assert config["interval_seconds"] == 20
    assert config["max_frames"] == 8
    assert config["capture_mode"] == "event"
    assert config["ocr_engine"] == "auto"
    assert config["sources"]["ocr"] is False
    assert config["sources"]["clipboard"] is True
    assert config["sources"]["uia"] is True
    assert config["sources"]["apps"] is True


def test_update_config_clamps_and_persists(tmp_path):
    """非法取值被夹紧到合法区间，并原子写盘。"""
    service = make_service(tmp_path)
    updated = service.update_config(
        {
            "enabled": False,
            "capture_mode": "bogus",
            "interval_seconds": 1,
            "min_interval_seconds": 0,
            "min_change_ratio": 9,
            "max_frames": 999,
            "max_clipboard": 0,
            "ocr_engine": "nope",
            "ocr_scale": 9,
            "ocr_lang": "  zh-Hans  ",
        }
    )
    assert updated["enabled"] is False
    assert updated["capture_mode"] == "event"
    assert updated["interval_seconds"] == 5
    assert updated["min_interval_seconds"] == 1
    assert updated["min_change_ratio"] == 1.0
    assert updated["max_frames"] == 60
    assert updated["max_clipboard"] == 1
    assert updated["ocr_engine"] == "auto"
    assert updated["ocr_scale"] == 3.0
    assert updated["ocr_lang"] == "zh-Hans"
    saved = json.loads((tmp_path / "preview_config.json").read_text(encoding="utf-8"))
    assert saved["max_frames"] == 60


def test_update_config_partial_sources_keeps_other_sources(tmp_path):
    """只改一个数据源开关时，其余开关保持不变。"""
    service = make_service(tmp_path)
    service.update_config({"sources": {"uia": False}})
    config = service.config
    assert config["sources"]["uia"] is False
    assert config["sources"]["screen"] is True
    assert config["sources"]["apps"] is True


def test_update_config_normalizes_privacy_list(tmp_path):
    """隐私名单去空白、去重、限长。"""
    service = make_service(tmp_path)
    updated = service.update_config(
        {
            "privacy": {
                "skip_processes": ["  KeePass.exe ", "keepass.exe", "", "x" * 500, "1Password.exe"]
            }
        }
    )
    assert updated["privacy"]["skip_processes"] == ["KeePass.exe", "1Password.exe"]


def test_update_config_ignores_unknown_fields(tmp_path):
    """未知字段被忽略，不会写进配置。"""
    service = make_service(tmp_path)
    updated = service.update_config({"unknown": 1, "interval_seconds": 30})
    assert "unknown" not in updated
    assert updated["interval_seconds"] == 30


def test_update_config_applies_frame_limit_to_store(tmp_path):
    """改 max_frames 会立刻作用到内存环形缓冲。"""
    service = make_service(tmp_path, capturer=FakeCapturer(repeat=solid_image()))
    for _ in range(3):
        assert service.capture_once() is True
    assert service.frames(10)["total"] == 3
    service.update_config({"max_frames": 1})
    assert service.frames(10)["total"] == 1


def test_update_config_syncs_ocr_engine_selection(tmp_path):
    """配置里的 OCR 引擎选择会同步给 OCR 链。"""
    ocr = FakeOcrChain()
    service = make_service(tmp_path, ocr_chain=ocr)
    assert ocr.selected == "auto"
    service.update_config({"ocr_engine": "tesseract"})
    assert ocr.selected == "tesseract"


def test_start_stop_are_idempotent(tmp_path):
    """start/stop 幂等，stop 会释放各提供方资源。"""
    capturer = FakeCapturer([solid_image()])
    uia = FakeUia()
    ocr = FakeOcrChain()
    service = make_service(tmp_path, capturer=capturer, uia=uia, ocr_chain=ocr)
    assert service.start() is True
    assert service.running is True
    assert service.start() is False
    assert service.stop() is True
    assert service.running is False
    assert service.stop() is False
    assert capturer.closed is True
    assert uia.closed is True
    assert ocr.closed is True


def test_status_shape_and_privacy_notice(tmp_path):
    """状态快照含 UIA 源、OCR 引擎列表、触发统计与隐私说明。"""
    service = make_service(tmp_path)
    status = service.status()
    assert status["ok"] is True
    assert status["privacy"] == PRIVACY_NOTICE
    assert status["capture_mode"] == "event"
    assert status["interval_seconds"] == 60
    assert status["min_interval_seconds"] == 3
    assert set(status["sources"]) == {
        "screen",
        "ocr",
        "uia",
        "apps",
        "clipboard",
        "activity",
    }
    assert status["sources"]["uia"]["available"] is True
    assert status["sources"]["uia"]["engine"] == "fake-uia"
    assert status["sources"]["clipboard"]["enabled"] is False
    assert status["ocr"]["selected"] == "auto"
    assert status["ocr"]["engine"] == "fake-ocr"
    assert status["ocr"]["available"] is True
    assert [item["id"] for item in status["ocr"]["engines"]] == [
        "auto",
        "winsdk",
        "tesseract",
        "rapidocr",
        "off",
    ]
    assert status["uia"]["available"] is True
    assert status["uia"]["selected"] == "fake-uia"
    assert status["uia"]["last"] is None
    for key in (
        "frames",
        "frame_total",
        "skipped_frames",
        "skipped_privacy",
        "ocr_texts",
        "uia_texts",
        "hybrid_texts",
        "deduped_frames",
        "aligned_misses",
        "clipboard_items",
        "app_events",
        "activity_minutes",
    ):
        assert key in status["counters"]
    assert status["triggers"] == []


def test_capture_saves_frame_with_text_sources(tmp_path):
    """一帧包含触发原因、文本来源、UIA 摘要与元素表。"""
    uia = FakeUia(text="可访问性树文本：" + "界面元素" * 12)
    service = make_service(tmp_path, uia=uia)
    # 默认 OCR 触发门槛是 0 字 / 7 行：单行树文本会跑 OCR，这里关掉行数门槛
    service.update_config({"ocr_min_lines": 0})
    assert service.capture_once() is True
    frames = service.frames(5)["frames"]
    assert len(frames) == 1
    frame = frames[0]
    assert frame["trigger"] == "manual"
    assert frame["text_source"] == "uia"
    assert frame["text"].startswith("可访问性树文本：")
    assert frame["text_chars"] == len(frame["text"])
    assert frame["text_hash"]
    assert frame["aligned"] is True
    assert frame["deduped_hits"] == 0
    assert frame["uia"]["elements"] == 2
    assert frame["uia"]["url"] == "https://example.com/page"
    assert frame["uia"]["detail"] == ""
    assert frame["elements_preview"][0]["role"] == "Window"
    assert frame["elements_preview"][0]["rect"] == [0, 0, 1600, 900]
    assert frame["thumb"].startswith("data:image/jpeg;base64,")
    assert "jpeg" not in frame
    assert service.status()["counters"]["uia_texts"] == 1
    assert service.status()["triggers"] == [{"name": "manual", "count": 1}]


def test_frame_ring_eviction_and_newest_first(tmp_path):
    """帧超过上限后淘汰最旧，列表按新到旧排序。"""
    service = make_service(tmp_path, capturer=FakeCapturer(repeat=solid_image()))
    service.update_config({"max_frames": 2})
    for index in range(3):
        assert service.capture_once(detail=f"第 {index} 次") is True
    frames = service.frames(10)["frames"]
    assert len(frames) == 2
    assert frames[0]["trigger_detail"] == "第 2 次"
    assert frames[1]["trigger_detail"] == "第 1 次"


def test_ocr_disabled_produces_frame_without_ocr(tmp_path):
    """关闭 OCR 时帧仍然保存，只是没有 OCR 结果。"""
    uia = FakeUia(text="短文本")
    ocr = FakeOcrChain()
    service = make_service(tmp_path, ocr_chain=ocr, uia=uia)
    service.update_config({"sources": {"ocr": False}})
    assert service.capture_once() is True
    frame = service.frames(5)["frames"][0]
    assert frame["ocr"] is None
    assert ocr.calls == 0


def test_ocr_engine_off_skips_ocr(tmp_path):
    """ocr_engine=off 时不调用 OCR（即使 sources.ocr 仍为 True）。"""
    ocr = FakeOcrChain()
    service = make_service(tmp_path, ocr_chain=ocr, uia=FakeUia(text="短"))
    service.update_config({"ocr_engine": "off"})
    assert service.capture_once() is True
    assert ocr.calls == 0
    assert service.frames(5)["frames"][0]["text_source"] == "uia"


def test_ocr_failure_does_not_block_frame(tmp_path):
    """OCR 失败时帧仍然写入，文本退化为树文本。"""
    ocr = FakeOcrChain(error="tesseract 不存在")
    service = make_service(tmp_path, ocr_chain=ocr)
    assert service.capture_once() is True
    frame = service.frames(5)["frames"][0]
    assert frame["ocr"] is None
    assert frame["text_source"] in ("uia", "none")


def test_screen_disabled_does_not_capture(tmp_path):
    """关闭屏幕数据源时不采集帧。"""
    service = make_service(tmp_path)
    service.update_config({"sources": {"screen": False}})
    assert service.capture_once() is False
    assert service.frames(5)["total"] == 0


def test_poll_once_accumulates_activity_buckets(tmp_path):
    """活跃度采样会累加到分钟桶。"""
    activity = FakeActivity(idle_seconds=5.0, minute="12:30")
    service = make_service(tmp_path, activity=activity)
    service.poll_once()
    minutes = service.activity(10)["minutes"]
    assert minutes == [{"minute": "12:30", "active_seconds": 2}]


def test_poll_once_aggregates_apps_today(tmp_path):
    """前台时长增量聚合到今日统计。"""
    apps = FakeApps(
        current={"process": "chrome.exe", "title": "示例页面", "seconds": 30},
        elapsed=[{"process": "chrome.exe", "title": "示例页面", "seconds": 30.0}],
    )
    service = make_service(tmp_path, apps=apps)
    service.poll_once()
    apps_payload = service.apps(10)
    assert apps_payload["total_seconds"] == 30
    assert apps_payload["today"][0]["process"] == "chrome.exe"
    assert apps_payload["today"][0]["share"] == 1.0


def test_poll_once_adds_clipboard_item_when_enabled(tmp_path):
    """剪贴板数据源开启时才写记录。"""
    clipboard = FakeClipboard([{"text": "一段复制文本", "chars": 6, "truncated": False}])
    service = make_service(tmp_path, clipboard=clipboard)
    service.poll_once()
    assert service.clipboard(5)["items"] == []
    service.update_config({"sources": {"clipboard": True}})
    clipboard.items.append({"text": "一段复制文本", "chars": 6, "truncated": False})
    service.poll_once()
    payload = service.clipboard(5)
    assert payload["enabled"] is True
    assert payload["items"][0]["text"] == "一段复制文本"


def test_apps_unavailable_returns_empty_snapshot(tmp_path):
    """应用源不可用时返回空快照而不是抛异常。"""

    class UnavailableApps(FakeApps):
        available = False
        detail = "读不到前台窗口"

    service = make_service(tmp_path, apps=UnavailableApps())
    payload = service.apps(10)
    assert payload["available"] is False
    assert payload["current"] is None
    assert payload["events"] == []
    assert payload["today"] == []
    assert payload["total_seconds"] == 0
    assert service.status()["sources"]["apps"]["detail"] == "读不到前台窗口"


def test_export_contains_contract_sections_without_full_image(tmp_path):
    """导出快照包含各分区字段，且不含全图字节。"""
    service = make_service(tmp_path)
    service.capture_once()
    payload = service.export("agent-1", "9.9.9")
    assert payload["agent_id"] == "agent-1"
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
    assert payload["config"]["interval_seconds"] == 60
    assert payload["status"]["capture_mode"] == "event"


def test_empty_config_path_does_not_write_file(tmp_path):
    """不传配置路径时只在内存生效，不落盘。"""
    service = PreviewService("", capturer=FakeCapturer([solid_image()]))
    service.update_config({"interval_seconds": 30})
    assert service.config["interval_seconds"] == 30
    assert list(tmp_path.iterdir()) == []


def test_capture_without_capturer_available_returns_false(tmp_path):
    """截屏后端不可用时不报错，只是没有帧。"""

    class UnavailableCapturer(FakeCapturer):
        available = False
        detail = "没有图形显示"

    service = make_service(tmp_path, capturer=UnavailableCapturer())
    assert service.capture_once() is False
    assert service.status()["sources"]["screen"]["available"] is False
    assert service.status()["sources"]["screen"]["detail"] == "没有图形显示"


def test_ocr_status_failure_keeps_status_available(tmp_path):
    """OCR 链读状态抛异常时，整体状态仍然返回。"""

    class BrokenOcr(FakeOcrChain):
        def status(self):
            raise RuntimeError("boom")

    service = make_service(tmp_path, ocr_chain=BrokenOcr())
    status = service.status()
    assert status["ok"] is True
    assert status["ocr"]["available"] is False
    assert "OCR 状态读取失败" in status["ocr"]["detail"]


def test_capture_once_accepts_trigger_and_detail(tmp_path):
    """capture_once 的触发原因与细节会写进帧。"""
    service = make_service(tmp_path)
    assert service.capture_once("visual_change", "画面变化 0.42") is True
    frame = service.frames(5)["frames"][0]
    assert frame["trigger"] == "visual_change"
    assert frame["trigger_detail"] == "画面变化 0.42"


def test_service_rejects_capture_when_uia_unavailable(tmp_path):
    """UIA 不可用时仍能只用 OCR 出帧。"""
    uia = FakeUia(available=False, detail="UI Automation 仅 Windows 支持")
    ocr = FakeOcrChain(text="OCR 文本内容")
    service = make_service(tmp_path, uia=uia, ocr_chain=ocr)
    assert service.capture_once() is True
    frame = service.frames(5)["frames"][0]
    assert frame["uia"] is None
    assert frame["elements_preview"] == []
    assert frame["text_source"] == "ocr"
    assert ocr.calls == 1


if __name__ == "__main__":  # pragma: no cover - 手动运行入口
    raise SystemExit(pytest.main([__file__, "-q"]))
