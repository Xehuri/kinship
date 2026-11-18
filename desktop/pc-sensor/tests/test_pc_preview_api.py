# -*- coding: utf-8 -*-
"""预览 HTTP 端点：认证、契约形状、404 与内部错误契约。

除认证失败（401）外，所有内部错误必须返回 HTTP 200 + {"ok": false, "error": ...}。
"""

import json
import re
import sys

import pytest
from fastapi.testclient import TestClient

import pc_sensor_app
from test_pc_preview_fakes import (
    FakeActivity,
    FakeApps,
    FakeCapturer,
    FakeClipboard,
    FakeOcrChain,
    make_service,
    solid_image,
)

_VALID_TOKEN = "unit-test-preview-token-0123456789abcdef"
_AUTH = {"Authorization": f"Bearer {_VALID_TOKEN}"}
_PREVIEW_ENDPOINTS = (
    ("GET", "/pc-sensor/preview/status"),
    ("POST", "/pc-sensor/preview/config"),
    ("GET", "/pc-sensor/preview/frames"),
    ("GET", "/pc-sensor/preview/frame/f1"),
    ("GET", "/pc-sensor/preview/apps"),
    ("GET", "/pc-sensor/preview/clipboard"),
    ("GET", "/pc-sensor/preview/activity"),
    ("GET", "/pc-sensor/preview/export"),
)


@pytest.fixture
def preview(monkeypatch, tmp_path):
    """构造注入了假数据源的预览服务与 TestClient。"""
    monkeypatch.setattr(pc_sensor_app, "AGENT_TOKEN", _VALID_TOKEN)
    services = []

    def _create(**overrides):
        overrides.setdefault("capturer", FakeCapturer([solid_image()]))
        service = make_service(tmp_path, **overrides)
        services.append(service)
        pc_sensor_app.set_preview_service(service)
        return service, TestClient(pc_sensor_app.app)

    yield _create
    pc_sensor_app.set_preview_service(None)
    for service in services:
        service.stop()


def test_preview_endpoints_require_bearer_token(monkeypatch):
    monkeypatch.setattr(pc_sensor_app, "AGENT_TOKEN", _VALID_TOKEN)
    client = TestClient(pc_sensor_app.app)
    for method, path in _PREVIEW_ENDPOINTS:
        response = client.request(method, path, json={} if method == "POST" else None)
        assert response.status_code == 401, f"{path} 应要求 Bearer token"


def test_preview_endpoints_not_public():
    for path in pc_sensor_app.PUBLIC_PATHS:
        assert "preview" not in path
    assert pc_sensor_app.PUBLIC_GET_PATHS == set()
    assert pc_sensor_app.PUBLIC_CONFIG_PATH == ""


def test_status_shape(preview):
    _service, client = preview()
    response = client.get("/pc-sensor/preview/status", headers=_AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["privacy"] == "所有预览数据仅保存在本机内存，不上传服务器"
    assert body["interval_seconds"] == 20
    assert body["platform"] == sys.platform
    assert set(body["sources"]) == {"screen", "ocr", "apps", "clipboard", "activity"}
    assert set(body["sources"]["screen"]) == {"enabled", "available", "engine", "detail"}
    assert set(body["sources"]["ocr"]) == {"enabled", "available", "engine", "detail"}
    for key in ("apps", "clipboard", "activity"):
        assert set(body["sources"][key]) == {"enabled", "available", "detail"}
    assert set(body["counters"]) == {
        "frames",
        "skipped_frames",
        "ocr_texts",
        "clipboard_items",
        "app_events",
        "activity_minutes",
    }
    assert "last_frame_at" in body


def test_config_post_returns_success_and_persists(preview, tmp_path):
    _service, client = preview()
    response = client.post(
        "/pc-sensor/preview/config",
        headers=_AUTH,
        json={
            "enabled": True,
            "interval_seconds": 3,
            "sources": {"clipboard": True},
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["status"]["ok"] is True
    assert body["status"]["interval_seconds"] == 5
    assert body["status"]["sources"]["clipboard"]["enabled"] is True
    saved = json.loads((tmp_path / "preview_config.json").read_text(encoding="utf-8"))
    assert saved["interval_seconds"] == 5
    assert saved["sources"]["clipboard"] is True


def test_frames_and_frame_image(preview):
    service, client = preview()
    assert service.capture_once() is True
    response = client.get("/pc-sensor/preview/frames", headers=_AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["total"] == 1
    frame = body["frames"][0]
    assert set(frame) == {
        "id",
        "ts",
        "thumb",
        "width",
        "height",
        "change_ratio",
        "process",
        "title",
        "ocr",
    }
    assert frame["thumb"].startswith("data:image/jpeg;base64,")
    assert (frame["width"], frame["height"]) == (1600, 900)
    assert set(frame["ocr"]) == {"engine", "ms", "lang", "chars", "truncated", "text"}
    image_response = client.get(
        f"/pc-sensor/preview/frame/{frame['id']}", headers=_AUTH
    )
    assert image_response.status_code == 200
    assert image_response.headers["content-type"].startswith("image/jpeg")
    assert image_response.content.startswith(b"\xff\xd8")


def test_frame_not_found_returns_json_404(preview):
    _service, client = preview()
    response = client.get("/pc-sensor/preview/frame/f404", headers=_AUTH)
    assert response.status_code == 404
    body = response.json()
    assert body["ok"] is False
    assert body["error"]


def test_apps_endpoint_shape(preview):
    apps = FakeApps(
        elapsed=[{"process": "chrome.exe", "title": "页面", "seconds": 12.0}]
    )
    service, client = preview(apps=apps)
    service.poll_once()
    response = client.get("/pc-sensor/preview/apps?limit=50", headers=_AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["available"] is True
    assert body["current"]["process"] == "chrome.exe"
    assert body["today"][0]["seconds"] == 12
    assert body["total_seconds"] == 12
    assert isinstance(body["events"], list)


def test_clipboard_endpoint_shape(preview):
    clipboard = FakeClipboard([{"text": "剪贴板内容", "chars": 5, "truncated": False}])
    service, client = preview(clipboard=clipboard)
    service.update_config({"sources": {"clipboard": True}})
    service.poll_once()
    response = client.get("/pc-sensor/preview/clipboard?limit=20", headers=_AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["enabled"] is True
    assert body["available"] is True
    item = body["items"][0]
    assert item["id"] == "c1"
    assert item["text"] == "剪贴板内容"
    assert item["chars"] == 5
    assert item["truncated"] is False


def test_activity_endpoint_shape(preview):
    service, client = preview(activity=FakeActivity(idle_seconds=12.0, minute="12:28"))
    service.poll_once()
    response = client.get("/pc-sensor/preview/activity?minutes=30", headers=_AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["available"] is True
    assert body["idle_seconds"] == 12
    assert body["minutes"] == [{"minute": "12:28", "active_seconds": 2}]


def test_export_endpoint_attachment(preview):
    service, client = preview()
    service.capture_once()
    response = client.get("/pc-sensor/preview/export", headers=_AUTH)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert re.search(r"kinship-preview-\d{8}-\d{6}\.json", disposition)
    body = response.json()
    assert body["ok"] is True
    assert set(body) == {
        "ok",
        "generated_at",
        "agent_id",
        "version",
        "config",
        "status",
        "frames",
        "apps",
        "clipboard",
        "activity",
    }
    assert body["version"] == pc_sensor_app.VERSION
    assert body["agent_id"] == pc_sensor_app.load_device_identity()[0]
    assert body["frames"][0]["thumb"].startswith("data:image/jpeg;base64,")


def test_internal_error_returns_ok_false_with_200(monkeypatch):
    class _BrokenService:
        def status(self):
            raise RuntimeError("模拟内部错误")

    monkeypatch.setattr(pc_sensor_app, "AGENT_TOKEN", _VALID_TOKEN)
    pc_sensor_app.set_preview_service(_BrokenService())
    try:
        client = TestClient(pc_sensor_app.app)
        response = client.get("/pc-sensor/preview/status", headers=_AUTH)
    finally:
        pc_sensor_app.set_preview_service(None)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert "模拟内部错误" in body["error"]


def test_config_post_disable_stops_service(preview):
    service, client = preview()
    service.start()
    assert service.running is True
    response = client.post(
        "/pc-sensor/preview/config", headers=_AUTH, json={"enabled": False}
    )
    assert response.status_code == 200
    assert response.json()["status"]["enabled"] is False
    assert service.running is False
