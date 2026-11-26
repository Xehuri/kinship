# -*- coding: utf-8 -*-
"""PC 采集「数据预览」可选上传：后端接收与落盘测试（契约 §2.2 / §3）。

覆盖：
  1. 单条 pc_preview 落 daily/{事件日期}/pc_preview.jsonl，payload 字段原样保留；
  2. 混合批次（pc_window / pc_idle + pc_preview）分别写 perception.jsonl 与
     pc_preview.jsonl，互不混入；
  3. preview_count / count 正确（count=总成功数，preview_count=预览条数），
     纯旧事件批次 preview_count 恒为 0；
  4. 空 events 返回全 0；
  5. 非法 t_iso 按 `_event_date` 语义 fail-soft 到「今天」桶并留一条 warning，
     绝不静默写进编造出来的日期；
  6. 无 Bearer token 返回 401（AuthMiddleware；公开路径白名单未改动）；
  7. preview_store 自身契约：非法 date_str fail-loud 抛 ValueError（不吞成
     False）、写盘失败返回 False 并记 warning、追加写每行一个 JSON 且中文
     不转义。

临时数据根：conftest 已把 DATA_DIR/AI 根重定向到 session 级临时根；本文件每个
用例再把 perception_store._DATA_BASE 指到 tmp_path（preview_store 复用同一
快照取每日根），绝不触碰生产 ai/data。
"""

import json
import logging
import os

import pytest

from config.config import get_config
from routers import pc as pc_router
from services import perception_store, preview_store

_TEST_HOST = f"localhost:{get_config().BACKEND_HTTPS_PORT}"

# 契约 §2.2 示例形状的预览帧时间（事件日期 2026-11-25）
_PREVIEW_TS = "2026-11-25T11:26:21.123456+08:00"
_PREVIEW_DATE = "2026-11-25"


@pytest.fixture
def daily_root(tmp_path, monkeypatch):
    """每个用例独立的每日数据根（与生产 ai/data 完全隔离）。"""
    base = str(tmp_path / "daily")
    monkeypatch.setattr(perception_store, "_DATA_BASE", base)
    return base


@pytest.fixture(autouse=True)
def _clear_preview_dedupe():
    """pc_preview 去重表是进程级内存状态：每例清空，避免跨用例互相拦截。"""
    pc_router._reset_preview_dedupe()
    yield


def _post_sync(client, auth_headers, events,
               agent_id="agent-preview", agent_name="预览测试机"):
    return client.post(
        "/api/pc/sync",
        json={"agent_id": agent_id, "agent_name": agent_name, "events": events},
        headers={**auth_headers, "host": _TEST_HOST},
    )


def _preview_payload():
    text = "融合文本：一段结构化文本"
    ocr_text = "OCR 文本：界面上的一行字"
    return {
        "frame_id": "f42",
        "ts": _PREVIEW_TS,
        "process": "chrome.exe",
        "title": "示例窗口标题",
        "url": "https://example.com/page?q=1",
        "trigger": "app_switch",
        "trigger_detail": "Code.exe -> chrome.exe",
        "text_source": "hybrid",
        "text": text,
        "text_chars": len(text),
        "ocr_engine": "winsdk",
        "ocr_text": ocr_text,
        "ocr_ms": 25,
        "ocr_skip": "",
        "elements": 128,
        "change_ratio": 0.0312,
        "aligned": True,
        "deduped_hits": 0,
        "width": 1920,
        "height": 1080,
        "truncated": False,
    }


def _preview_event(**overrides):
    event = {
        "type": "pc_preview",
        "t": "11:26:21",
        "t_iso": _PREVIEW_TS,
        "payload": _preview_payload(),
    }
    event.update(overrides)
    return event


def _daily_file(daily_root, date_str, filename):
    return os.path.join(daily_root, date_str, filename)


def _read_jsonl(path):
    assert os.path.exists(path), f"期望落盘文件不存在: {path}"
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _window_event():
    return {
        "type": "pc_window",
        "t": "10:00:00",
        "t_iso": "2026-11-25T10:00:00+08:00",
        "payload": {"process": "code.exe", "title": "编辑器窗口", "pid": 1234},
    }


def _idle_event():
    return {
        "type": "pc_idle",
        "t": "10:00:05",
        "t_iso": "2026-11-25T10:00:05+08:00",
        "payload": {"state": "idle", "idle_seconds": 60},
    }


class TestPcPreviewIngest:
    """POST /api/pc/sync 接收 pc_preview 事件"""

    def test_single_preview_lands_in_event_date_bucket(self, client, auth_headers, daily_root):
        """单条预览落事件日期桶，payload 文本与元数据原样保留。"""
        expected_payload = _preview_payload()

        resp = _post_sync(client, auth_headers, [_preview_event()])

        assert resp.status_code == 200
        assert resp.json() == {
            "success": True, "count": 1, "total": 1,
            "preview_count": 1, "image_count": 0, "deduped_count": 0,
        }

        rows = _read_jsonl(_daily_file(daily_root, _PREVIEW_DATE, "pc_preview.jsonl"))
        assert len(rows) == 1
        entry = rows[0]
        assert entry["type"] == "pc_preview"
        assert entry["t_iso"] == _PREVIEW_TS
        assert entry["_source"] == "pc_sensor"
        # 契约 §3.1 条目形状：预览条目不含 t 字段
        assert "t" not in entry
        assert entry["_agent_id"] == "agent-preview"
        assert entry["_agent_name"] == "预览测试机"
        # payload 原样保留（含空串 ocr_skip、False 的 truncated），且只含契约字段
        assert entry["payload"] == expected_payload
        # 契约 §7：预览数据绝不混入 perception.jsonl
        assert not os.path.exists(
            _daily_file(daily_root, _PREVIEW_DATE, "perception.jsonl"))

    def test_mixed_batch_splits_perception_and_preview_files(
            self, client, auth_headers, daily_root, caplog):
        """混合批次：旧事件进 perception.jsonl，预览进 pc_preview.jsonl。"""
        second_preview = _preview_event()
        second_preview["payload"] = {**_preview_payload(), "frame_id": "f43"}
        events = [_window_event(), _preview_event(), second_preview, _idle_event()]

        with caplog.at_level(logging.INFO, logger="routers.pc"):
            resp = _post_sync(client, auth_headers, events)

        assert resp.status_code == 200
        assert resp.json() == {
            "success": True, "count": 4, "total": 4,
            "preview_count": 2, "image_count": 0, "deduped_count": 0,
        }

        perception_rows = _read_jsonl(
            _daily_file(daily_root, _PREVIEW_DATE, "perception.jsonl"))
        assert [row["type"] for row in perception_rows] == ["pc_window", "pc_idle"]
        assert [row["payload"].get("process") for row in perception_rows] == [
            "code.exe", None]

        preview_rows = _read_jsonl(
            _daily_file(daily_root, _PREVIEW_DATE, "pc_preview.jsonl"))
        assert [row["payload"]["frame_id"] for row in preview_rows] == ["f42", "f43"]
        # 两个文件各自只含自己的事件类型
        assert all(row["type"] != "pc_preview" for row in perception_rows)
        assert all(row["type"] == "pc_preview" for row in preview_rows)

        # 日志：预览条数与总数分开记录，且不打印 payload 正文
        info = [r for r in caplog.records
                if r.name == "routers.pc" and r.levelno == logging.INFO]
        assert len(info) == 1
        assert "总数=4, 成功=4, 其中预览=2" in info[0].getMessage()
        assert "融合文本" not in info[0].getMessage()
        assert "OCR 文本" not in info[0].getMessage()

    def test_legacy_only_batch_reports_preview_count_zero(
            self, client, auth_headers, daily_root):
        """纯旧事件批次：行为不变，preview_count 恒为 0，不产生预览文件。"""
        resp = _post_sync(client, auth_headers, [_window_event()])

        assert resp.status_code == 200
        assert resp.json() == {
            "success": True, "count": 1, "total": 1,
            "preview_count": 0, "image_count": 0, "deduped_count": 0,
        }
        assert os.path.exists(
            _daily_file(daily_root, _PREVIEW_DATE, "perception.jsonl"))
        assert not os.path.exists(
            _daily_file(daily_root, _PREVIEW_DATE, "pc_preview.jsonl"))

    def test_empty_events_returns_zero(self, client, auth_headers, daily_root):
        """空 events：全 0，且不创建任何日期目录。"""
        resp = _post_sync(client, auth_headers, [])

        assert resp.status_code == 200
        assert resp.json() == {
            "success": True, "count": 0, "total": 0,
            "preview_count": 0, "image_count": 0, "deduped_count": 0,
        }
        assert not os.path.exists(daily_root)

    def test_invalid_t_iso_falls_back_to_today_with_one_warning(
            self, client, auth_headers, daily_root, monkeypatch, caplog):
        """非法 t_iso：按 `_event_date` 语义 fail-soft 到今天桶 + 一条 warning。

        关键断言是「没有编造日期」：daily 根下只出现今天这一个日期目录，
        绝不出现从非法字符串猜测出来的目录。
        """
        today = "2026-11-20"
        monkeypatch.setattr(perception_store, "_today_str", lambda: today)

        with caplog.at_level(logging.WARNING, logger="routers.pc"):
            resp = _post_sync(client, auth_headers,
                              [_preview_event(t_iso="not-a-timestamp")])

        assert resp.status_code == 200
        assert resp.json()["preview_count"] == 1

        rows = _read_jsonl(_daily_file(daily_root, today, "pc_preview.jsonl"))
        assert len(rows) == 1
        # 帧自身时间仍原样保留在 payload.ts（只是不参与分桶）
        assert rows[0]["payload"]["ts"] == _PREVIEW_TS
        assert sorted(os.listdir(daily_root)) == [today]

        warnings = [
            r for r in caplog.records
            if r.name == "routers.pc" and r.levelno == logging.WARNING
        ]
        assert len(warnings) == 1
        assert "not-a-timestamp" in warnings[0].getMessage()

    def test_missing_token_returns_401_and_writes_nothing(self, client, daily_root):
        """无 Bearer token：AuthMiddleware 返回 401，不产生任何落盘。"""
        resp = client.post(
            "/api/pc/sync",
            json={"agent_id": "agent-preview", "events": [_preview_event()]},
            headers={"host": _TEST_HOST},
        )

        assert resp.status_code == 401
        assert not os.path.exists(daily_root)


class TestPreviewStoreFailModes:
    """preview_store 自身的 fail-loud / fail-soft 契约"""

    def test_bad_date_str_raises_valueerror_and_writes_nothing(self, daily_root):
        """非法 date_str 必须抛 ValueError 到调用方（不吞成 False）。"""
        for bad in ("20261125", "2026-13-99", "../2026-11-25"):
            with pytest.raises(ValueError):
                preview_store.append_preview({"type": "pc_preview"}, date_str=bad)
        assert not os.path.exists(daily_root)

    def test_none_date_str_uses_today_bucket(self, daily_root, monkeypatch):
        """date_str=None 保持「今天分桶」语义（与 append_perception 一致）。"""
        monkeypatch.setattr(perception_store, "_today_str", lambda: "2026-11-20")

        assert preview_store.append_preview({"type": "pc_preview"}) is True

        rows = _read_jsonl(_daily_file(daily_root, "2026-11-20", "pc_preview.jsonl"))
        assert rows == [{"type": "pc_preview"}]

    def test_write_failure_returns_false_and_logs_warning(
            self, daily_root, monkeypatch, caplog):
        """写盘失败返回 False 并记 warning（不抛异常给路由循环）。"""
        def _boom(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(perception_store, "_date_dir", _boom)

        with caplog.at_level(logging.WARNING, logger="services.preview_store"):
            ok = preview_store.append_preview(
                {"type": "pc_preview"}, date_str="2026-11-25")

        assert ok is False
        warnings = [
            r for r in caplog.records
            if r.name == "services.preview_store" and r.levelno == logging.WARNING
        ]
        assert len(warnings) == 1
        assert "保存失败" in warnings[0].getMessage()

    def test_append_is_one_json_line_per_entry_with_unicode(self, daily_root):
        """追加写：一事件一行 JSON，中文按 UTF-8 原样落盘（ensure_ascii=False）。"""
        assert preview_store.append_preview(
            {"type": "pc_preview", "payload": {"text": "中文正文"}},
            date_str=_PREVIEW_DATE) is True
        assert preview_store.append_preview(
            {"type": "pc_preview", "payload": {"text": "第二条记录"}},
            date_str=_PREVIEW_DATE) is True

        path = _daily_file(daily_root, _PREVIEW_DATE, "pc_preview.jsonl")
        with open(path, encoding="utf-8") as f:
            raw = f.read()
        lines = raw.splitlines()
        assert len(lines) == 2
        assert "中文正文" in raw
        assert "\\u4e2d" not in raw
        assert [json.loads(line)["payload"]["text"] for line in lines] == [
            "中文正文", "第二条记录"]
