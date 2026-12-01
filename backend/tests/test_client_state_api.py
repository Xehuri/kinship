# -*- coding: utf-8 -*-
"""``POST /api/clients/state`` 与 ``GET /api/sources/status`` 契约测试。

覆盖：鉴权、请求体校验（schema/client_type/client_id/config 大小）、64 KiB 413、
敏感键剔除、覆盖与每用户 20 客户端淘汰、30 天清理、原子落盘可解析、目录合并与
未知来源追加、手机心跳在线阈值（今天/昨天回退）、PC 上报优先于事件、单来源
异常降级、组装异常 500、写盘失败 503。

全部用例使用 tmp_path monkeypatch DATA_DIR 与 health/编排器 getter，不写生产
数据、不发真实网络请求。
"""

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from services import client_state_store, source_catalog, source_status

CST = timezone(timedelta(hours=8))

HEALTH_ROWS = [
    {"id": "phone_health", "name": "手机健康数据", "status": "ok",
     "last_sync": "2026-11-30T00:00:00+08:00", "records": 3, "detail": ""},
    {"id": "mi_cloud", "name": "小米健康云", "status": "degraded",
     "last_sync": None, "records": None, "detail": "同步异常"},
    {"id": "pc_sensor", "name": "PC 感知采集", "status": "offline",
     "last_sync": None, "records": None, "detail": ""},
    {"id": "realtime", "name": "实时事件流", "status": "unknown",
     "last_sync": None, "records": None, "detail": ""},
]


class _FakeOrchestrator:
    def snapshot(self):
        return {
            "orchestrator": "on",
            "services": [
                {"id": "kernel", "state": "ready", "reason_code": "",
                 "detail": "", "pid": 4321, "critical": True},
            ],
        }


def _now():
    return datetime.now(CST)


@pytest.fixture(autouse=True)
def _reset_status_cache():
    source_status.reset_cache()
    yield
    source_status.reset_cache()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """把 DATA_DIR 与所有外部 getter 指向测试替身。"""
    cfg = SimpleNamespace(DATA_DIR=str(tmp_path), AI_BACKEND="dsh")
    monkeypatch.setattr(source_status, "get_config", lambda: cfg)
    monkeypatch.setattr(client_state_store, "get_config", lambda: cfg)
    monkeypatch.setattr(
        source_status, "get_dsh_health",
        lambda: {"status": "online", "version": "0.1.0", "session_id": "s1",
                 "checked_at": time.time(), "age_s": 1.0},
    )
    monkeypatch.setattr(
        source_status, "get_loom_health",
        lambda: {"status": "unknown", "version": None, "checked_at": None,
                 "age_s": None},
    )
    monkeypatch.setattr(source_status, "get_orchestrator", lambda: _FakeOrchestrator())
    monkeypatch.setattr(
        source_status.source_health, "collect_all",
        lambda user_id: {"generated_at": "2026-11-30T00:00:00+08:00",
                         "sources": [dict(row) for row in HEALTH_ROWS]},
    )
    return tmp_path


def _payload(**overrides):
    data = {
        "schema": 1,
        "client_type": "phone",
        "client_id": "手机",
        "client_name": "手机",
        "app_version": "1.2.3",
        "platform": "android 15",
        "sources": [],
        "settings": {},
        "rules": [],
    }
    data.update(overrides)
    return data


def _post(client, headers, payload):
    return client.post("/api/clients/state", json=payload, headers=headers)


def _status(client, headers):
    source_status.reset_cache()
    return client.get("/api/sources/status", headers=headers)


def _client_entry(payload, client_type, client_id):
    return next(
        item
        for item in payload["clients"]
        if item["client_type"] == client_type and item["client_id"] == client_id
    )


def _write_heartbeat(root, dt, device="手机", **fields):
    day = dt.date().isoformat()
    target = root / "daily" / day
    target.mkdir(parents=True, exist_ok=True)
    entry = {"type": "heartbeat", "t": dt.strftime("%H:%M:%S"), "device_name": device}
    entry.update(fields)
    with open(target / "perception.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _write_pc_event(root, dt, agent_id="pc-1", agent_name="书房电脑"):
    day = dt.date().isoformat()
    target = root / "daily" / day
    target.mkdir(parents=True, exist_ok=True)
    entry = {
        "type": "pc_window",
        "t": dt.strftime("%H:%M:%S"),
        "t_iso": dt.isoformat(),
        "payload": {},
        "_source": "pc_sensor",
        "_agent_id": agent_id,
        "_agent_name": agent_name,
    }
    with open(target / "perception.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _store_file(tmp_path):
    return tmp_path / "state" / "client_states.json"


def _read_store(tmp_path):
    return json.loads(_store_file(tmp_path).read_text(encoding="utf-8"))


# ── 鉴权与校验 ───────────────────────────────────────────────


def test_endpoints_require_auth(client, env):
    assert client.post("/api/clients/state", json=_payload()).status_code == 401
    assert client.get("/api/sources/status").status_code == 401


def test_schema_must_be_1(client, auth_headers, env):
    resp = _post(client, auth_headers, _payload(schema=2))
    assert resp.status_code == 400
    assert "schema" in resp.json()["detail"]


def test_client_type_must_be_phone_or_pc(client, auth_headers, env):
    resp = _post(client, auth_headers, _payload(client_type="tablet"))
    assert resp.status_code == 400
    assert "client_type" in resp.json()["detail"]
    body = _payload()
    body.pop("client_type")
    resp = client.post("/api/clients/state", json=body, headers=auth_headers)
    assert resp.status_code == 400


def test_client_id_length_validated(client, auth_headers, env):
    assert _post(client, auth_headers, _payload(client_id="")).status_code == 400
    assert _post(
        client, auth_headers, _payload(client_id="x" * 65)
    ).status_code == 400


def test_body_over_64kib_returns_413(client, auth_headers, env):
    body = json.dumps(
        {"schema": 1, "client_type": "phone", "client_id": "x", "pad": "a" * 70000}
    )
    resp = client.post(
        "/api/clients/state",
        content=body.encode("utf-8"),
        headers={**auth_headers, "Content-Type": "application/json"},
    )
    assert resp.status_code == 413
    assert resp.json()["detail"] == "上报内容超过 64 KiB"
    assert not _store_file(env).exists()


def test_source_config_over_8kib_returns_400(client, auth_headers, env):
    payload = _payload(
        sources=[{"id": "gps", "name": "位置",
                  "config": {"blob": "x" * (9 * 1024)}}]
    )
    resp = _post(client, auth_headers, payload)
    assert resp.status_code == 400
    assert "config" in resp.json()["detail"]
    assert not _store_file(env).exists()


def test_invalid_json_returns_400(client, auth_headers, env):
    resp = client.post(
        "/api/clients/state", content=b"{not-json",
        headers={**auth_headers, "Content-Type": "application/json"},
    )
    assert resp.status_code == 400


# ── 存储：敏感键 / 覆盖 / 淘汰 / 原子写 ──────────────────────


def test_sensitive_keys_stripped(client, auth_headers, env, caplog):
    payload = _payload(
        settings={
            "loop_ms": 30000,
            "token": "secret-token-value",
            "nested": {"Password": "p", "keep": 1},
            "items": [{"secret": "s"}, {"ok": 2}],
        },
        sources=[
            {
                "id": "gps",
                "name": "位置",
                "enabled": True,
                "config": {
                    "interval_ms": 300000,
                    "access_token": "abc",
                    "nested": {"private_key": "k", "accuracy": "balanced"},
                },
            }
        ],
    )
    with caplog.at_level(logging.WARNING):
        resp = _post(client, auth_headers, payload)
    assert resp.status_code == 200
    assert any("敏感配置键" in rec.getMessage() for rec in caplog.records)

    detail = _client_entry(_status(client, auth_headers).json(), "phone", "手机")
    settings = detail["settings"]
    assert settings["loop_ms"] == 30000
    assert "token" not in settings
    assert "Password" not in settings["nested"]
    assert settings["nested"]["keep"] == 1
    assert "secret" not in settings["items"][0]
    assert settings["items"][1]["ok"] == 2

    gps = next(item for item in detail["sources"] if item["id"] == "gps")
    assert gps["config"]["interval_ms"] == 300000
    assert "access_token" not in gps["config"]
    assert "private_key" not in gps["config"]["nested"]
    assert gps["config"]["nested"]["accuracy"] == "balanced"
    # 敏感值绝不落盘
    raw = _store_file(env).read_text(encoding="utf-8")
    assert "secret-token-value" not in raw
    assert "access_token" not in raw


def test_overwrite_same_client(client, auth_headers, env):
    first = _post(client, auth_headers, _payload(app_version="1.0.0"))
    assert first.status_code == 200
    first_received = first.json()["received_at"]

    second = _post(
        client,
        auth_headers,
        _payload(app_version="2.0.0", settings={"loop_ms": 15000}),
    )
    assert second.status_code == 200
    assert second.json()["received_at"] >= first_received

    stored = _read_store(env)
    assert len(stored["clients"]) == 1
    key = "Axeuh|phone|手机"
    assert key in stored["clients"]
    assert stored["clients"][key]["app_version"] == "2.0.0"

    detail = _client_entry(_status(client, auth_headers).json(), "phone", "手机")
    assert detail["report"]["app_version"] == "2.0.0"
    assert detail["settings"] == {"loop_ms": 15000}


def test_eviction_keeps_20_clients_per_user(client, auth_headers, env):
    for index in range(21):
        resp = _post(
            client, auth_headers, _payload(client_id=f"手机{index:02d}")
        )
        assert resp.status_code == 200

    stored = _read_store(env)
    assert len(stored["clients"]) == 20
    assert "Axeuh|phone|手机00" not in stored["clients"]
    assert "Axeuh|phone|手机20" in stored["clients"]


def test_expired_entries_cleaned_on_write(client, auth_headers, env):
    old_received = (_now() - timedelta(days=31)).isoformat(timespec="seconds")
    fresh_received = _now().isoformat(timespec="seconds")
    target = _store_file(env)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                "schema": 1,
                "updated_at": old_received,
                "clients": {
                    "Axeuh|phone|旧手机": {
                        "user_id": "Axeuh", "client_type": "phone",
                        "client_id": "旧手机", "received_at": old_received,
                        "sources": [], "settings": {}, "rules": [],
                    },
                    "Axeuh|phone|保留手机": {
                        "user_id": "Axeuh", "client_type": "phone",
                        "client_id": "保留手机", "received_at": fresh_received,
                        "sources": [], "settings": {}, "rules": [],
                    },
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    resp = _post(client, auth_headers, _payload(client_id="新手机"))
    assert resp.status_code == 200
    stored = _read_store(env)
    assert "Axeuh|phone|旧手机" not in stored["clients"]
    assert "Axeuh|phone|保留手机" in stored["clients"]
    assert "Axeuh|phone|新手机" in stored["clients"]


def test_corrupt_store_treated_as_empty(client, auth_headers, env, caplog):
    target = _store_file(env)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{broken", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        resp = _post(client, auth_headers, _payload())
    assert resp.status_code == 200
    assert any("按空处理" in rec.getMessage() for rec in caplog.records)
    stored = _read_store(env)
    assert len(stored["clients"]) == 1


def test_atomic_write_leaves_parsable_file(client, auth_headers, env):
    assert _post(client, auth_headers, _payload()).status_code == 200
    target = _store_file(env)
    stored = json.loads(target.read_text(encoding="utf-8"))
    assert stored["schema"] == 1
    assert stored["updated_at"]
    assert isinstance(stored["clients"], dict)
    leftovers = [
        name for name in os.listdir(target.parent) if name.endswith(".tmp")
    ]
    assert leftovers == []


def test_storage_failure_returns_503(client, auth_headers, env, monkeypatch):
    def _boom(_data):
        raise client_state_store.ClientStateStoreError("boom")

    monkeypatch.setattr(client_state_store, "_write_store", _boom)
    resp = _post(client, auth_headers, _payload())
    # 契约未定义写盘失败；实现返回 503（临时不可用、客户端可重试）。
    assert resp.status_code == 503
    assert resp.json()["detail"] == "客户端状态存储失败"


# ── 聚合：目录合并 / 在线判定 / 降级 ────────────────────────


def test_catalog_merge_and_unknown_source_append(client, auth_headers, env):
    resp = _post(
        client,
        auth_headers,
        _payload(
            sources=[
                {
                    "id": "gps",
                    "name": "位置",
                    "group": "采集与上传",
                    "enabled": True,
                    "running": True,
                    "config": {"interval_ms": 300000},
                    "rules": [{"key": "interval", "label": "采集间隔", "value": "5 分钟"}],
                    "detail": "",
                },
                {
                    "id": "brand_new_sensor",
                    "name": "新传感器",
                    "group": "未来来源",
                    "enabled": False,
                },
            ],
            settings={"loop_ms": 30000},
            rules=[{"key": "upload_mode", "label": "上传模式", "value": "interval"}],
        ),
    )
    assert resp.status_code == 200

    payload = _status(client, auth_headers).json()
    assert set(payload) == {"schema", "generated_at", "clients", "server", "summary"}
    detail = _client_entry(payload, "phone", "手机")
    expected_ids = source_catalog.catalog_ids("phone") + ["brand_new_sensor"]
    assert [item["id"] for item in detail["sources"]] == expected_ids

    gps = next(item for item in detail["sources"] if item["id"] == "gps")
    assert gps["known"] is True and gps["reported"] is True
    assert gps["enabled"] is True and gps["running"] is True
    assert gps["config"] == {"interval_ms": 300000}
    assert gps["rules"][0]["value"] == "5 分钟"

    notification = next(
        item for item in detail["sources"] if item["id"] == "notification"
    )
    assert notification["known"] is True
    assert notification["reported"] is False
    assert notification["enabled"] is None
    assert notification["config"] == {}

    unknown = detail["sources"][-1]
    assert unknown["known"] is False and unknown["reported"] is True
    assert unknown["name"] == "新传感器" and unknown["enabled"] is False

    assert detail["settings"] == {"loop_ms": 30000}
    assert detail["rules"][0]["key"] == "upload_mode"
    assert detail["report"]["app_version"] == "1.2.3"
    assert detail["report"]["fresh"] is True
    assert detail["presence_source"] == "none"
    assert detail["online"] is False
    assert payload["summary"]["phone_sources_enabled"] == 1
    assert payload["summary"]["phone_sources_disabled"] == 1
    assert payload["summary"]["phone_sources_unknown"] == 12
    assert payload["summary"]["server_sources_ok"] == 1
    assert payload["summary"]["server_sources_attention"] == 2

    server = payload["server"]
    assert server["health"] == HEALTH_ROWS
    assert server["services"] == [
        {"id": "kernel", "state": "ready", "reason_code": "", "detail": ""}
    ]
    ai = server["ai_runtime"]
    assert ai["backend"] == "dsh"
    assert set(ai["dsh"]) == {"status", "version", "session_id", "checked_at", "age_s"}
    assert ai["dsh"]["status"] == "online"
    assert set(ai["loom"]) == {"status", "version", "checked_at", "age_s"}
    assert ai["loom"]["status"] == "unknown"


def test_phone_heartbeat_marks_online(client, auth_headers, env):
    _write_heartbeat(
        env,
        _now() - timedelta(seconds=5),
        phone_battery=84,
        app="RustDesk",
        locked=False,
    )
    payload = _status(client, auth_headers).json()
    detail = _client_entry(payload, "phone", "手机")
    assert detail["online"] is True
    assert detail["state"] == "online"
    assert detail["presence_source"] == "heartbeat"
    assert detail["presence"] == {
        "battery": 84, "foreground_app": "RustDesk", "locked": False,
    }
    assert detail["last_seen"] is not None
    assert 0 <= detail["last_seen_age_s"] <= 180
    assert detail["report"] is None
    assert detail["settings"] is None
    assert detail["rules"] is None
    assert [item["id"] for item in detail["sources"]] == source_catalog.catalog_ids("phone")
    assert all(item["enabled"] is None for item in detail["sources"])
    assert payload["summary"]["phone_online"] is True


def test_phone_heartbeat_stale_and_offline_thresholds(client, auth_headers, env):
    _write_heartbeat(env, _now() - timedelta(seconds=900))
    payload = _status(client, auth_headers).json()
    detail = _client_entry(payload, "phone", "手机")
    assert detail["state"] == "stale"
    assert detail["online"] is False
    assert detail["presence_source"] == "heartbeat"

    _write_heartbeat(env, _now() - timedelta(seconds=4000), device="手机2")
    payload = _status(client, auth_headers).json()
    detail = _client_entry(payload, "phone", "手机2")
    assert detail["state"] == "offline"
    assert detail["online"] is False
    assert detail["presence_source"] == "heartbeat"


def test_phone_yesterday_heartbeat_is_scanned(client, auth_headers, env):
    _write_heartbeat(env, _now() - timedelta(days=1))
    payload = _status(client, auth_headers).json()
    detail = _client_entry(payload, "phone", "手机")
    # 昨天的心跳仍被扫到（last_seen 非空），但已超出 stale 阈值 -> offline。
    assert detail["presence_source"] == "heartbeat"
    assert detail["last_seen"] is not None
    assert detail["state"] == "offline"


def test_phone_absent_heartbeat_is_offline(client, auth_headers, env):
    assert _post(client, auth_headers, _payload()).status_code == 200
    detail = _client_entry(_status(client, auth_headers).json(), "phone", "手机")
    assert detail["state"] == "offline"
    assert detail["presence_source"] == "none"
    assert detail["last_seen"] is None


def test_pc_report_takes_priority_over_events(client, auth_headers, env):
    resp = _post(
        client,
        auth_headers,
        _payload(client_type="pc", client_id="pc-1", client_name="书房电脑",
                 platform="windows 11"),
    )
    assert resp.status_code == 200
    _write_pc_event(env, _now() - timedelta(hours=2), agent_id="pc-1")

    detail = _client_entry(_status(client, auth_headers).json(), "pc", "pc-1")
    assert detail["presence_source"] == "report"
    assert detail["state"] == "online"
    assert detail["online"] is True
    assert detail["report"]["fresh"] is True


def test_pc_event_fallback_without_report(client, auth_headers, env):
    _write_pc_event(
        env, _now() - timedelta(seconds=60), agent_id="pc-2", agent_name="书房电脑"
    )
    payload = _status(client, auth_headers).json()
    detail = _client_entry(payload, "pc", "pc-2")
    assert detail["presence_source"] == "pc_event"
    assert detail["state"] == "online"
    assert detail["presence"]["agent_name"] == "书房电脑"
    assert detail["presence"]["last_event_at"] is not None
    assert detail["report"] is None
    assert [item["id"] for item in detail["sources"]] == source_catalog.catalog_ids("pc")
    assert payload["summary"]["pc_online"] is True
    assert payload["summary"]["pc_sources_unknown"] == len(source_catalog.catalog_ids("pc"))


def test_single_source_failures_are_degraded(client, auth_headers, env, monkeypatch):
    assert _post(client, auth_headers, _payload()).status_code == 200
    _write_pc_event(env, _now() - timedelta(seconds=30), agent_id="pc-2")

    def _boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(source_status, "_scan_phone_presence", _boom)
    monkeypatch.setattr(source_status.source_health, "collect_all", _boom)
    monkeypatch.setattr(source_status, "get_orchestrator", _boom)
    monkeypatch.setattr(source_status, "get_dsh_health", _boom)

    resp = _status(client, auth_headers)
    assert resp.status_code == 200
    payload = resp.json()

    phone = _client_entry(payload, "phone", "手机")
    assert phone["state"] == "unknown"
    assert phone["online"] is False
    pc = _client_entry(payload, "pc", "pc-2")
    assert pc["state"] == "online"
    assert pc["presence_source"] == "pc_event"

    assert payload["server"]["health"] == []
    assert payload["server"]["services"] == []
    assert payload["server"]["ai_runtime"]["backend"] == "dsh"
    assert payload["server"]["ai_runtime"]["dsh"]["status"] == "unknown"
    assert payload["server"]["ai_runtime"]["loom"]["status"] == "unknown"
    assert payload["summary"]["server_sources_ok"] == 0


def test_assembly_failure_returns_500(client, auth_headers, env, monkeypatch):
    def _boom(_user_id):
        raise RuntimeError("assemble failed")

    monkeypatch.setattr(source_status, "collect_status", _boom)
    resp = client.get("/api/sources/status", headers=auth_headers)
    assert resp.status_code == 500
    assert resp.json()["detail"] == "数据源状态检查失败"


def test_clients_sorted_by_type_then_last_seen(client, auth_headers, env):
    _write_heartbeat(env, _now() - timedelta(seconds=120), device="手机B")
    _write_heartbeat(env, _now() - timedelta(seconds=5), device="手机A")
    assert _post(
        client, auth_headers,
        _payload(client_type="pc", client_id="pc-1", client_name="书房电脑"),
    ).status_code == 200

    payload = _status(client, auth_headers).json()
    types = [item["client_type"] for item in payload["clients"]]
    assert types == ["phone", "phone", "pc"]
    assert [item["client_id"] for item in payload["clients"][:2]] == ["手机A", "手机B"]
    assert payload["clients"][2]["client_id"] == "pc-1"


def test_status_cache_is_5s_ttl_per_user(env, monkeypatch):
    calls = {"n": 0}
    original = source_status._build_status

    def _counted(user_id):
        calls["n"] += 1
        return original(user_id)

    monkeypatch.setattr(source_status, "_build_status", _counted)
    source_status.collect_status("Axeuh")
    source_status.collect_status("Axeuh")
    assert calls["n"] == 1
    source_status.collect_status("另一个用户")
    assert calls["n"] == 2
    source_status.reset_cache()
    source_status.collect_status("Axeuh")
    assert calls["n"] == 3
