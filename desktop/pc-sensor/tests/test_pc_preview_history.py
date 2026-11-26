# -*- coding: utf-8 -*-
"""采集历史 / 单帧详情 / 立即采集 / 帧事件（契约 §1.1-§1.3、§1.6）。"""

import json

import pytest

from pc_sensor.preview.service import (
    ELEMENTS_PREVIEW_LIMIT,
    HISTORY_LIMIT_MAX,
    TEXT_HEAD_MAX_CHARS,
    PreviewService,
    frame_summary,
    text_head,
)
from pc_sensor.preview.uia import UiaNode
from test_pc_preview_fakes import (
    FakeCapturer,
    FakeOcrChain,
    FakeUia,
    make_service,
    solid_image,
)

# preview.history 摘要的字段集合与顺序（契约 §1.1 + uid / text_head / ocr_skip）
SUMMARY_FIELDS = [
    "id",
    "uid",
    "ts",
    "trigger",
    "trigger_detail",
    "process",
    "title",
    "text_source",
    "text_chars",
    "ocr_engine",
    "ocr_chars",
    "ocr_ms",
    "elements",
    "aligned",
    "deduped_hits",
    "text_head",
    "ocr_skip",
]

# 完整帧（preview.frame）应有的字段集合（与 store.frames() 单条一致）
FULL_FRAME_FIELDS = {
    "id",
    "uid",
    "ts",
    "thumb",
    "width",
    "height",
    "change_ratio",
    "process",
    "title",
    "ocr",
    "ocr_skip",
    "trigger",
    "trigger_detail",
    "text_source",
    "text",
    "text_chars",
    "text_hash",
    "aligned",
    "deduped_hits",
    "uia",
    "elements_preview",
}


def _service(tmp_path, **overrides) -> PreviewService:
    """构造可重复抓屏的服务（默认一直抓到白图）。"""
    overrides.setdefault("capturer", FakeCapturer(repeat=solid_image()))
    return make_service(tmp_path, **overrides)


# ============================================================
# preview.history
# ============================================================


def test_history_empty_returns_capacity(tmp_path):
    """没有帧时 total=0，但仍透出环形缓冲容量。"""
    service = make_service(tmp_path)

    history = service.history()

    assert history == {"total": 0, "capacity": 20, "frames": []}


def test_history_summary_fields_and_order(tmp_path):
    """摘要字段集合与顺序固定，且不含缩略图 / 正文 / OCR 正文 / 元素表。"""
    service = _service(tmp_path)
    assert service.capture_once() is True

    history = service.history()

    assert set(history) == {"total", "capacity", "frames"}
    assert history["total"] == 1
    assert history["capacity"] == 20
    summary = history["frames"][0]
    assert list(summary) == SUMMARY_FIELDS
    assert set(summary) == set(SUMMARY_FIELDS)
    for forbidden in ("thumb", "text", "ocr", "elements_preview", "uia"):
        assert forbidden not in summary
    assert summary["id"].startswith("f")
    assert summary["trigger"] == "manual"
    assert summary["trigger_detail"] == ""
    assert summary["process"] == "chrome.exe"
    assert summary["title"] == "示例页面"
    assert summary["text_source"] in ("uia", "hybrid")
    assert summary["text_chars"] > 0
    assert summary["elements"] == 2
    assert summary["aligned"] is True
    assert summary["deduped_hits"] == 0
    assert summary["text_head"]
    assert len(summary["text_head"]) <= TEXT_HEAD_MAX_CHARS


def test_history_newest_first(tmp_path):
    """历史按新 -> 旧排列。"""
    service = _service(tmp_path)
    for index in range(3):
        assert service.capture_once(detail=f"第 {index} 次") is True

    frames = service.history()["frames"]

    assert [item["trigger_detail"] for item in frames] == [
        "第 2 次",
        "第 1 次",
        "第 0 次",
    ]


def test_history_limit_is_clamped(tmp_path):
    """limit 夹紧到 1..60。"""
    service = _service(tmp_path)
    for _ in range(3):
        assert service.capture_once() is True

    assert len(service.history(0)["frames"]) == 1
    assert len(service.history(-5)["frames"]) == 1
    assert len(service.history(999)["frames"]) == 3
    assert len(service.history(2)["frames"]) == 2


def test_history_capacity_follows_max_frames(tmp_path):
    """capacity 等于环形缓冲容量（即配置的 max_frames），total 是当前帧数。"""
    service = _service(tmp_path)
    service.update_config({"max_frames": 3})
    for _ in range(5):
        assert service.capture_once() is True

    history = service.history(HISTORY_LIMIT_MAX)

    assert history["capacity"] == 3
    assert history["total"] == 3
    assert len(history["frames"]) == 3


# ============================================================
# preview.frame
# ============================================================


def test_frame_returns_full_record(tmp_path):
    """按 id 取到完整帧（含缩略图 / 正文 / OCR / 元素表），字段与 frames() 一致。"""
    service = _service(tmp_path)
    assert service.capture_once() is True
    frame_id = service.history()["frames"][0]["id"]

    record = service.frame(frame_id)

    assert isinstance(record, dict)
    assert set(record) == FULL_FRAME_FIELDS
    assert record == service.frames(1)["frames"][0]
    assert record["thumb"].startswith("data:image/jpeg;base64,")
    assert record["text"].startswith("可访问性树文本")
    assert record["elements_preview"][0]["role"] == "Window"
    assert "jpeg" not in record
    assert record["ocr"]["engine"] == "fake-ocr"


def test_frame_missing_or_evicted_returns_none(tmp_path):
    """不存在的 id、或已被淘汰的旧帧返回 None。"""
    service = _service(tmp_path)
    assert service.capture_once() is True
    old_id = service.history()["frames"][0]["id"]
    assert service.frame("f404") is None

    service.update_config({"max_frames": 1})
    assert service.capture_once() is True

    assert service.frame(old_id) is None
    assert service.frame("f404") is None


# ============================================================
# preview.capture
# ============================================================


def test_capture_now_success_returns_frame_id(tmp_path):
    """立即采集成功：ok=true，id 指向刚存下的那一帧。"""
    service = _service(tmp_path)

    result = service.capture_now()

    assert set(result) == {"ok", "id", "reason"}
    assert result["ok"] is True
    assert result["reason"] == ""
    assert result["id"] == service.history()["frames"][0]["id"]
    assert service.history()["frames"][0]["trigger"] == "manual"


def test_capture_now_reports_disabled(tmp_path):
    """总开关关闭时给中文原因，且不产生帧。"""
    service = _service(tmp_path)
    service.update_config({"enabled": False})

    result = service.capture_now()

    assert result == {"ok": False, "id": "", "reason": "本地数据预览未启用"}
    assert service.history()["total"] == 0


def test_capture_now_reports_screen_source_disabled(tmp_path):
    """屏幕数据源关闭时给中文原因。"""
    service = _service(tmp_path)
    service.update_config({"sources": {"screen": False}})

    result = service.capture_now()

    assert result["ok"] is False
    assert result["id"] == ""
    assert result["reason"] == "屏幕帧数据源已关闭"


def test_capture_now_reports_privacy_hit(tmp_path):
    """命中隐私进程名单时给中文原因并计数。"""
    service = _service(tmp_path, uia=FakeUia(app="KeePass.exe"))
    service.update_config({"privacy": {"skip_processes": ["keepass.exe"]}})

    result = service.capture_now()

    assert result["ok"] is False
    assert result["id"] == ""
    assert result["reason"] == "命中隐私进程名单，已跳过本次采集"
    assert service.history()["total"] == 0
    assert service.status()["counters"]["skipped_privacy"] == 1


def test_capture_now_reports_grab_failure(tmp_path):
    """截屏失败（抓不到图像）时给中文原因。"""
    service = make_service(tmp_path, capturer=FakeCapturer())

    result = service.capture_now()

    assert result["ok"] is False
    assert result["id"] == ""
    assert result["reason"].startswith("截屏失败")


def test_capture_now_reports_unavailable_capturer(tmp_path):
    """截屏后端不可用时透出后端自己的中文原因。"""

    class UnavailableCapturer(FakeCapturer):
        available = False
        detail = "没有图形显示"

    service = make_service(tmp_path, capturer=UnavailableCapturer())

    result = service.capture_now()

    assert result == {"ok": False, "id": "", "reason": "没有图形显示"}


# ============================================================
# text_head / 摘要纯函数
# ============================================================


def test_text_head_collapses_whitespace(tmp_path):
    """多行正文压成单行（换行与连续空白变单空格）。"""
    service = _service(
        tmp_path,
        uia=FakeUia(text="第一行\n\n第二行\t  结束"),
        ocr_chain=FakeOcrChain(text=""),
    )
    assert service.capture_once() is True

    summary = service.history()["frames"][0]

    assert summary["text_head"] == "第一行 第二行 结束"
    assert "\n" not in summary["text_head"]


def test_text_head_is_truncated(tmp_path):
    """正文超过 120 字时只保留前 120 字。"""
    long_text = "字" * (TEXT_HEAD_MAX_CHARS * 3)
    service = _service(
        tmp_path, uia=FakeUia(text=long_text), ocr_chain=FakeOcrChain(text="")
    )
    assert service.capture_once() is True

    head = service.history()["frames"][0]["text_head"]

    assert len(head) == TEXT_HEAD_MAX_CHARS
    assert head == "字" * TEXT_HEAD_MAX_CHARS


def test_text_head_empty_without_text(tmp_path):
    """没有文本时 text_head 为空串。"""
    service = _service(
        tmp_path, uia=FakeUia(text=""), ocr_chain=FakeOcrChain(text="")
    )
    assert service.capture_once() is True

    assert service.history()["frames"][0]["text_head"] == ""


def test_text_head_helper_and_frame_summary_tolerate_missing_fields():
    """纯函数对缺失字段 / 非字典输入降级为空值，不抛异常。"""
    assert text_head(None) == ""
    assert text_head("  a\n b  ") == "a b"
    assert text_head("x" * 500, limit=10) == "x" * 10
    summary = frame_summary({})
    assert list(summary) == SUMMARY_FIELDS
    assert summary["id"] == ""
    assert summary["text_chars"] == 0
    assert summary["elements"] == 0
    assert summary["aligned"] is True
    assert summary["text_head"] == ""
    assert frame_summary({"ocr": None, "uia": None})["ocr_engine"] == ""


# ============================================================
# 帧事件（preview.frame）
# ============================================================


def test_frame_listener_receives_summary_once(tmp_path):
    """每存一帧推送一次摘要，内容与 preview.history 条目同构。"""
    service = _service(tmp_path)
    events: list[dict] = []
    service.set_frame_listener(events.append)

    assert service.capture_once() is True

    assert len(events) == 1
    assert events[0] == service.history()["frames"][0]
    assert list(events[0]) == SUMMARY_FIELDS


def test_frame_listener_not_called_on_dedup(tmp_path):
    """去重命中（只把触发挂到上一帧）不推送事件。"""
    service = _service(tmp_path)
    events: list[dict] = []
    service.set_frame_listener(events.append)

    assert service.capture_once("visual_change", "第一次") is True
    assert service.capture_once("visual_change", "第二次") is False

    assert len(events) == 1
    assert service.history()["total"] == 1
    assert service.history()["frames"][0]["deduped_hits"] == 1


def test_frame_listener_not_called_on_failure(tmp_path):
    """采集失败（未启用 / 屏幕源关闭）不推送事件。"""
    service = _service(tmp_path)
    events: list[dict] = []
    service.set_frame_listener(events.append)

    service.update_config({"sources": {"screen": False}})
    assert service.capture_now()["ok"] is False
    service.update_config({"enabled": False, "sources": {"screen": True}})
    assert service.capture_now()["ok"] is False

    assert events == []


def test_frame_listener_failure_does_not_break_capture(tmp_path):
    """监听器抛异常时采集仍然成功（事件失败只记日志）。"""
    service = _service(tmp_path)

    def _boom(_summary):
        raise RuntimeError("监听器炸了")

    service.set_frame_listener(_boom)

    assert service.capture_once() is True
    assert service.history()["total"] == 1


def test_frame_listener_can_be_cleared(tmp_path):
    """传 None 取消注册后不再推送。"""
    service = _service(tmp_path)
    events: list[dict] = []
    service.set_frame_listener(events.append)
    service.set_frame_listener(None)

    assert service.capture_once() is True

    assert events == []


def test_frame_listener_does_not_receive_thumb_or_text(tmp_path):
    """事件载荷是摘要：不含缩略图与完整正文。"""
    service = _service(tmp_path)
    events: list[dict] = []
    service.set_frame_listener(events.append)

    assert service.capture_once() is True

    payload = events[0]
    assert "thumb" not in payload
    assert "text" not in payload
    assert payload["text_chars"] >= len(payload["text_head"])


# ============================================================
# 元素表上限与单帧体积
# ============================================================


def test_elements_preview_limit_is_120(tmp_path):
    """单帧元素表最多 120 条，但 elements 计数仍是真实节点数。"""
    nodes = [
        UiaNode(role="Button", name=f"按钮 {index}", value="", depth=1)
        for index in range(150)
    ]
    service = _service(tmp_path, uia=FakeUia(nodes=nodes, text="元素很多" * 10))
    assert service.capture_once() is True

    record = service.frames(1)["frames"][0]

    assert ELEMENTS_PREVIEW_LIMIT == 120
    assert len(record["elements_preview"]) == 120
    assert record["uia"]["elements"] == 150
    assert record["elements_preview"][0]["name"] == "按钮 0"
    assert record["elements_preview"][-1]["name"] == "按钮 119"


def test_frame_json_stays_far_below_line_limit(tmp_path):
    """最坏情况（120 条超长元素 + 长正文）单帧 JSON 仍远低于 16 MiB 行上限。"""
    long_field = "长" * 2048
    nodes = [
        UiaNode(role=long_field, name=long_field, value=long_field, depth=2)
        for _ in range(ELEMENTS_PREVIEW_LIMIT)
    ]
    service = _service(
        tmp_path,
        uia=FakeUia(nodes=nodes, text="正" * 4000),
        ocr_chain=FakeOcrChain(text="文" * 4000),
    )
    assert service.capture_once() is True
    frame_id = service.history()["frames"][0]["id"]

    record = service.frame(frame_id)
    size = len(json.dumps(record, ensure_ascii=False).encode("utf-8"))

    assert len(record["elements_preview"]) == ELEMENTS_PREVIEW_LIMIT
    assert size < 4 * 1024 * 1024, f"单帧 JSON 过大: {size} 字节"


if __name__ == "__main__":  # pragma: no cover - 手动运行入口
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_capture_now_reports_grab_exception(tmp_path):
    """截屏抛异常时给中文原因，不让异常冒到 RPC 层。"""

    class _ExplodingCapturer(FakeCapturer):
        def grab(self):
            raise RuntimeError("mss 抓屏失败")

    service = make_service(tmp_path, capturer=_ExplodingCapturer())

    result = service.capture_now()

    assert result["ok"] is False
    assert result["id"] == ""
    assert result["reason"].startswith("截屏失败")
    assert "mss 抓屏失败" in result["reason"]
