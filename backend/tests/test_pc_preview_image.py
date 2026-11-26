# -*- coding: utf-8 -*-
"""PC 采集「数据预览」截图上传：后端解码、校验与落盘测试（契约 §1 / §3）。

覆盖契约 §3.3 全部场景：
  1. 截图落盘到事件日期桶的 `daily/<date>/screenshots/`，文件名
     `<HHMMSS>_<frame_id>.jpg`，字节与上传内容一致；
  2. JSONL 行内没有 `image_base64`（连原始文件文本里都没有），有 `image_file`
     / `image_bytes` / `image_quality` / `image_sha256`，sha256 由服务端按写入
     字节重算（不采信客户端自报值）；
  3. 非法 base64 / 非 JPEG mime / 非 JPEG 魔数 / 超 2 MiB → `image_error`
     （中文原因），事件照常写 JSONL，`image_count` 不虚增；
  4. 文件名清洗（含 `../` 穿越意图、超长截断、重名追加 -1/-2）；
  5. `image_count` 语义（=写盘成功数，恒出现；纯文本批次为 0）与引擎侧
     `image_skip` 原因原样落 JSONL；
  6. 无 Bearer token → 401 且不产生任何落盘；
  7. preview_store.save_image 自身契约：非法日期 fail-loud、非 JPEG/超限返回
     None 且不建目录、写盘异常记 warning 返回 None、append_preview 兜底摘除
     base64。

临时数据根：与 test_pc_preview_ingest.py 同款——conftest 已把 DATA_DIR/AI 根
重定向到 session 级临时根，本文件每个用例再把 perception_store._DATA_BASE 指
到 tmp_path，绝不触碰生产 ai/data。
"""

import base64
import hashlib
import json
import logging
import os
import re

import pytest

from config.config import get_config
from routers import pc as pc_router
from services import perception_store, preview_store

_TEST_HOST = f"localhost:{get_config().BACKEND_HTTPS_PORT}"

# 事件时间 2026-11-25 15:10:07（东八区）→ 日期桶 2026-11-25、文件名前缀 151007
_PREVIEW_TS = "2026-11-25T15:10:07.123456+08:00"
_PREVIEW_DATE = "2026-11-25"
_HHMMSS = "151007"
_FRAME_ID = "f63"

_JPEG_PREFIX = b"\xff\xd8\xff\xe0"
_IMAGE_FILENAME_RE = re.compile(r"^\d{6}_[A-Za-z0-9_-]+\.jpg$")


# ============ 夹具与小工具 ============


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


def _jpeg_bytes(size: int = 118432) -> bytes:
    """构造以 JPEG 魔数开头的伪 JPEG（测试只关心魔数、长度与字节一致性）。"""
    body_len = max(size - len(_JPEG_PREFIX) - 2, 0)
    return _JPEG_PREFIX + b"\x00" * body_len + b"\xff\xd9"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _post_sync(client, auth_headers, events,
               agent_id="agent-image", agent_name="截图测试机"):
    return client.post(
        "/api/pc/sync",
        json={"agent_id": agent_id, "agent_name": agent_name, "events": events},
        headers={**auth_headers, "host": _TEST_HOST},
    )


def _preview_payload(**overrides):
    payload = {
        "frame_id": _FRAME_ID,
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


def _image_payload(data: bytes, **overrides) -> dict:
    payload = _preview_payload()
    payload.update({
        "image_base64": _b64(data),
        "image_mime": "image/jpeg",
        "image_quality": "full",
        "image_bytes": len(data),
    })
    payload.update(overrides)
    return payload


def _event(payload=None, t_iso=_PREVIEW_TS, event_type="pc_preview"):
    return {"type": event_type, "t_iso": t_iso, "payload": payload or {}}


def _image_event(data: bytes, t_iso=_PREVIEW_TS, **payload_overrides):
    return _event(_image_payload(data, **payload_overrides), t_iso=t_iso)


def _preview_file(daily_root, date_str=_PREVIEW_DATE):
    return os.path.join(daily_root, date_str, "pc_preview.jsonl")


def _screenshots_dir(daily_root, date_str=_PREVIEW_DATE):
    return os.path.join(daily_root, date_str, "screenshots")


def _read_jsonl(path):
    assert os.path.exists(path), f"期望落盘文件不存在: {path}"
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


# ============ 路由：截图落盘成功路径 ============


class TestPcPreviewImageIngest:
    """POST /api/pc/sync 处理 pc_preview 的截图字段"""

    def test_image_saved_with_contract_path_and_jsonl_row(
            self, client, auth_headers, daily_root):
        """截图落 daily/<date>/screenshots/<HHMMSS>_<frame_id>.jpg，行内只留摘要。"""
        data = _jpeg_bytes()

        resp = _post_sync(client, auth_headers, [_image_event(data)])

        assert resp.status_code == 200
        assert resp.json() == {
            "success": True, "count": 1, "total": 1,
            "preview_count": 1, "image_count": 1, "deduped_count": 0,
        }

        # 1) 落盘路径与命名（契约 §1）
        image_path = os.path.join(_screenshots_dir(daily_root),
                                  f"{_HHMMSS}_{_FRAME_ID}.jpg")
        assert os.path.exists(image_path), "截图未落到 screenshots/ 目录"
        with open(image_path, "rb") as f:
            assert f.read() == data, "截图字节与上传内容不一致"
        assert os.listdir(_screenshots_dir(daily_root)) == [
            f"{_HHMMSS}_{_FRAME_ID}.jpg"]

        # 2) JSONL 行内只有摘要，绝无 base64（契约 §1 / §3.2 / §7）
        rows = _read_jsonl(_preview_file(daily_root))
        assert len(rows) == 1
        row = rows[0]
        assert row["type"] == "pc_preview"
        payload = row["payload"]
        assert payload["image_file"] == f"screenshots/{_HHMMSS}_{_FRAME_ID}.jpg"
        assert payload["image_bytes"] == len(data)
        assert payload["image_quality"] == "full"
        assert payload["image_sha256"] == hashlib.sha256(data).hexdigest()
        assert "image_base64" not in payload
        assert "image_error" not in payload
        assert "image_mime" not in payload
        # 文本与元数据字段不受影响
        assert payload["text"] == "融合文本：一段结构化文本"
        assert payload["frame_id"] == _FRAME_ID

        raw = _read_text(_preview_file(daily_root))
        assert '"image_base64"' not in raw
        assert _b64(data) not in raw

        # 3) 预览数据绝不混入 perception.jsonl
        assert not os.path.exists(
            os.path.join(daily_root, _PREVIEW_DATE, "perception.jsonl"))

    def test_thumb_quality_preserved(self, client, auth_headers, daily_root):
        """image_quality=thumb 原样落行（契约 §1 的 full|thumb 二值）。"""
        resp = _post_sync(client, auth_headers,
                          [_image_event(_jpeg_bytes(), image_quality="thumb")])

        assert resp.status_code == 200
        assert resp.json()["image_count"] == 1
        payload = _read_jsonl(_preview_file(daily_root))[0]["payload"]
        assert payload["image_quality"] == "thumb"

    def test_unknown_quality_falls_back_to_full(
            self, client, auth_headers, daily_root):
        """非法 quality 归一为 full（契约 §2.1 默认值）。"""
        resp = _post_sync(client, auth_headers,
                          [_image_event(_jpeg_bytes(), image_quality="huge")])

        assert resp.status_code == 200
        payload = _read_jsonl(_preview_file(daily_root))[0]["payload"]
        assert payload["image_quality"] == "full"

    def test_client_sha256_and_file_are_overwritten_by_server_values(
            self, client, auth_headers, daily_root):
        """客户端自报的 image_sha256 / image_file 一律不采信，服务端重算覆盖。"""
        data = _jpeg_bytes(4096)

        resp = _post_sync(client, auth_headers, [_image_event(
            data,
            image_sha256="0" * 64,
            image_file="screenshots/forged.jpg",
        )])

        assert resp.status_code == 200
        payload = _read_jsonl(_preview_file(daily_root))[0]["payload"]
        assert payload["image_sha256"] == hashlib.sha256(data).hexdigest()
        assert payload["image_file"] == f"screenshots/{_HHMMSS}_{_FRAME_ID}.jpg"

    def test_exactly_2mib_is_accepted(self, client, auth_headers, daily_root):
        """契约 §3.1 是「≤ 2 MiB」，恰好 2 MiB 必须接受（边界不能误杀）。"""
        data = _jpeg_bytes(2 * 1024 * 1024)

        resp = _post_sync(client, auth_headers, [_image_event(data)])

        assert resp.status_code == 200
        assert resp.json()["image_count"] == 1
        assert os.listdir(_screenshots_dir(daily_root)) == [
            f"{_HHMMSS}_{_FRAME_ID}.jpg"]

    def test_duplicate_frame_in_same_second_appends_suffix(
            self, client, auth_headers, daily_root):
        """同一秒、同一 frame_id 从两台设备上传 → 第二个文件名追加 -1。

        去重键含 `_agent_id`（契约 2026-11-26 §2.1），不同 agent 的上报不算重复，
        因此这里仍能触发 save_image 的 -1 重名规则；同一 agent 重发同帧则会被
        去重拦截（见 test_pc_preview_dedupe.py）。
        """
        first, second = _jpeg_bytes(2048), _jpeg_bytes(4096)

        resp_a = _post_sync(client, auth_headers, [_image_event(first)],
                            agent_id="agent-image-a")
        resp_b = _post_sync(client, auth_headers, [_image_event(second)],
                            agent_id="agent-image-b")

        assert resp_a.status_code == 200 and resp_b.status_code == 200
        assert resp_a.json()["image_count"] == 1
        assert resp_b.json()["image_count"] == 1
        assert resp_b.json()["deduped_count"] == 0
        assert sorted(os.listdir(_screenshots_dir(daily_root))) == [
            f"{_HHMMSS}_{_FRAME_ID}-1.jpg", f"{_HHMMSS}_{_FRAME_ID}.jpg"]
        rows = _read_jsonl(_preview_file(daily_root))
        assert [r["payload"]["image_file"] for r in rows] == [
            f"screenshots/{_HHMMSS}_{_FRAME_ID}.jpg",
            f"screenshots/{_HHMMSS}_{_FRAME_ID}-1.jpg",
        ]

    def test_frame_id_path_traversal_is_sanitized_into_screenshots(
            self, client, auth_headers, daily_root):
        """frame_id 带 `../` 时只留 [A-Za-z0-9_-]，文件绝不逃出 screenshots/。"""
        resp = _post_sync(client, auth_headers, [_image_event(
            _jpeg_bytes(), frame_id="../../etc/passwd?x=1")])

        assert resp.status_code == 200
        assert resp.json()["image_count"] == 1

        expected = f"{_HHMMSS}_etcpasswdx1.jpg"
        assert os.listdir(_screenshots_dir(daily_root)) == [expected]
        # 日期目录下只多出约定的两个条目，未在上级目录留下任何文件
        assert sorted(os.listdir(os.path.join(daily_root, _PREVIEW_DATE))) == [
            "pc_preview.jsonl", "screenshots"]
        assert sorted(os.listdir(daily_root)) == [_PREVIEW_DATE]
        payload = _read_jsonl(_preview_file(daily_root))[0]["payload"]
        assert payload["image_file"] == f"screenshots/{expected}"

    def test_long_frame_id_truncated_to_32_chars(
            self, client, auth_headers, daily_root):
        """frame_id 超长截 32 字符（契约 §1）。"""
        resp = _post_sync(client, auth_headers,
                          [_image_event(_jpeg_bytes(), frame_id="f" * 40)])

        assert resp.status_code == 200
        names = os.listdir(_screenshots_dir(daily_root))
        assert names == [f"{_HHMMSS}_{'f' * 32}.jpg"]
        assert len(names[0]) <= 64

    def test_image_without_t_iso_falls_back_to_today_bucket(
            self, client, auth_headers, daily_root, monkeypatch):
        """事件无 t_iso：截图与 JSONL 一起落「今天」桶，文件名时间取 payload.ts。"""
        today = "2026-11-20"
        monkeypatch.setattr(perception_store, "_today_str", lambda: today)
        event = _image_event(_jpeg_bytes())
        event["t_iso"] = None

        resp = _post_sync(client, auth_headers, [event])

        assert resp.status_code == 200
        assert resp.json()["image_count"] == 1
        assert sorted(os.listdir(daily_root)) == [today]
        assert os.listdir(_screenshots_dir(daily_root, today)) == [
            f"{_HHMMSS}_{_FRAME_ID}.jpg"]
        assert len(_read_jsonl(_preview_file(daily_root, today))) == 1

    def test_mixed_batch_counts_images_and_previews_separately(
            self, client, auth_headers, daily_root):
        """带图预览 + 纯文本预览：preview_count=2、image_count=1。"""
        events = [_image_event(_jpeg_bytes()),
                  _event(_preview_payload(frame_id="f64"))]

        resp = _post_sync(client, auth_headers, events)

        assert resp.status_code == 200
        assert resp.json() == {
            "success": True, "count": 2, "total": 2,
            "preview_count": 2, "image_count": 1, "deduped_count": 0,
        }
        assert len(os.listdir(_screenshots_dir(daily_root))) == 1

    def test_pure_text_batch_reports_zero_image_count(
            self, client, auth_headers, daily_root):
        """纯文本批次：image_count 恒出现且为 0（契约 §3.2）。"""
        resp = _post_sync(client, auth_headers, [_event(_preview_payload())])

        assert resp.status_code == 200
        assert resp.json() == {
            "success": True, "count": 1, "total": 1,
            "preview_count": 1, "image_count": 0, "deduped_count": 0,
        }
        assert not os.path.exists(_screenshots_dir(daily_root))

    def test_engine_image_skip_reason_is_persisted(
            self, client, auth_headers, daily_root):
        """引擎侧跳过截图（契约 §2.2 image_skip）：原因落 JSONL，不落图。"""
        skip_reason = "截图超过 1 MiB，本次跳过"

        resp = _post_sync(client, auth_headers, [
            _event(_preview_payload(image_skip=skip_reason))])

        assert resp.status_code == 200
        assert resp.json() == {
            "success": True, "count": 1, "total": 1,
            "preview_count": 1, "image_count": 0, "deduped_count": 0,
        }
        payload = _read_jsonl(_preview_file(daily_root))[0]["payload"]
        assert payload["image_skip"] == skip_reason
        assert "image_error" not in payload
        assert "image_file" not in payload
        assert not os.path.exists(_screenshots_dir(daily_root))


# ============ 路由：截图失败路径（事件仍写 JSONL） ============


class TestPcPreviewImageFailures:
    """校验失败：留中文 image_error、不落图、事件照常写入"""

    def _single_row(self, daily_root):
        rows = _read_jsonl(_preview_file(daily_root))
        assert len(rows) == 1
        return rows[0]["payload"]

    def test_invalid_base64_records_image_error(
            self, client, auth_headers, daily_root):
        resp = _post_sync(client, auth_headers, [_image_event(
            _jpeg_bytes(), image_base64="!!!not-base64!!!")])

        assert resp.status_code == 200
        assert resp.json() == {
            "success": True, "count": 1, "total": 1,
            "preview_count": 1, "image_count": 0, "deduped_count": 0,
        }
        payload = self._single_row(daily_root)
        assert "base64" in payload["image_error"]
        assert "image_base64" not in payload
        assert "image_file" not in payload
        assert not os.path.exists(_screenshots_dir(daily_root))

    def test_non_jpeg_mime_records_image_error(
            self, client, auth_headers, daily_root):
        resp = _post_sync(client, auth_headers, [_image_event(
            _jpeg_bytes(), image_mime="image/png")])

        assert resp.status_code == 200
        assert resp.json()["image_count"] == 0
        payload = self._single_row(daily_root)
        assert "image/jpeg" in payload["image_error"]
        assert "image_base64" not in payload
        assert not os.path.exists(_screenshots_dir(daily_root))

    def test_missing_mime_records_image_error(
            self, client, auth_headers, daily_root):
        """没有 image_mime 也不能猜：按契约要求显式 jpeg 声明。"""
        payload = _image_payload(_jpeg_bytes())
        payload.pop("image_mime")

        resp = _post_sync(client, auth_headers, [_event(payload)])

        assert resp.status_code == 200
        assert resp.json()["image_count"] == 0
        assert "image/jpeg" in self._single_row(daily_root)["image_error"]

    def test_non_jpeg_magic_records_image_error(
            self, client, auth_headers, daily_root):
        """mime 声称 jpeg 但字节不是 JPEG 魔数 → 拒收（不能只信 mime）。"""
        png_like = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128
        resp = _post_sync(client, auth_headers, [_image_event(png_like)])

        assert resp.status_code == 200
        assert resp.json()["image_count"] == 0
        payload = self._single_row(daily_root)
        assert "JPEG" in payload["image_error"]
        assert not os.path.exists(_screenshots_dir(daily_root))

    def test_oversize_image_records_image_error(
            self, client, auth_headers, daily_root):
        """超过 2 MiB（2 MiB + 1 字节）→ image_error，绝不写盘。"""
        oversized = _jpeg_bytes(2 * 1024 * 1024 + 1)

        resp = _post_sync(client, auth_headers, [_image_event(oversized)])

        assert resp.status_code == 200
        assert resp.json()["image_count"] == 0
        payload = self._single_row(daily_root)
        assert "2 MiB" in payload["image_error"]
        assert "image_file" not in payload
        assert not os.path.exists(_screenshots_dir(daily_root))

    def test_write_failure_still_writes_event_with_image_error(
            self, client, auth_headers, daily_root, monkeypatch, caplog):
        """图片写盘异常：事件仍进 JSONL，行内 image_error 指向磁盘失败。"""
        def _boom(*args, **kwargs):
            raise OSError("disk full")

        # 只打桩截图写盘原语，JSONL 写入保持真实（验证「事件照常写入」）
        monkeypatch.setattr(preview_store, "_write_unique", _boom)

        with caplog.at_level(logging.WARNING, logger="routers.pc"):
            resp = _post_sync(client, auth_headers, [_image_event(_jpeg_bytes())])

        assert resp.status_code == 200
        assert resp.json()["image_count"] == 0
        warnings = [r for r in caplog.records
                    if r.name == "routers.pc" and r.levelno == logging.WARNING]
        assert any("截图写入磁盘失败" in r.getMessage() for r in warnings)

        rows = _read_jsonl(_preview_file(daily_root))
        assert len(rows) == 1
        payload = rows[0]["payload"]
        assert payload["image_error"] == "截图写入磁盘失败"
        assert "image_base64" not in payload
        assert "image_file" not in payload
        assert os.listdir(_screenshots_dir(daily_root)) == []


# ============ 认证 ============


class TestPcPreviewImageAuth:
    def test_missing_token_returns_401_and_writes_nothing(self, client, daily_root):
        resp = client.post(
            "/api/pc/sync",
            json={"agent_id": "agent-image",
                  "events": [_image_event(_jpeg_bytes())]},
            headers={"host": _TEST_HOST},
        )

        assert resp.status_code == 401
        assert not os.path.exists(daily_root)


# ============ preview_store.save_image 自身契约 ============


class TestPreviewStoreSaveImage:
    """save_image 的清洗、校验与失败语义（契约 §3.1）"""

    def test_returns_relative_path_and_writes_bytes(self, daily_root):
        data = _jpeg_bytes(1024)

        rel = preview_store.save_image(
            _PREVIEW_DATE, f"{_HHMMSS}_{_FRAME_ID}.jpg", data)

        assert rel == f"screenshots/{_HHMMSS}_{_FRAME_ID}.jpg"
        image_path = os.path.join(_screenshots_dir(daily_root),
                                  f"{_HHMMSS}_{_FRAME_ID}.jpg")
        assert os.path.exists(image_path)
        with open(image_path, "rb") as f:
            assert f.read() == data

    def test_none_date_uses_today_bucket(self, daily_root, monkeypatch):
        monkeypatch.setattr(perception_store, "_today_str", lambda: "2026-11-20")

        rel = preview_store.save_image(None, "x.jpg", _jpeg_bytes(128))

        assert rel == "screenshots/x.jpg"
        assert os.path.exists(
            os.path.join(_screenshots_dir(daily_root, "2026-11-20"), "x.jpg"))

    def test_bad_date_str_raises_valueerror_before_any_io(self, daily_root):
        for bad in ("20261125", "2026-13-99", "../2026-11-25"):
            with pytest.raises(ValueError):
                preview_store.save_image(bad, "x.jpg", _jpeg_bytes(128))
        assert not os.path.exists(daily_root)

    def test_non_jpeg_or_oversize_returns_none_without_creating_dirs(
            self, daily_root):
        assert preview_store.save_image(
            _PREVIEW_DATE, "x.jpg", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64) is None
        assert preview_store.save_image(
            _PREVIEW_DATE, "x.jpg", _jpeg_bytes(2 * 1024 * 1024 + 1)) is None
        assert preview_store.save_image(_PREVIEW_DATE, "x.jpg", b"") is None
        # 数据校验在建目录之前，非法数据不留空目录
        assert not os.path.exists(daily_root)

    def test_filename_is_sanitized(self, daily_root):
        """只留 [A-Za-z0-9._-]，替换字符不得让路径逃出 screenshots/。"""
        rel = preview_store.save_image(
            _PREVIEW_DATE, "../../evil name?.jpg", _jpeg_bytes(512))

        assert rel == "screenshots/.._.._evil_name_.jpg"
        assert os.path.exists(
            os.path.join(_screenshots_dir(daily_root), ".._.._evil_name_.jpg"))
        # 目录内只有这一个文件，上级目录未被写入
        assert os.listdir(_screenshots_dir(daily_root)) == [
            ".._.._evil_name_.jpg"]
        assert not os.path.exists(os.path.join(daily_root, "evil name?.jpg"))

    def test_filename_length_capped_at_64_keeping_extension(self, daily_root):
        rel = preview_store.save_image(
            _PREVIEW_DATE, "a" * 80 + ".jpg", _jpeg_bytes(256))

        name = os.path.basename(rel)
        assert len(name) == 64
        assert name.endswith(".jpg")

    def test_duplicate_suffix_keeps_length_cap(self, daily_root):
        """64 字符名重名时追加 -1，结果仍 ≤64 且扩展名不被截坏。"""
        data = _jpeg_bytes(256)
        first = preview_store.save_image(_PREVIEW_DATE, "a" * 60 + ".jpg", data)
        second = preview_store.save_image(_PREVIEW_DATE, "a" * 60 + ".jpg", data)

        assert len(os.path.basename(first)) == 64
        assert os.path.basename(second).endswith("-1.jpg")
        assert len(os.path.basename(second)) == 64

    def test_dot_only_or_empty_filename_returns_none(self, daily_root):
        """空名与纯点名（`.`/`..`/`...`）在路径语义里是目录，必须拒收。"""
        for bad in ("", ".", "..", "...", "...."):
            assert preview_store.save_image(
                _PREVIEW_DATE, bad, _jpeg_bytes(64)) is None
        assert not os.path.exists(daily_root)

    def test_separator_only_filename_is_flattened_into_screenshots(
            self, daily_root):
        """`../` 清洗后是普通文件名 `.._`，仍落在 screenshots/ 里（不穿越）。"""
        rel = preview_store.save_image(_PREVIEW_DATE, "../", _jpeg_bytes(64))

        assert rel == "screenshots/.._"
        assert os.listdir(_screenshots_dir(daily_root)) == [".._"]
        assert sorted(os.listdir(daily_root)) == [_PREVIEW_DATE]

    def test_duplicate_names_get_numeric_suffixes(self, daily_root):
        data = _jpeg_bytes(256)

        paths = [preview_store.save_image(_PREVIEW_DATE, "x.jpg", data)
                 for _ in range(3)]

        assert paths == ["screenshots/x.jpg", "screenshots/x-1.jpg",
                         "screenshots/x-2.jpg"]
        assert sorted(os.listdir(_screenshots_dir(daily_root))) == [
            "x-1.jpg", "x-2.jpg", "x.jpg"]

    def test_write_failure_returns_none_and_warns(self, daily_root,
                                                  monkeypatch, caplog):
        def _boom(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(perception_store, "_date_dir", _boom)

        with caplog.at_level(logging.WARNING, logger="services.preview_store"):
            rel = preview_store.save_image(
                _PREVIEW_DATE, "x.jpg", _jpeg_bytes(256))

        assert rel is None
        warnings = [r for r in caplog.records
                    if r.name == "services.preview_store"
                    and r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "截图保存失败" in warnings[0].getMessage()


class TestAppendPreviewImageGuard:
    """append_preview 的兜底护栏：payload 里即使残留 base64 也不落盘"""

    def test_image_base64_is_stripped_before_jsonl(self, daily_root):
        ok = preview_store.append_preview(
            {"type": "pc_preview",
             "payload": {"text": "正文", "image_base64": _b64(b"ABCD")}},
            date_str=_PREVIEW_DATE,
        )

        assert ok is True
        path = _preview_file(daily_root)
        raw = _read_text(path)
        assert '"image_base64"' not in raw
        assert _b64(b"ABCD") not in raw
        rows = _read_jsonl(path)
        assert rows[0]["payload"] == {"text": "正文"}
