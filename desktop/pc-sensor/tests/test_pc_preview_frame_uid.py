# -*- coding: utf-8 -*-
"""帧全局唯一 uid（契约 §1）：格式、跨重启唯一性、实例前缀与上传载荷字段。

覆盖点：
1. uid 格式 ``<instance8>-<epoch_ms>-<seq>-<rand4>``，``epoch_ms`` 取帧的 ``ts``；
2. 同一进程连续两帧 uid 不同；
3. 两个 store 实例（模拟引擎重启，seq 都从 1 开始）uid 不同；
4. 同一实例 + 同一秒 + 同序号（同进程内重启的极端情况）靠 ``rand4`` 不撞号；
5. 注入 ``instance_id`` 后前缀取其清洗后的前 8 位，空 / 无效时回退 ``local``；
6. 上传载荷 ``frame_id`` = uid、``frame_local_id`` = 会话内短号，旧帧缺 uid 时回退短号；
7. 组合根 ``get_preview_service()`` 把 ``load_instance_id()`` 传给预览服务。
"""

import re
import time
from datetime import datetime

import pc_sensor_app
import pc_sensor.preview.store as store_module
from pc_sensor.preview.service import build_upload_event
from pc_sensor.preview.store import PreviewStore

from test_pc_preview_fakes import FakeUia, make_service

TS = "2026-11-26T15:40:26+08:00"


def _epoch_ms(ts: str) -> int:
    """与 store 同口径的毫秒时间戳（测试期望值）。"""
    return int(datetime.fromisoformat(ts).timestamp() * 1000)


def _uid_of(store: PreviewStore) -> str:
    """最近一帧的 uid。"""
    return store.frames(1)[0]["uid"]


def _uid_parts(uid: str) -> tuple[str, str, str, str]:
    """把 uid 拆成 (实例前缀, 毫秒, 序号, rand4) 四段（形状不符直接失败）。"""
    parts = uid.split("-")
    assert len(parts) == 4, f"uid 应为四段: {uid}"
    return parts[0], parts[1], parts[2], parts[3]


class _FakeUuid4:
    """假 uuid4 返回值（只需要 ``hex``）。"""

    def __init__(self, hex_value: str) -> None:
        self.hex = hex_value


class _FakeUuidModule:
    """假 uuid 模块：按顺序返回预设 hex，用于确定性验证 rand4 段。"""

    def __init__(self, hex_values: list[str]) -> None:
        self._values = iter(hex_values)

    def uuid4(self) -> _FakeUuid4:
        return _FakeUuid4(next(self._values))


# ============================================================
# store：uid 格式与唯一性
# ============================================================


def test_uid_format_has_four_parts_with_rand4():
    """未注入实例前缀时 uid 形如 ``local-<毫秒>-<序号>-<rand4>``，短号保持 f1。"""
    store = PreviewStore()
    store.add_frame({"ts": TS})

    frame = store.frames(1)[0]
    milliseconds = _epoch_ms(TS)
    prefix, epoch, seq, rand4 = _uid_parts(frame["uid"])

    assert frame["id"] == "f1"
    assert prefix == "local"
    assert epoch == str(milliseconds)
    assert seq == "1"
    assert re.fullmatch(r"[0-9a-f]{4}", rand4)
    assert re.fullmatch(rf"local-{milliseconds}-1-[0-9a-f]{{4}}", frame["uid"])
    assert store.frame_uid("f1") == frame["uid"]
    assert store.frame_uid("f404") == ""


def test_consecutive_frames_get_distinct_uids():
    """同一进程连续两帧（同一 ts）uid 因序号不同而不同。"""
    store = PreviewStore()
    store.add_frame({"ts": TS})
    store.add_frame({"ts": TS})

    older, newer = reversed(store.frames(2))  # 旧 -> 新

    assert older["uid"] != newer["uid"]
    assert _uid_parts(older["uid"])[2] == "1"
    assert _uid_parts(newer["uid"])[2] == "2"


def test_two_store_instances_restart_do_not_collide():
    """两个 store 实例（seq 都从 1 开始）uid 不同：重启不再撞号。"""
    before_restart = PreviewStore()
    after_restart = PreviewStore()
    before_restart.add_frame({"ts": TS})
    after_restart.add_frame({"ts": "2026-11-26T15:41:26+08:00"})

    first = _uid_of(before_restart)
    second = _uid_of(after_restart)
    first_parts = _uid_parts(first)
    second_parts = _uid_parts(second)

    assert first != second
    assert first_parts[0] == second_parts[0] == "local"
    assert first_parts[2] == second_parts[2] == "1"
    assert first_parts[1] != second_parts[1]
    assert re.fullmatch(r"[0-9a-f]{4}", first_parts[3])
    assert re.fullmatch(r"[0-9a-f]{4}", second_parts[3])


def test_rand4_comes_from_uuid4(monkeypatch):
    """rand4 取自 ``uuid.uuid4().hex`` 前 4 位（小写十六进制）。"""
    monkeypatch.setattr(
        store_module, "uuid", _FakeUuidModule(["abcdef0123456789", "1234567890abcdef"])
    )
    store = PreviewStore()
    store.add_frame({"ts": TS})
    store.add_frame({"ts": TS})

    older, newer = reversed(store.frames(2))

    assert older["uid"].endswith("-abcd")
    assert newer["uid"].endswith("-1234")


def test_same_second_restart_uids_differ_by_rand4(monkeypatch):
    """同一实例 + 同一秒 + 同序号（极端重启）靠 rand4 段仍不撞号。"""
    monkeypatch.setattr(store_module, "uuid", _FakeUuidModule(["aaaa00", "bbbb11"]))
    before_restart = PreviewStore()
    after_restart = PreviewStore()
    before_restart.add_frame({"ts": TS})
    after_restart.add_frame({"ts": TS})  # 同一秒（毫秒戳相同）

    first = _uid_of(before_restart)
    second = _uid_of(after_restart)
    first_parts = _uid_parts(first)
    second_parts = _uid_parts(second)

    assert first != second
    assert first_parts[0] == second_parts[0] == "local"
    assert first_parts[1] == second_parts[1]  # 时间戳相同
    assert first_parts[2] == second_parts[2] == "1"  # 序号都从 1 开始
    assert first_parts[3] == "aaaa" and second_parts[3] == "bbbb"


def test_uid_falls_back_to_now_when_ts_unparseable():
    """帧 ts 无法解析时毫秒戳用当前时间，仍能生成 uid。"""
    store = PreviewStore()
    before = int(time.time() * 1000)
    store.add_frame({"ts": "不是时间"})
    after = int(time.time() * 1000)

    milliseconds = int(_uid_parts(_uid_of(store))[1])

    assert before <= milliseconds <= after


# ============================================================
# store / service：实例前缀清洗
# ============================================================


def test_instance_slug_is_cleaned_and_truncated():
    """大写、连字符被清洗，只留前 8 位小写字母 / 数字。"""
    store = PreviewStore(instance_slug="A1B2-C3D4-EF56")
    store.add_frame({"ts": TS})

    prefix, epoch, seq, rand4 = _uid_parts(_uid_of(store))

    assert prefix == "a1b2c3d4"
    assert epoch == str(_epoch_ms(TS))
    assert seq == "1"
    assert re.fullmatch(r"[0-9a-f]{4}", rand4)


def test_invalid_instance_slug_falls_back_to_local():
    """只有分隔符的实例前缀视为无效，回退 local。"""
    store = PreviewStore(instance_slug="---")
    store.add_frame({"ts": TS})

    assert _uid_parts(_uid_of(store))[0] == "local"


def test_service_injects_instance_id_as_uid_prefix(tmp_path):
    """PreviewService 的 instance_id 透传为 uid 前缀（清洗后前 8 位）。"""
    service = make_service(tmp_path, instance_id="A1B2-C3D4-EF56")

    assert service.capture_once("manual") is True
    summary = service.history()["frames"][0]

    assert re.fullmatch(r"a1b2c3d4-\d{13}-1-[0-9a-f]{4}", summary["uid"])
    assert summary["id"] == "f1"
    assert service.frame(summary["id"])["uid"] == summary["uid"]


def test_service_without_instance_id_uses_local_prefix(tmp_path):
    """没有 instance_id 时前缀回退 local。"""
    service = make_service(tmp_path)

    assert service.capture_once("manual") is True
    assert service.history()["frames"][0]["uid"].startswith("local-")


# ============================================================
# 上传载荷：frame_id = uid，frame_local_id = 短号
# ============================================================


class _RecordingSink:
    """记录上传事件的假投递回调。"""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def __call__(self, event: dict) -> bool:
        self.events.append(event)
        return True


def test_upload_payload_uses_uid_and_local_id(tmp_path):
    """上传载荷 frame_id 是全局唯一 uid，frame_local_id 是会话内短号。"""
    sink = _RecordingSink()
    service = make_service(
        tmp_path,
        upload_sink=sink,
        instance_id="deadbeef-cafe-0001",
        uia=FakeUia(text="界面文本"),
    )
    service.update_config({"upload_enabled": True})

    assert service.capture_once("manual") is True
    payload = sink.events[0]["payload"]
    summary = service.history()["frames"][0]

    assert summary["uid"].startswith("deadbeef-")
    assert payload["frame_id"] == summary["uid"]
    assert payload["frame_id"] != summary["id"]
    assert payload["frame_local_id"] == summary["id"] == "f1"
    assert re.fullmatch(r"f\d+", payload["frame_local_id"])


def test_upload_payload_falls_back_to_local_id_without_uid():
    """旧帧记录没有 uid 时 frame_id 回退短号，frame_local_id 仍是短号。"""
    payload = build_upload_event({"id": "f7", "ts": TS})["payload"]

    assert payload["frame_id"] == "f7"
    assert payload["frame_local_id"] == "f7"


# ============================================================
# 组合根：get_preview_service 注入 instance_id
# ============================================================


def test_app_composes_instance_id_into_preview_service(monkeypatch, tmp_path):
    """组合根创建预览服务时传入 load_instance_id()，且不触发登录/网络。"""
    captured: dict = {}

    class _SpyPreviewService:
        def __init__(self, config_path, **kwargs) -> None:
            captured["config_path"] = config_path
            captured["kwargs"] = kwargs

        def set_upload_status_provider(self, provider) -> None:
            captured["provider"] = provider

    monkeypatch.setattr(pc_sensor_app, "PreviewService", _SpyPreviewService)
    monkeypatch.setattr(pc_sensor_app, "_preview_service", None)
    monkeypatch.setattr(pc_sensor_app, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pc_sensor_app, "load_instance_id", lambda: "inst-ABCD-9876")

    service = pc_sensor_app.get_preview_service()

    assert isinstance(service, _SpyPreviewService)
    assert captured["config_path"] == str(tmp_path / "preview_config.json")
    assert captured["kwargs"]["instance_id"] == "inst-ABCD-9876"
    assert captured["kwargs"]["upload_sink"] is pc_sensor_app.preview_upload_sink
    assert "provider" in captured
