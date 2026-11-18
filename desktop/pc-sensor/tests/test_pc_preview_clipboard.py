# -*- coding: utf-8 -*-
"""预览剪贴板：去重、空文本忽略、超长截断与不可用降级。"""

import sys

from pc_sensor.preview.clipboard import CLIPBOARD_MAX_CHARS, ClipboardReader


def test_injected_reader_returns_first_text():
    reader = ClipboardReader(read_text=lambda: "剪贴板内容")
    item = reader.poll()
    assert item == {"text": "剪贴板内容", "chars": 5, "truncated": False}
    assert reader.available is True


def test_deduplicates_identical_text():
    reader = ClipboardReader(read_text=lambda: "同一段文本")
    assert reader.poll() is not None
    assert reader.poll() is None


def test_new_text_is_returned_again():
    texts = ["第一段", "第一段", "第二段"]
    reader = ClipboardReader(read_text=lambda: texts.pop(0))
    assert reader.poll()["text"] == "第一段"
    assert reader.poll() is None
    assert reader.poll()["text"] == "第二段"


def test_empty_and_whitespace_text_ignored():
    reader = ClipboardReader(read_text=lambda: "   \n\t  ")
    assert reader.poll() is None


def test_long_text_truncated_with_marker():
    long_text = "长" * (CLIPBOARD_MAX_CHARS + 500)
    reader = ClipboardReader(read_text=lambda: long_text)
    item = reader.poll()
    assert item["truncated"] is True
    assert item["chars"] == CLIPBOARD_MAX_CHARS
    assert len(item["text"]) == CLIPBOARD_MAX_CHARS


def test_reader_exception_degrades_to_none():
    def boom():
        raise RuntimeError("读取失败")

    reader = ClipboardReader(read_text=boom)
    assert reader.poll() is None
    assert "读取失败" in reader.detail


def test_unsupported_platform_is_unavailable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "plan9")
    reader = ClipboardReader()
    assert reader.available is False
    assert reader.detail
    assert reader.poll() is None


def test_linux_without_display_is_unavailable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    reader = ClipboardReader()
    assert reader.available is False
    assert "图形显示" in reader.detail
    assert reader.poll() is None
