# -*- coding: utf-8 -*-
"""PC-M10：认证失败原因可见（Uploader.auth_error / Manager 状态）。"""

import json
from email.message import Message
from urllib.error import HTTPError, URLError

from pc_sensor.manager import SensorManager
from pc_sensor.uploader import Uploader


class _FakeResponse:
    def __init__(self, status: int = 200, payload: dict | None = None):
        self.status = status
        self._payload = json.dumps(payload or {}).encode("utf-8")

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


# ============ Uploader.auth_error ============


def test_missing_credentials_sets_chinese_error():
    up = Uploader("https://example.invalid", "", "", "agent")

    assert up.has_token is False
    assert "未配置" in up.auth_error


def test_wrong_password_uses_backend_message(monkeypatch):
    def fake_urlopen(req, timeout=None, context=None):
        return _FakeResponse(200, {"success": False, "message": "用户名或密码错误"})

    monkeypatch.setattr("pc_sensor.uploader.urlopen", fake_urlopen)
    up = Uploader("https://example.invalid", "u", "wrong", "agent")

    assert up.has_token is False
    assert up.auth_error == "用户名或密码错误"


def test_wrong_password_without_message_uses_generic(monkeypatch):
    def fake_urlopen(req, timeout=None, context=None):
        return _FakeResponse(200, {"success": False})

    monkeypatch.setattr("pc_sensor.uploader.urlopen", fake_urlopen)
    up = Uploader("https://example.invalid", "u", "wrong", "agent")

    assert up.auth_error == "用户名或密码错误"


def test_backend_message_never_leaks_password(monkeypatch):
    secret = "p@ssw0rd-not-for-logs"

    def fake_urlopen(req, timeout=None, context=None):
        return _FakeResponse(
            200, {"success": False, "message": f"invalid credentials: {secret}"}
        )

    monkeypatch.setattr("pc_sensor.uploader.urlopen", fake_urlopen)
    up = Uploader("https://example.invalid", "u", secret, "agent")

    assert secret not in up.auth_error
    assert "******" in up.auth_error


def test_unreachable_backend_does_not_blame_password(monkeypatch):
    def fake_urlopen(req, timeout=None, context=None):
        raise URLError("connection refused")

    monkeypatch.setattr("pc_sensor.uploader.urlopen", fake_urlopen)
    up = Uploader("https://example.invalid", "u", "p", "agent")

    assert up.auth_error == "无法连接服务器"


def test_static_token_rejection_sets_token_error(monkeypatch):
    up = Uploader("https://example.invalid", "", "", "agent", auth_token="bad-static-token")
    assert up.has_token is True

    def fake_urlopen(req, timeout=None, context=None):
        raise HTTPError(req.full_url, 401, "Unauthorized", Message(), None)

    monkeypatch.setattr("pc_sensor.uploader.urlopen", fake_urlopen)

    assert up._send_batch([{"i": 1}]) is False
    assert up.has_token is False
    assert up.auth_error == "后端 Token 已被拒绝"
    assert "bad-static-token" not in up.auth_error


def test_successful_forced_relogin_clears_auth_error(monkeypatch):
    def failing_urlopen(req, timeout=None, context=None):
        raise URLError("offline")

    monkeypatch.setattr("pc_sensor.uploader.urlopen", failing_urlopen)
    up = Uploader("https://example.invalid", "u", "p", "agent")
    assert up.auth_error == "无法连接服务器"

    def working_urlopen(req, timeout=None, context=None):
        return _FakeResponse(200, {"success": True, "token": "fresh-token"})

    monkeypatch.setattr("pc_sensor.uploader.urlopen", working_urlopen)

    assert up.force_relogin() is True
    assert up.auth_error == ""


# ============ Manager 状态 ============


def test_manager_status_includes_auth_error(tmp_path):
    path = tmp_path / "pc_sensor_config.json"
    path.write_text(
        json.dumps({"enabled": True, "server_url": "", "username": "u"}),
        encoding="utf-8",
    )

    status = SensorManager(config_path=str(path)).get_status()

    assert status["logged_in"] is False
    assert "未配置" in status["auth_error"]
