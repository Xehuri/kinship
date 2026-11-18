# -*- coding: utf-8 -*-
"""预览活跃度：采样判定、分钟桶键与平台降级。"""

import re
import sys
from datetime import datetime

from pc_sensor.preview.activity import ACTIVITY_IDLE_THRESHOLD, ActivitySampler
from pc_sensor.preview.store import PreviewStore


def test_active_when_idle_within_threshold():
    sampler = ActivitySampler(idle_provider=lambda: 30.0)
    sample = sampler.sample()
    assert sample["available"] is True
    assert sample["active"] is True
    assert sample["idle_seconds"] == 30.0
    assert re.match(r"^\d{2}:\d{2}$", sample["minute"])


def test_threshold_boundary_is_active():
    sampler = ActivitySampler(idle_provider=lambda: ACTIVITY_IDLE_THRESHOLD)
    assert sampler.sample()["active"] is True


def test_inactive_when_idle_beyond_threshold():
    sampler = ActivitySampler(idle_provider=lambda: ACTIVITY_IDLE_THRESHOLD + 1)
    assert sampler.sample()["active"] is False


def test_negative_idle_clamped_to_zero():
    sampler = ActivitySampler(idle_provider=lambda: -10.0)
    sample = sampler.sample()
    assert sample["idle_seconds"] == 0.0
    assert sample["active"] is True


def test_provider_error_degrades_with_reason():
    def boom():
        raise RuntimeError("GetLastInputInfo 失败")

    sampler = ActivitySampler(idle_provider=boom)
    sample = sampler.sample()
    assert sample["available"] is False
    assert "GetLastInputInfo 失败" in sampler.detail


def test_minute_key_comes_from_supplied_clock():
    sampler = ActivitySampler(idle_provider=lambda: 1.0)
    sample = sampler.sample(now=datetime(2026, 11, 18, 9, 7, 30))
    assert sample["minute"] == "09:07"


def test_service_style_accumulation_into_minute_bucket():
    store = PreviewStore()
    sampler = ActivitySampler(idle_provider=lambda: 5.0, interval_seconds=2.0)
    for _ in range(3):
        sample = sampler.sample(now=datetime(2026, 11, 18, 12, 30, 0))
        if sample["active"]:
            store.add_activity(sample["minute"], sampler.interval_seconds)
    assert store.activity(30) == [{"minute": "12:30", "active_seconds": 6}]


def test_non_windows_without_provider_is_unavailable():
    if sys.platform == "win32":  # pragma: no cover - Windows 上跳过
        return
    sampler = ActivitySampler()
    assert sampler.available is False
    assert sampler.detail
    assert sampler.sample()["available"] is False
