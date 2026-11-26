# -*- coding: utf-8 -*-
"""PC 采集「数据预览」上传的幂等去重测试（契约 2026-11-26 §2.1 / §2.2）。

背景：引擎重启后 `frame_id` 从 f1 重新计数，上报队列失败还会整批重发，同一帧
可能被后端写两次（2026-11-26 实测 pc_preview.jsonl 203 行里 f1 出现两次）。
后端按 (`_agent_id`, 事件日期, `payload.frame_id`) 做进程内存幂等去重：

  1. 同一帧连发两次（含同批重复）→ 第二次 `deduped_count=1`，JSONL 只写一行；
     去重判定在写 JSONL 与写截图之前，重复帧不会产生 `-1` 后缀的截图副本；
  2. 不同 `_agent_id`、跨事件日期、缺失 `frame_id` 的旧事件 → 不误判、照常写；
  3. 每个日期桶上限 `PREVIEW_DEDUPE_MAX_PER_DAY`（默认 20000，测试注入小上限），
     超限淘汰最旧，被淘汰的 uid 不再拦截（重发会重新落盘）；
  4. 去重桶日期与写盘日期桶同源：t_iso 缺失时用「今天」桶。

去重表是 routers/pc.py 的进程级全局状态，本文件用 autouse fixture 每例清空，
避免用例之间互相拦截（同样的隔离 fixture 也加在既有的
test_pc_preview_ingest.py / test_pc_preview_image.py 里）。

临时数据根：与 test_pc_preview_ingest.py 同款——conftest 已把 DATA_DIR/AI 根
重定向到 session 级临时根，本文件每个用例再把 perception_store._DATA_BASE 指到
tmp_path，绝不触碰生产 ai/data。
"""

import base64
import json
import os

import pytest

from config.config import get_config
from routers import pc as pc_router
from services import perception_store

_TEST_HOST = f"localhost:{get_config().BACKEND_HTTPS_PORT}"

# 事件时间 2026-11-25 15:10:07（东八区）→ 日期桶 2026-11-25、文件名前缀 151007
_PREVIEW_TS = "2026-11-25T15:10:07.123456+08:00"
_PREVIEW_DATE = "2026-11-25"
_HHMMSS = "151007"
# 契约 2026-11-26 §1.1 的 uid 形状 <instance8>-<epoch_ms>-<seq>
_UID = "a1b2c3d4-1795691234567-42"

_JPEG_PREFIX = b"\xff\xd8\xff\xe0"


# ============ 夹具与小工具 ============


@pytest.fixture(autouse=True)
def _clear_preview_dedupe():
    """去重表是进程级内存状态：每例清空，避免同一 agent/frame_id 跨用例拦截。"""
    pc_router._reset_preview_dedupe()
    yield


@pytest.fixture
def daily_root(tmp_path, monkeypatch):
    """每个用例独立的每日数据根（与生产 ai/data 完全隔离）。"""
    base = str(tmp_path / "daily")
    monkeypatch.setattr(perception_store, "_DATA_BASE", base)
    return base


def _jpeg_bytes(size: int = 4096) -> bytes:
    """构造以 JPEG 魔数开头的伪 JPEG（测试只关心魔数、长度与字节一致性）。"""
    body_len = max(size - len(_JPEG_PREFIX) - 2, 0)
    return _JPEG_PREFIX + b"\x00" * body_len + b"\xff\xd9"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _post_sync(client, auth_headers, events,
               agent_id="agent-dedupe", agent_name="去重测试机"):
    return client.post(
        "/api/pc/sync",
        json={"agent_id": agent_id, "agent_name": agent_name, "events": events},
        headers={**auth_headers, "host": _TEST_HOST},
    )


def _preview_payload(frame_id=_UID, **overrides):
    payload = {
        "frame_id": frame_id,
        "frame_local_id": "f42",
        "ts": _PREVIEW_TS,
        "process": "chrome.exe",
        "title": "示例窗口标题",
        "text_source": "hybrid",
        "text": "融合文本：一段结构化文本",
        "change_ratio": 0.0312,
        "width": 1920,
        "height": 1080,
    }
    payload.update(overrides)
    return payload


def _image_payload(data: bytes, frame_id=_UID, **overrides) -> dict:
    payload = _preview_payload(frame_id=frame_id)
    payload.update({
        "image_base64": _b64(data),
        "image_mime": "image/jpeg",
        "image_quality": "full",
        "image_bytes": len(data),
    })
    payload.update(overrides)
    return payload


def _event(payload=None, t_iso=_PREVIEW_TS):
    return {"type": "pc_preview", "t_iso": t_iso, "payload": payload or {}}


def _preview_file(daily_root, date_str=_PREVIEW_DATE):
    return os.path.join(daily_root, date_str, "pc_preview.jsonl")


def _screenshots_dir(daily_root, date_str=_PREVIEW_DATE):
    return os.path.join(daily_root, date_str, "screenshots")


def _read_jsonl(path):
    assert os.path.exists(path), f"期望落盘文件不存在: {path}"
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _expected(count=0, total=0, preview=0, image=0, deduped=0):
    return {
        "success": True, "count": count, "total": total,
        "preview_count": preview, "image_count": image,
        "deduped_count": deduped,
    }


# ============ 同一帧重复上报 ============


class TestPreviewDedupeSameFrame:
    """同一帧重复上报只落盘一次"""

    def test_same_frame_twice_writes_jsonl_once(
            self, client, auth_headers, daily_root):
        """第二次命中重复：不写 JSONL，deduped_count=1，count 归零。"""
        first = _post_sync(client, auth_headers, [_event(_preview_payload())])
        second = _post_sync(client, auth_headers, [_event(_preview_payload())])

        assert first.status_code == 200
        assert first.json() == _expected(count=1, total=1, preview=1)
        assert second.status_code == 200
        assert second.json() == _expected(total=1, deduped=1)

        rows = _read_jsonl(_preview_file(daily_root))
        assert len(rows) == 1
        assert rows[0]["_agent_id"] == "agent-dedupe"
        # frame_id 是全局唯一 uid，短号保留在 frame_local_id 供对照
        assert rows[0]["payload"]["frame_id"] == _UID
        assert rows[0]["payload"]["frame_local_id"] == "f42"

    def test_duplicate_within_one_batch_is_deduped(
            self, client, auth_headers, daily_root):
        """同一批请求里连续两条同一帧：第一条写、第二条去重。"""
        event = _event(_preview_payload())

        resp = _post_sync(client, auth_headers, [event, event])

        assert resp.status_code == 200
        assert resp.json() == _expected(count=1, total=2, preview=1, deduped=1)
        assert len(_read_jsonl(_preview_file(daily_root))) == 1
        assert len(pc_router._preview_dedupe[_PREVIEW_DATE]) == 1

    def test_same_frame_twice_with_image_writes_image_once(
            self, client, auth_headers, daily_root):
        """同一帧带图连发两次：截图只写一张，绝不产生 -1 后缀副本。"""
        data = _jpeg_bytes()
        event = _event(_image_payload(data))

        first = _post_sync(client, auth_headers, [event])
        second = _post_sync(client, auth_headers, [event])

        assert first.json() == _expected(count=1, total=1, preview=1, image=1)
        assert second.json() == _expected(total=1, deduped=1)
        screenshot_dir = _screenshots_dir(daily_root)
        assert os.listdir(screenshot_dir) == [f"{_HHMMSS}_{_UID}.jpg"]
        rows = _read_jsonl(_preview_file(daily_root))
        assert len(rows) == 1
        assert rows[0]["payload"]["image_file"] == (
            f"screenshots/{_HHMMSS}_{_UID}.jpg")

    def test_dedupe_check_precedes_image_write(
            self, client, auth_headers, daily_root):
        """先写纯文本帧、再重发带图同帧：重复帧的截图根本不会被写盘。"""
        first = _post_sync(client, auth_headers, [_event(_preview_payload())])
        assert first.json()["image_count"] == 0
        assert not os.path.exists(_screenshots_dir(daily_root))

        retried = _post_sync(
            client, auth_headers, [_event(_image_payload(_jpeg_bytes()))])

        assert retried.json() == _expected(total=1, deduped=1)
        # 若去重判定晚于截图写盘，这里会出现一张截图（或 -1 副本）
        assert not os.path.exists(_screenshots_dir(daily_root))
        rows = _read_jsonl(_preview_file(daily_root))
        assert len(rows) == 1
        assert "image_file" not in rows[0]["payload"]


# ============ 不应误判的场景 ============


class TestPreviewDedupeNonDuplicates:
    """不同 agent / 跨日期 / 缺 frame_id 不参与去重"""

    def test_same_uid_from_different_agents_are_both_written(
            self, client, auth_headers, daily_root):
        """多设备共用后端时 uid 可能相同来源不同：agent 不同不算重复。"""
        event = _event(_preview_payload())

        first = _post_sync(client, auth_headers, [event], agent_id="agent-a")
        second = _post_sync(client, auth_headers, [event], agent_id="agent-b")

        assert first.json() == _expected(count=1, total=1, preview=1)
        assert second.json() == _expected(count=1, total=1, preview=1)
        rows = _read_jsonl(_preview_file(daily_root))
        assert [row["_agent_id"] for row in rows] == ["agent-a", "agent-b"]

    def test_same_uid_on_different_event_dates_are_both_written(
            self, client, auth_headers, daily_root):
        """跨日期同 uid：去重按日期分桶，两个日期桶各写一行。"""
        day1 = _event(_preview_payload(),
                      t_iso="2026-11-25T23:59:00.000000+08:00")
        day2 = _event(_preview_payload(),
                      t_iso="2026-11-26T00:00:30.000000+08:00")

        first = _post_sync(client, auth_headers, [day1])
        second = _post_sync(client, auth_headers, [day2])

        assert first.json() == _expected(count=1, total=1, preview=1)
        assert second.json() == _expected(count=1, total=1, preview=1)
        assert len(_read_jsonl(_preview_file(daily_root, "2026-11-25"))) == 1
        assert len(_read_jsonl(_preview_file(daily_root, "2026-11-26"))) == 1

    def test_missing_frame_id_is_not_deduped(
            self, client, auth_headers, daily_root):
        """旧引擎事件没有 frame_id（或为空串）：不参与去重，照常重复写入。"""
        payload = _preview_payload()
        payload.pop("frame_id")
        payload.pop("frame_local_id")
        missing = _event(payload)
        blank = _event(_preview_payload(frame_id="", frame_local_id="f43"))

        responses = [
            _post_sync(client, auth_headers, [missing]),
            _post_sync(client, auth_headers, [missing]),
            _post_sync(client, auth_headers, [blank]),
            _post_sync(client, auth_headers, [blank]),
        ]

        for resp in responses:
            assert resp.status_code == 200
            assert resp.json() == _expected(count=1, total=1, preview=1)
        rows = _read_jsonl(_preview_file(daily_root))
        assert len(rows) == 4
        assert [row["payload"].get("frame_id") for row in rows] == [
            None, None, "", ""]

    def test_dedupe_uses_today_bucket_when_t_iso_missing(
            self, client, auth_headers, daily_root, monkeypatch):
        """t_iso 缺失时去重桶与写盘桶同源（都用「今天」），重复仍被拦截。"""
        today = "2026-11-20"
        monkeypatch.setattr(perception_store, "_today_str", lambda: today)
        event = _event(_preview_payload(), t_iso=None)

        first = _post_sync(client, auth_headers, [event])
        second = _post_sync(client, auth_headers, [event])

        assert first.json() == _expected(count=1, total=1, preview=1)
        assert second.json() == _expected(total=1, deduped=1)
        assert len(_read_jsonl(_preview_file(daily_root, today))) == 1


# ============ 每日上限与淘汰 ============


class TestPreviewDedupeCap:

    def test_default_cap_constant_is_20000(self):
        """契约 §2.1：每日期桶上限 20000 条。"""
        assert pc_router.PREVIEW_DEDUPE_MAX_PER_DAY == 20000

    def test_oldest_uid_is_evicted_when_daily_cap_exceeded(
            self, client, auth_headers, daily_root, monkeypatch):
        """超过上限后最旧 uid 被淘汰，重发不再拦截；最新 uid 仍被去重。"""
        monkeypatch.setattr(pc_router, "PREVIEW_DEDUPE_MAX_PER_DAY", 2)

        for uid in ("uid-a", "uid-b", "uid-c"):
            resp = _post_sync(
                client, auth_headers,
                [_event(_preview_payload(frame_id=uid))])
            assert resp.json() == _expected(count=1, total=1, preview=1)

        # uid-a 已被淘汰：重发不再命中，重新落盘
        again_a = _post_sync(
            client, auth_headers, [_event(_preview_payload(frame_id="uid-a"))])
        assert again_a.json() == _expected(count=1, total=1, preview=1)

        # uid-c 仍在表内：重发被去重
        again_c = _post_sync(
            client, auth_headers, [_event(_preview_payload(frame_id="uid-c"))])
        assert again_c.json() == _expected(total=1, deduped=1)

        rows = _read_jsonl(_preview_file(daily_root))
        assert [row["payload"]["frame_id"] for row in rows] == [
            "uid-a", "uid-b", "uid-c", "uid-a"]
        # 表大小始终不超过注入的上限
        assert len(pc_router._preview_dedupe[_PREVIEW_DATE]) == 2
