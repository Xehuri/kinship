# -*- coding: utf-8 -*-
"""预览存储：环形缓冲淘汰、计数、活跃度分钟桶、今日应用时长聚合。"""

from pc_sensor.preview.store import PreviewStore, RingBuffer


def test_ring_buffer_evicts_oldest():
    ring = RingBuffer(3)
    for index in range(5):
        ring.append(index)
    assert len(ring) == 3
    assert ring.snapshot() == [2, 3, 4]


def test_ring_buffer_set_capacity_shrinks_to_latest():
    ring = RingBuffer(5)
    for index in range(5):
        ring.append(index)
    ring.set_capacity(2)
    assert ring.snapshot() == [3, 4]
    assert ring.capacity == 2


def test_frames_serialization_hides_full_jpeg():
    store = PreviewStore(max_frames=3)
    frame_id = store.add_frame(
        {"ts": "2026-11-18T12:00:00+08:00", "thumb": "data:image/jpeg;base64,AA", "ocr": None},
        jpeg=b"\xff\xd8full",
    )
    assert frame_id == "f1"
    frames = store.frames(12)
    assert len(frames) == 1
    assert frames[0]["id"] == "f1"
    assert "_jpeg" not in frames[0]
    assert store.frame_bytes("f1") == b"\xff\xd8full"
    assert store.frame_bytes("f404") is None


def test_frames_evicted_by_ring_capacity():
    store = PreviewStore(max_frames=3)
    for index in range(5):
        store.add_frame({"ts": f"t{index}", "thumb": "data:,"})
    frames = store.frames(10)
    assert [frame["id"] for frame in frames] == ["f5", "f4", "f3"]
    assert store.frame_count() == 3
    assert store.frame_bytes("f1") is None


def test_skipped_and_ocr_counters():
    store = PreviewStore()
    store.inc_skipped_frames()
    store.inc_skipped_frames()
    store.add_frame({"ts": "t", "ocr": {"text": "识别到文字"}})
    store.add_frame({"ts": "t", "ocr": {"text": ""}})
    counters = store.counters()
    assert counters["frames"] == 2
    assert counters["skipped_frames"] == 2
    assert counters["ocr_texts"] == 1


def test_clipboard_ids_and_eviction():
    store = PreviewStore(max_clipboard=2)
    for index in range(3):
        store.add_clipboard({"ts": "t", "chars": index, "text": f"文本{index}"})
    items = store.clipboard(10)
    assert [item["id"] for item in items] == ["c3", "c2"]
    assert items[0]["text"] == "文本2"


def test_app_events_ring_keeps_latest_200():
    store = PreviewStore()
    for index in range(205):
        store.add_app_event({"ts": f"t{index}", "process": "chrome.exe", "seconds": index})
    events = store.app_events(1000)
    assert len(events) == 200
    assert events[0]["ts"] == "t204"
    assert events[-1]["ts"] == "t5"


def test_activity_minute_buckets_and_retention():
    store = PreviewStore(max_activity_minutes=3)
    for minute in ("12:00", "12:01", "12:02", "12:03", "12:04"):
        store.add_activity(minute, 2.0)
    minutes = store.activity(10)
    assert [item["minute"] for item in minutes] == ["12:02", "12:03", "12:04"]
    assert [item["active_seconds"] for item in minutes] == [2, 2, 2]


def test_activity_accumulates_and_rounds():
    store = PreviewStore()
    store.add_activity("12:30", 1.4)
    store.add_activity("12:30", 1.4)
    minutes = store.activity(30)
    assert minutes == [{"minute": "12:30", "active_seconds": 3}]


def test_activity_ignores_invalid_values():
    store = PreviewStore()
    store.add_activity("", 2.0)
    store.add_activity("12:30", 0)
    store.set_idle_seconds(-5)
    assert store.activity(30) == []
    assert store.idle_seconds() == 0.0


def test_apps_today_aggregates_by_process_with_share():
    store = PreviewStore()
    store.add_app_seconds("chrome.exe", "页面一", 10.0)
    store.add_app_seconds("chrome.exe", "页面二", 5.0)
    store.add_app_seconds("code.exe", "", 5.0)
    today = store.apps_today()
    assert today[0] == {
        "process": "chrome.exe",
        "title": "页面二",
        "seconds": 15,
        "share": 0.75,
    }
    assert today[1]["process"] == "code.exe"
    assert today[1]["seconds"] == 5
    assert today[1]["share"] == 0.25
    assert store.apps_total_seconds() == 20


def test_apps_today_resets_when_day_changes():
    store = PreviewStore()
    store.add_app_seconds("chrome.exe", "页面", 10.0)
    # 模拟跨天：今日键指向上一天，下一次写入应清空旧聚合
    store._today_key = "1999-01-01"
    store.add_app_seconds("notepad.exe", "文档", 2.0)
    today = store.apps_today()
    assert len(today) == 1
    assert today[0]["process"] == "notepad.exe"
    assert store.apps_total_seconds() == 2


def test_set_limits_shrinks_frames():
    store = PreviewStore(max_frames=5)
    for index in range(5):
        store.add_frame({"ts": f"t{index}"})
    store.set_limits(max_frames=2, max_clipboard=1)
    assert store.frame_count() == 2
    assert [frame["id"] for frame in store.frames(10)] == ["f5", "f4"]


def test_last_frame_at_tracks_latest():
    store = PreviewStore()
    assert store.last_frame_at() is None
    store.add_frame({"ts": "2026-11-18T12:00:00+08:00"})
    assert store.last_frame_at() == "2026-11-18T12:00:00+08:00"
    store.clear_frames()
    assert store.last_frame_at() is None
