# -*- coding: utf-8 -*-
"""预览前台应用时间线：窗口切换结算、增量时长与平台降级。"""

import sys
from datetime import datetime, timedelta

from pc_sensor.preview.apps import AppTimelineTracker, WindowSnapshot

_BASE = datetime(2026, 11, 18, 12, 0, 0)


def _provider_from(windows):
    """按顺序返回窗口快照的假来源。"""
    items = list(windows)

    def _next():
        if not items:
            return None
        return items.pop(0)

    return _next


def test_first_poll_records_current_without_event():
    tracker = AppTimelineTracker(
        window_provider=_provider_from([WindowSnapshot("chrome.exe", "页面", 1)])
    )
    result = tracker.poll(_BASE)
    assert result["changed"] is False
    assert result["event"] is None
    assert result["elapsed"] == []
    assert result["current"] == {"process": "chrome.exe", "title": "页面", "seconds": 0}


def test_same_window_accumulates_increment_only():
    windows = [
        WindowSnapshot("chrome.exe", "页面", 1),
        WindowSnapshot("chrome.exe", "页面", 1),
        WindowSnapshot("chrome.exe", "页面", 1),
    ]
    tracker = AppTimelineTracker(window_provider=_provider_from(windows))
    tracker.poll(_BASE)
    second = tracker.poll(_BASE + timedelta(seconds=2))
    third = tracker.poll(_BASE + timedelta(seconds=4))
    assert second["event"] is None
    assert second["elapsed"][0]["seconds"] == 2.0
    assert third["elapsed"][0]["seconds"] == 2.0
    assert third["current"]["seconds"] == 4


def test_window_change_settles_previous_segment():
    windows = [
        WindowSnapshot("chrome.exe", "页面 A", 1),
        WindowSnapshot("chrome.exe", "页面 A", 1),
        WindowSnapshot("code.exe", "编辑器", 2),
    ]
    tracker = AppTimelineTracker(window_provider=_provider_from(windows))
    tracker.poll(_BASE)
    tracker.poll(_BASE + timedelta(seconds=2))
    changed = tracker.poll(_BASE + timedelta(seconds=4))
    assert changed["changed"] is True
    event = changed["event"]
    assert event["process"] == "chrome.exe"
    assert event["title"] == "页面 A"
    assert event["seconds"] == 4
    assert event["ts"].startswith("2026-11-18T12:00:00")
    # 增量只补上次采样到切换时刻的部分，避免与整段事件重复计数
    assert changed["elapsed"][0]["seconds"] == 2.0
    assert changed["current"]["process"] == "code.exe"
    assert changed["current"]["seconds"] == 0


def test_title_change_starts_new_segment():
    windows = [
        WindowSnapshot("chrome.exe", "页面 A", 1),
        WindowSnapshot("chrome.exe", "页面 B", 1),
    ]
    tracker = AppTimelineTracker(window_provider=_provider_from(windows))
    tracker.poll(_BASE)
    changed = tracker.poll(_BASE + timedelta(seconds=3))
    assert changed["changed"] is True
    assert changed["event"]["title"] == "页面 A"
    assert changed["event"]["seconds"] == 3


def test_missing_window_keeps_previous_segment():
    windows = [
        WindowSnapshot("chrome.exe", "页面", 1),
        None,
    ]
    tracker = AppTimelineTracker(window_provider=_provider_from(windows))
    tracker.poll(_BASE)
    result = tracker.poll(_BASE + timedelta(seconds=2))
    assert result["changed"] is False
    assert result["event"] is None
    assert result["elapsed"][0]["seconds"] == 2.0
    assert result["current"]["process"] == "chrome.exe"


def test_repeated_missing_window_sets_detail_then_clears_on_recovery():
    """连续 3 次读不到窗口时 detail 如实说明，恢复一次后清空；available 不变。"""
    windows = [None, None, None, WindowSnapshot("chrome.exe", "页面", 1)]
    tracker = AppTimelineTracker(window_provider=_provider_from(windows))
    tracker.poll(_BASE)
    tracker.poll(_BASE + timedelta(seconds=2))
    assert tracker.detail == ""
    assert tracker.available is True
    tracker.poll(_BASE + timedelta(seconds=4))
    assert tracker.available is True
    assert tracker.detail != ""
    assert "读不到前台窗口" in tracker.detail
    tracker.poll(_BASE + timedelta(seconds=6))
    assert tracker.available is True
    assert tracker.detail == ""


def test_provider_exception_also_counts_as_missing_window():
    """窗口来源抛异常与返回 None 同样计入连续失败。"""

    def boom():
        raise RuntimeError("模拟窗口读取失败")

    tracker = AppTimelineTracker(window_provider=boom)
    for offset in range(3):
        tracker.poll(_BASE + timedelta(seconds=offset * 2))
    assert tracker.detail
    assert "读不到前台窗口" in tracker.detail


def test_current_reports_live_seconds():
    tracker = AppTimelineTracker(
        window_provider=_provider_from([WindowSnapshot("chrome.exe", "页面", 1)])
    )
    tracker.poll(_BASE)
    current = tracker.current(_BASE + timedelta(seconds=7))
    assert current == {"process": "chrome.exe", "title": "页面", "seconds": 7}


def test_dict_window_snapshot_supported():
    tracker = AppTimelineTracker(
        window_provider=lambda: {"process": "vscode", "title": "文件", "pid": 3}
    )
    result = tracker.poll(_BASE)
    assert result["current"]["process"] == "vscode"


def test_unsupported_platform_is_unavailable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "plan9")
    tracker = AppTimelineTracker()
    assert tracker.available is False
    assert tracker.detail
    result = tracker.poll(_BASE)
    assert result == {"changed": False, "event": None, "elapsed": [], "current": None}


def test_linux_without_display_is_unavailable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    tracker = AppTimelineTracker()
    assert tracker.available is False
    assert "图形显示" in tracker.detail
