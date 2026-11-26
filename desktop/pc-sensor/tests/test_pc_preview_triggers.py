# -*- coding: utf-8 -*-
"""事件驱动采集测试：触发登记、去抖、去重、同帧配对、隐私门与 OCR 决策。"""

import time

from pc_sensor.preview.service import (
    OCR_MIN_INTERVAL_SECONDS,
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

WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
GRAY = (128, 128, 128)


def _service(tmp_path, **overrides) -> PreviewService:
    """构造可重复抓屏的服务（默认一直抓到白图）。"""
    overrides.setdefault("capturer", FakeCapturer(repeat=solid_image(WHITE)))
    return make_service(tmp_path, **overrides)


# ---- 触发登记 ----


def test_app_switch_trigger_on_process_change(tmp_path):
    """前台进程变化登记 app_switch 触发，细节含箭头。"""
    apps = FakeApps(current={"process": "chrome.exe", "title": "A"})
    service = _service(tmp_path, apps=apps)
    service.poll_once()  # 第一次采样只建立基线
    assert service._pending == {}
    apps._current = {"process": "Code.exe", "title": "B"}
    service.poll_once()
    assert "app_switch" in service._pending
    assert "chrome.exe" in service._pending["app_switch"]
    assert "Code.exe" in service._pending["app_switch"]


def test_window_focus_trigger_on_title_change(tmp_path):
    """同一进程内标题变化登记 window_focus 触发。"""
    apps = FakeApps(current={"process": "chrome.exe", "title": "旧标题"})
    service = _service(tmp_path, apps=apps)
    service.poll_once()
    apps._current = {"process": "chrome.exe", "title": "新标题"}
    service.poll_once()
    assert "window_focus" in service._pending
    assert "新标题" in service._pending["window_focus"]
    assert "app_switch" not in service._pending


def test_typing_pause_trigger_after_idle(tmp_path):
    """空闲后恢复输入登记 typing_pause 触发。"""
    activity = FakeActivity(idle_seconds=30.0)
    service = _service(tmp_path, activity=activity)
    service.poll_once()
    activity.idle_seconds = 0.0
    service.poll_once()
    assert "typing_pause" in service._pending
    assert "空闲 30 秒" in service._pending["typing_pause"]


def test_clipboard_trigger_on_new_item(tmp_path):
    """剪贴板新增内容登记 clipboard 触发。"""
    clipboard = FakeClipboard([{"text": "复制内容", "chars": 4, "truncated": False}])
    service = _service(tmp_path, clipboard=clipboard)
    service.update_config({"sources": {"clipboard": True}})
    service.poll_once()
    assert "clipboard" in service._pending
    assert "4 字符" in service._pending["clipboard"]


def test_visual_change_probe_registers_soft_trigger(tmp_path):
    """画面变化超阈值登记 visual_change 并返回该帧。"""
    service = _service(tmp_path)
    service.update_config({"min_change_ratio": 0.02})
    service._last_probe_image = solid_image(BLACK)
    service._last_probe_at = 0.0
    image = service._probe_visual(service.config, now=time.monotonic())
    assert image is not None
    assert "visual_change" in service._pending
    assert "画面变化" in service._pending["visual_change"]


def test_visual_change_probe_skips_stable_screen(tmp_path):
    """画面没变时不登记触发。"""
    service = _service(tmp_path)
    service._last_probe_image = solid_image(WHITE)
    service._last_probe_at = 0.0
    assert service._probe_visual(service.config, now=time.monotonic()) is not None
    assert service._pending == {}


def test_visual_probe_respects_screen_switch(tmp_path):
    """关闭屏幕数据源后不再做画面探针。"""
    service = _service(tmp_path)
    service.update_config({"sources": {"screen": False}})
    assert service._probe_visual(service.config, now=time.monotonic()) is None


# ---- 去抖与优先级 ----


def test_soft_trigger_waits_for_min_interval(tmp_path):
    """软触发在最小采集间隔内不消费，超过后才放行。"""
    service = _service(tmp_path)
    service._queue_trigger("visual_change", "画面变化 0.5")
    service._last_capture_at = 100.0
    config = service.config
    assert service._next_trigger(config, now=101.0) is None
    trigger = service._next_trigger(config, now=104.5)
    assert trigger == ("visual_change", "画面变化 0.5")


def test_hard_trigger_bypasses_min_interval(tmp_path):
    """硬检查点不受最小采集间隔限制。"""
    service = _service(tmp_path)
    service._queue_trigger("app_switch", "chrome → code")
    service._last_capture_at = 100.0
    assert service._next_trigger(service.config, now=100.5) == ("app_switch", "chrome → code")


def test_trigger_priority_prefers_hard_checkpoints(tmp_path):
    """同一波里的硬触发优先于软触发。"""
    service = _service(tmp_path)
    service._queue_trigger("visual_change", "画面变化")
    service._queue_trigger("app_switch", "chrome → code")
    service._last_capture_at = 0.0
    trigger = service._next_trigger(service.config, now=time.monotonic())
    assert trigger is not None and trigger[0] == "app_switch"


def test_tick_once_captures_on_pending_trigger(tmp_path):
    """事件模式下有触发就采集，并把触发原因写进帧。"""
    service = _service(tmp_path)
    service._queue_trigger("typing_pause", "输入恢复")
    service._last_capture_at = time.monotonic() - 10
    service._tick_once()
    frames = service.frames(5)["frames"]
    assert len(frames) == 1
    assert frames[0]["trigger"] == "typing_pause"
    assert frames[0]["trigger_detail"] == "输入恢复"


def test_tick_once_idle_fallback(tmp_path):
    """没有任何触发时按空闲兜底间隔采一帧（画面需有明显变化才落帧）。"""
    capturer = FakeCapturer(repeat=solid_image(WHITE))
    service = _service(tmp_path, capturer=capturer)
    service.update_config({"interval_seconds": 5})
    # 先落一帧建立画面基线，再换一张图模拟真实变化：屏不动时兜底会被闸门挡住
    assert service.capture_once("app_switch", "建立基线") is True
    capturer.repeat = solid_image(BLACK)
    service._last_probe_at = time.monotonic()  # 跳过画面探针，只验证兜底这条路径
    service._last_capture_at = time.monotonic() - 10
    service._tick_once()
    frame = service.frames(5)["frames"][0]
    assert frame["trigger"] == "idle"
    assert frame["trigger_detail"] == "空闲兜底"


def test_tick_once_interval_mode_uses_fixed_interval(tmp_path):
    """固定间隔模式下按 interval_seconds 采集。"""
    service = _service(tmp_path)
    service.update_config({"capture_mode": "interval", "interval_seconds": 5})
    service._last_capture_at = time.monotonic() - 10
    service._tick_once()
    frame = service.frames(5)["frames"][0]
    assert frame["trigger"] == "idle"
    assert frame["trigger_detail"] == "固定间隔采集"


def test_tick_once_does_nothing_when_disabled(tmp_path):
    """关闭预览后调度不再采集。"""
    service = _service(tmp_path)
    service.update_config({"enabled": False})
    service._last_capture_at = 0.0
    service._tick_once()
    assert service.frames(5)["total"] == 0


# ---- 内容去重 ----


def test_soft_trigger_dedups_identical_text(tmp_path):
    """软触发遇到相同文本时不写新帧，只把事件挂到上一帧。"""
    service = _service(tmp_path)
    assert service.capture_once("visual_change", "第一次") is True
    assert service.capture_once("visual_change", "第二次") is False
    frames = service.frames(5)["frames"]
    assert len(frames) == 1
    assert frames[0]["deduped_hits"] == 1
    counters = service.status()["counters"]
    assert counters["deduped_frames"] == 1
    assert service.status()["triggers"] == [
        {"name": "visual_change", "count": 2},
    ]


def test_hard_trigger_is_never_deduped(tmp_path):
    """硬检查点即使文本没变也写新帧。"""
    service = _service(tmp_path)
    assert service.capture_once("app_switch", "第一次") is True
    assert service.capture_once("app_switch", "第二次") is True
    frames = service.frames(5)["frames"]
    assert len(frames) == 2
    assert service.status()["counters"]["deduped_frames"] == 0


def test_dedup_requires_previous_text_hash(tmp_path):
    """没有文本时不做去重（空文本仍写帧）。"""
    uia = FakeUia(text="")
    service = _service(tmp_path, uia=uia, ocr_chain=FakeOcrChain(text=""))
    assert service.capture_once("visual_change") is True
    assert service.capture_once("visual_change") is True
    assert service.frames(5)["total"] == 2


# ---- 同帧配对 ----


class TogglingHwndUia(FakeUia):
    """两次 probe 返回不同 hwnd，模拟采集期间焦点切换。"""

    def __init__(self, hwnds, **kwargs) -> None:
        super().__init__(**kwargs)
        self._hwnds = list(hwnds)

    def probe(self) -> dict:
        self.probe_calls += 1
        hwnd = self._hwnds.pop(0) if self._hwnds else 9999
        return {"hwnd": hwnd, "process": self.app, "title": self.title}


def test_focus_change_drops_text_and_marks_unaligned(tmp_path):
    """采集前后焦点不一致时丢弃文本，帧标记 aligned=false。"""
    uia = TogglingHwndUia([111, 222], text="很长的树文本" * 10)
    ocr = FakeOcrChain(text="OCR 文本")
    service = _service(tmp_path, uia=uia, ocr_chain=ocr)
    assert service.capture_once("app_switch") is True
    frame = service.frames(5)["frames"][0]
    assert frame["aligned"] is False
    assert frame["text_source"] == "none"
    assert frame["text"] == ""
    assert frame["uia"] is None
    assert ocr.calls == 0
    assert service.status()["counters"]["aligned_misses"] == 1


def test_matching_focus_keeps_text(tmp_path):
    """前后焦点一致时正常取文本。"""
    uia = TogglingHwndUia([111, 111], text="很长的树文本" * 10)
    service = _service(tmp_path, uia=uia)
    # 默认门槛是 0 字 / 7 行：单行树文本会跑 OCR，这里关掉行数门槛
    service.update_config({"ocr_min_lines": 0})
    assert service.capture_once("app_switch") is True
    frame = service.frames(5)["frames"][0]
    assert frame["aligned"] is True
    assert frame["text_source"] == "uia"
    assert frame["text"].startswith("很长的树文本")


# ---- 隐私门 ----


def test_privacy_skip_process(tmp_path):
    """命中隐私进程名单时整帧跳过并计数。"""
    uia = FakeUia(app="KeePass.exe")
    service = _service(tmp_path, uia=uia)
    service.update_config({"privacy": {"skip_processes": ["keepass.exe"]}})
    assert service.capture_once("manual") is False
    assert service.frames(5)["total"] == 0
    assert service.status()["counters"]["skipped_privacy"] == 1


def test_privacy_list_allows_other_process(tmp_path):
    """不在名单里的进程正常采集。"""
    uia = FakeUia(app="chrome.exe")
    service = _service(tmp_path, uia=uia)
    service.update_config({"privacy": {"skip_processes": ["keepass.exe"]}})
    assert service.capture_once("manual") is True


# ---- OCR 决策 ----


def test_thin_uia_text_falls_back_to_ocr(tmp_path):
    """树文本过薄时跑 OCR，文本来源为 hybrid。"""
    uia = FakeUia(text="短")
    ocr = FakeOcrChain(text="OCR 补充的正文内容")
    service = _service(tmp_path, uia=uia, ocr_chain=ocr)
    assert service.capture_once("manual") is True
    assert ocr.calls == 1
    frame = service.frames(5)["frames"][0]
    assert frame["text_source"] == "hybrid"
    assert "OCR 补充的正文内容" in frame["text"]
    assert service.status()["counters"]["hybrid_texts"] == 1


def test_rich_uia_text_skips_ocr(tmp_path):
    """树文本足够丰富时不跑 OCR。"""
    uia = FakeUia(text="界面文本" * 20)
    ocr = FakeOcrChain()
    service = _service(tmp_path, uia=uia, ocr_chain=ocr)
    # 默认门槛是 0 字 / 7 行：单行树文本会跑 OCR，这里关掉行数门槛
    service.update_config({"ocr_min_lines": 0})
    assert service.capture_once("manual") is True
    assert ocr.calls == 0
    assert service.frames(5)["frames"][0]["text_source"] == "uia"


def test_terminal_process_forces_ocr(tmp_path):
    """终端类应用即使树文本很长也跑 OCR。"""
    uia = FakeUia(app="windowsterminal.exe", text="终端标题栏文字" * 10)
    ocr = FakeOcrChain(text="终端正文")
    service = _service(tmp_path, uia=uia, ocr_chain=ocr)
    assert service.capture_once("manual") is True
    assert ocr.calls == 1


def test_ocr_result_is_cached_by_pixels(tmp_path):
    """同一画面第二次采集复用上一次 OCR 结果，不再调用引擎。"""
    ocr = FakeOcrChain(text="短")
    service = _service(tmp_path, uia=FakeUia(text="短"), ocr_chain=ocr)
    assert service.capture_once("app_switch") is True
    assert service.capture_once("app_switch") is True
    assert ocr.calls == 1
    frames = service.frames(5)["frames"]
    assert frames[1]["ocr"] is not None


def test_ocr_is_rate_limited(tmp_path):
    """两次采集间隔小于最小 OCR 间隔时跳过 OCR（画面不同也不复用）。"""
    ocr = FakeOcrChain(text="短")
    capturer = FakeCapturer([solid_image(WHITE), solid_image(GRAY)])
    service = make_service(tmp_path, capturer=capturer, uia=FakeUia(text="短"), ocr_chain=ocr)
    assert service.capture_once("app_switch") is True
    assert service.capture_once("app_switch") is True
    assert ocr.calls == 1
    assert service.frames(5)["frames"][0]["ocr"] is None
    assert OCR_MIN_INTERVAL_SECONDS > 0


def test_ocr_uses_cropped_window_image(tmp_path):
    """有窗口矩形时把裁剪后的原生分辨率图交给 OCR。"""
    uia = FakeUia(text="短", window_rect=(0, 0, 800, 600))
    ocr = FakeOcrChain(text="短")
    service = _service(tmp_path, uia=uia, ocr_chain=ocr)
    service.update_config({"ocr_scale": 2.0})
    assert service.capture_once("manual") is True
    assert ocr.call_args[0]["size"] == (800, 600)
    assert ocr.call_args[0]["scale"] == 2.0


def test_ocr_ignores_tiny_window_rect(tmp_path):
    """窗口矩形过小时不裁剪，直接用全屏图。"""
    uia = FakeUia(text="短", window_rect=(0, 0, 50, 40))
    ocr = FakeOcrChain(text="短")
    service = _service(tmp_path, uia=uia, ocr_chain=ocr)
    assert service.capture_once("manual") is True
    assert ocr.call_args[0]["size"] == (1600, 900)


# ---- UIA 手动测试 ----


def test_uia_test_returns_snapshot(tmp_path):
    """手动测试返回可访问性树快照与前 N 个节点。"""
    uia = FakeUia(text="测试文本")
    service = _service(tmp_path, uia=uia)
    payload = service.uia_test(max_elements=1)
    assert payload["ok"] is True
    snapshot = payload["snapshot"]
    assert snapshot["app"] == "chrome.exe"
    assert snapshot["title"] == "示例页面"
    assert snapshot["url"] == "https://example.com/page"
    assert snapshot["elements"] == 2
    assert len(snapshot["nodes"]) == 1
    assert snapshot["nodes"][0]["role"] == "Window"
    assert service.status()["uia"]["last"]["elements"] == 2


def test_uia_test_unavailable_reports_reason(tmp_path):
    """UIA 不可用时返回中文原因。"""
    uia = FakeUia(available=False, detail="UI Automation 仅 Windows 支持")
    service = _service(tmp_path, uia=uia)
    payload = service.uia_test()
    assert payload["ok"] is False
    assert payload["error"] == "UI Automation 仅 Windows 支持"
    assert payload["snapshot"] is None


def test_uia_test_exception_reports_reason(tmp_path):
    """读取抛异常时返回失败原因，不向外抛。"""
    uia = FakeUia(read_raises=True)
    service = _service(tmp_path, uia=uia)
    payload = service.uia_test()
    assert payload["ok"] is False
    assert "读取失败" in payload["error"]


def test_uia_test_error_only_snapshot_reports_failure(tmp_path):
    """快照只有错误没有文本时按失败返回。"""
    uia = FakeUia(text="", error="UIA 读取超时（1500 ms）")
    service = _service(tmp_path, uia=uia)
    payload = service.uia_test()
    assert payload["ok"] is False
    assert "超时" in payload["error"]


def test_uia_probe_failure_falls_back_to_app_tracker(tmp_path):
    """UIA 前台探测异常时回退到前台应用源。"""

    class BrokenProbeUia(FakeUia):
        def probe(self) -> dict:
            raise RuntimeError("probe boom")

    service = _service(tmp_path, uia=BrokenProbeUia())
    info = service._foreground_info()
    assert info["hwnd"] == 0
    assert info["process"] == "chrome.exe"


def test_uia_read_failure_still_saves_frame(tmp_path):
    """读树抛异常时降级为 OCR，帧仍保存。"""
    uia = FakeUia(read_raises=True)
    ocr = FakeOcrChain(text="OCR 文本")
    service = _service(tmp_path, uia=uia, ocr_chain=ocr)
    assert service.capture_once("manual") is True
    frame = service.frames(5)["frames"][0]
    assert frame["text_source"] == "ocr"
    assert service.status()["uia"]["last"]["error"].startswith("读取失败")
