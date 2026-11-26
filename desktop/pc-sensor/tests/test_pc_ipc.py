# -*- coding: utf-8 -*-
"""stdio JSON-RPC 引擎：分发、错误码、事件、退出与预览透传。

全部用例都靠注入假 manager / 假 preview 驱动，不需要 FastAPI、真实采集器
或本机端口；契约见 desktop/docs 下的 stdio JSON-RPC 契约（v1）。
"""

import base64
import io
import json
import threading
import time

import pytest

from pc_sensor import ipc
from pc_sensor.preview.service import PRIVACY_NOTICE
from pc_sensor.transport import CandidateError

from test_pc_preview_fakes import (
    FakeActivity,
    FakeApps,
    FakeCapturer,
    FakeClipboard,
    FakeUia,
    FakeWindows,
    fake_window,
    make_service,
    solid_image,
)

VERSION = "9.9.9"
DATA_DIR = "/tmp/pc-sensor-data"
PID = 4321


# ============================================================
# 测试替身
# ============================================================


class _FakeUploader:
    """假上传器：控制登录结果与 Token 快照。"""

    def __init__(
        self,
        *,
        success: bool = True,
        auth_error: str = "",
        has_token: bool = True,
        token: str = "fake-backend-token",
        expires_in: int | None = 3600,
        raise_on_relogin: bool = False,
    ) -> None:
        self._success = success
        self.auth_error = auth_error
        self.has_token = has_token
        self._token = token
        self._expires_in = expires_in
        self._raise = raise_on_relogin
        self.relogin_calls = 0

    def force_relogin(self) -> bool:
        self.relogin_calls += 1
        if self._raise:
            raise RuntimeError("模拟登录异常")
        return self._success

    def auth_token_snapshot(self) -> dict:
        return {"token": self._token, "expires_in": self._expires_in}


class _FakeManager:
    """假采集管理器：记录启停与配置写入，状态可注入异常。"""

    def __init__(
        self,
        *,
        enabled: bool = False,
        uploader: _FakeUploader | None = None,
        status_error: bool = False,
        update_error: Exception | None = None,
    ) -> None:
        self._config = {
            "enabled": enabled,
            "server_url": "",
            "agent_id": "pc-1",
            "agent_name": "测试机",
            "backend_token": "******",
            "endpoint_candidates": [],
            "ssl_verify": True,
            "ssl_ca_file": "",
        }
        self.uploader = uploader if uploader is not None else _FakeUploader()
        self.status_error = status_error
        self.update_error = update_error
        self.calls: list[tuple[dict, bool]] = []
        self.start_calls = 0
        self.stop_calls = 0
        self.running = False

    @property
    def config(self) -> dict:
        return dict(self._config)

    def update_config(self, patch, *, encrypt_backend_token: bool = False) -> dict:
        if self.update_error is not None:
            raise self.update_error
        self.calls.append((dict(patch), encrypt_backend_token))
        self._config.update(patch)
        result = dict(self._config)
        if result.get("backend_token"):
            result["backend_token"] = "******"
        return result

    def start(self) -> None:
        self.start_calls += 1
        if self._config.get("enabled", False):
            self.running = True

    def stop(self) -> None:
        self.stop_calls += 1
        self.running = False

    def get_status(self) -> dict:
        if self.status_error:
            raise RuntimeError("模拟状态读取失败")
        return {
            "running": self.running,
            "enabled": bool(self._config.get("enabled")),
            "logged_in": bool(self.uploader.has_token),
            "auth_error": self.uploader.auth_error,
            "window": False,
            "idle": False,
            "last_events": [],
            "queue_size": 0,
            "current_endpoint": "",
        }


def make_handler(
    *,
    manager=None,
    preview=None,
    log_path: str = "",
    shutdown_event: threading.Event | None = None,
):
    """构造注入假依赖的分发器。"""
    fake_manager = manager if manager is not None else _FakeManager()
    context = ipc.EngineContext(
        version=VERSION,
        data_dir=DATA_DIR,
        log_path=log_path or "/nonexistent/pc-sensor.log",
        manager_getter=lambda: fake_manager,
        preview_getter=lambda: preview,
        instance_id_getter=lambda: "inst-42",
        platform="win32",
        pid=PID,
    )
    return ipc.RpcHandler(context, shutdown_event=shutdown_event), fake_manager


def request(request_id, method: str, params=None) -> dict:
    """构造一条请求。"""
    payload: dict = {"id": request_id, "method": method}
    if params is not None:
        payload["params"] = params
    return payload


def _decode_lines(stream: io.BytesIO) -> list[dict]:
    """把 LineWriter 输出还原成 JSON 列表。"""
    text = stream.getvalue().decode("utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    """轮询等待条件成立。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class _GatedInput:
    """第一行返回 shutdown 请求，之后阻塞到测试放行（验证不依赖 stdin EOF）。"""

    def __init__(self, first_line: bytes) -> None:
        self._first = first_line
        self._served = False
        self.released = threading.Event()

    def readline(self):
        if not self._served:
            self._served = True
            return self._first
        self.released.wait(5.0)
        return b""


@pytest.fixture
def preview(tmp_path):
    """真实 PreviewService + 假数据源（配置写临时目录）。"""
    services = []

    def _create(**overrides):
        overrides.setdefault("capturer", FakeCapturer([solid_image()]))
        service = make_service(tmp_path, **overrides)
        services.append(service)
        return service

    yield _create
    for service in services:
        service.stop()


# ============================================================
# 基础方法
# ============================================================


def test_ping_reports_engine_identity():
    handler, _manager = make_handler()
    response = handler.dispatch(request(1, "ping"))

    assert response == {
        "id": 1,
        "ok": True,
        "result": {
            "version": VERSION,
            "pid": PID,
            "platform": "win32",
            "dataDir": DATA_DIR,
            "instanceId": "inst-42",
        },
    }


def test_status_get_merges_desktop_identity():
    handler, manager = make_handler()
    manager.running = True
    response = handler.dispatch(request(2, "status.get"))

    result = response["result"]
    assert result["running"] is True
    assert result["enabled"] is False
    assert result["pid"] == PID
    assert result["data_dir"] == DATA_DIR
    assert result["instance_id"] == "inst-42"
    assert result["version"] == VERSION
    for key in ("logged_in", "auth_error", "window", "idle", "last_events", "queue_size"):
        assert key in result


def test_config_get_returns_masked_config():
    handler, _manager = make_handler()
    response = handler.dispatch(request(3, "config.get"))

    assert response["ok"] is True
    assert response["result"]["backend_token"] == "******"
    assert response["result"]["enabled"] is False


def test_config_set_starts_collector_when_enabled():
    handler, manager = make_handler()
    response = handler.dispatch(
        request(4, "config.set", {"patch": {"enabled": True}})
    )

    assert response["ok"] is True
    assert response["result"]["success"] is True
    assert response["result"]["config"]["enabled"] is True
    assert manager.calls == [({"enabled": True}, False)]
    assert manager.start_calls == 1
    assert manager.running is True


def test_config_set_stops_collector_when_disabled():
    handler, manager = make_handler(manager=_FakeManager(enabled=True))
    manager.running = True

    response = handler.dispatch(request(5, "config.set", {"patch": {"enabled": False}}))

    assert response["result"]["config"]["enabled"] is False
    assert manager.stop_calls == 1
    assert manager.running is False


def test_config_set_candidate_error_maps_invalid_params():
    manager = _FakeManager(update_error=CandidateError("端点候选无效"))
    handler, _feature = make_handler(manager=manager)

    response = handler.dispatch(
        request(6, "config.set", {"patch": {"endpoint_candidates": [1]}})
    )

    assert response["ok"] is False
    assert response["error"] == {"code": "invalid_params", "message": "端点候选无效"}
    assert manager.calls == []


def test_sensor_controls_start_stop_restart():
    handler, manager = make_handler(manager=_FakeManager(enabled=True))

    started = handler.dispatch(request(7, "sensor.start"))
    assert started["result"] == {"running": True}
    assert manager.start_calls == 1

    stopped = handler.dispatch(request(8, "sensor.stop"))
    assert stopped["result"] == {"running": False}
    assert manager.stop_calls == 1

    restarted = handler.dispatch(request(9, "sensor.restart"))
    assert restarted["result"] == {"running": True}
    assert (manager.stop_calls, manager.start_calls) == (2, 2)


def test_sensor_test_login_success():
    manager = _FakeManager(uploader=_FakeUploader(success=True, has_token=True))
    handler, _feature = make_handler(manager=manager)

    result = handler.dispatch(request(10, "sensor.test_login"))["result"]

    assert result == {
        "success": True,
        "logged_in": True,
        "auth_error": "",
        "message": "登录成功",
    }


def test_sensor_test_login_reports_auth_error():
    manager = _FakeManager(
        uploader=_FakeUploader(success=False, has_token=False, auth_error="用户名或密码错误")
    )
    handler, _feature = make_handler(manager=manager)

    result = handler.dispatch(request(11, "sensor.test_login"))["result"]

    assert result["success"] is False
    assert result["message"] == "用户名或密码错误"


def test_sensor_test_login_never_raises():
    manager = _FakeManager(
        uploader=_FakeUploader(success=False, has_token=False, raise_on_relogin=True)
    )
    handler, _feature = make_handler(manager=manager)

    response = handler.dispatch(request(12, "sensor.test_login"))

    assert response["ok"] is True
    assert response["result"]["message"] == "登录失败，请检查账号密码与服务器地址"


def test_auth_token_returns_uploader_snapshot():
    manager = _FakeManager(
        uploader=_FakeUploader(token="fixture-token", expires_in=120)
    )
    handler, _feature = make_handler(manager=manager)

    result = handler.dispatch(request(13, "auth.token"))["result"]

    assert result == {"token": "fixture-token", "expires_in": 120}


def test_logs_tail_reads_file(tmp_path):
    log_path = tmp_path / "pc-sensor.log"
    log_path.write_text(
        "\n".join(f"line{index}" for index in range(1, 11)) + "\n", encoding="utf-8"
    )
    handler, _manager = make_handler(log_path=str(log_path))

    result = handler.dispatch(request(14, "logs.tail", {"lines": 3}))["result"]

    assert result["ok"] is True
    assert result["path"] == str(log_path)
    assert result["lines"] == ["line8", "line9", "line10"]


def test_logs_tail_missing_file_returns_empty(tmp_path):
    handler, _manager = make_handler(log_path=str(tmp_path / "missing.log"))

    result = handler.dispatch(request(15, "logs.tail"))["result"]

    assert result == {"ok": True, "path": str(tmp_path / "missing.log"), "lines": []}


# ============================================================
# 配对
# ============================================================


def test_pair_enroll_updates_config(monkeypatch):
    manager = _FakeManager()
    handler, _feature = make_handler(manager=manager)
    monkeypatch.setattr(
        ipc.pairing,
        "enroll",
        lambda **kwargs: {
            "device_id": "pc-1",
            "device_token": "device-token-secret",
            "signal_url": "wss://signal.example",
            "endpoints": {
                "frp": "https://frp.example:8768",
                "ipv6": "https://home.example:23443",
            },
        },
    )

    response = handler.dispatch(
        request(
            16,
            "pair.enroll",
            {"pairing_code": "12345678", "server_url": "https://server.example:8768"},
        )
    )

    assert response["ok"] is True
    assert response["result"]["success"] is True
    assert response["result"]["config"]["backend_token"] == "******"
    assert "device-token-secret" not in json.dumps(response, ensure_ascii=False)

    updates, encrypt_flag = manager.calls[0]
    assert encrypt_flag is True
    assert updates["server_url"] == "https://server.example:8768"
    assert updates["backend_token"] == "device-token-secret"
    assert [entry["name"] for entry in updates["endpoint_candidates"]] == ["ipv6", "frp"]


def test_pair_enroll_error_maps_invalid_params(monkeypatch):
    manager = _FakeManager()
    handler, _feature = make_handler(manager=manager)

    def fail_enroll(**kwargs):
        raise ipc.pairing.PairingError("配对失败（HTTP 400）")

    monkeypatch.setattr(ipc.pairing, "enroll", fail_enroll)

    response = handler.dispatch(
        request(17, "pair.enroll", {"pairing_code": "12345678"})
    )

    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_params"
    assert response["error"]["message"] == "配对失败（HTTP 400）"
    assert manager.calls == []


def test_pair_enroll_requires_pairing_code():
    handler, _manager = make_handler()

    response = handler.dispatch(request(18, "pair.enroll", {}))

    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_params"
    assert "pairing_code" in response["error"]["message"]


# ============================================================
# 错误码
# ============================================================


def test_unknown_method_returns_unknown_method():
    handler, _manager = make_handler()

    response = handler.dispatch(request(20, "sensor.explode"))

    assert response["ok"] is False
    assert response["error"]["code"] == "unknown_method"


def test_invalid_params_for_missing_patch():
    handler, _manager = make_handler()

    response = handler.dispatch(request(21, "config.set", {}))

    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_params"


def test_invalid_params_for_non_object_params():
    handler, _manager = make_handler()

    response = handler.dispatch(
        {"id": 22, "method": "preview.frames", "params": [1, 2]}
    )

    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_params"


def test_invalid_params_for_bad_limit():
    handler, _manager = make_handler()

    response = handler.dispatch(
        request(23, "logs.tail", {"lines": "many"})
    )

    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_params"


def test_internal_error_does_not_raise_and_keeps_serving():
    handler, _manager = make_handler(manager=_FakeManager(status_error=True))

    failed = handler.dispatch(request(24, "status.get"))
    assert failed["ok"] is False
    assert failed["error"]["code"] == "internal"

    alive = handler.dispatch(request(25, "ping"))
    assert alive["ok"] is True


def test_notification_without_id_returns_none():
    handler, _manager = make_handler()

    assert handler.dispatch({"method": "ping", "params": {}}) is None


def test_shutdown_sets_event_and_returns_success():
    event = threading.Event()
    handler, _manager = make_handler(shutdown_event=event)

    response = handler.dispatch(request(26, "shutdown"))

    assert response == {"id": 26, "ok": True, "result": {"success": True}}
    assert event.is_set() is True


# ============================================================
# 预览方法透传（真实 PreviewService + 假数据源）
# ============================================================


def test_preview_status_shape(preview):
    service = preview()
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(30, "preview.status"))["result"]

    assert result["ok"] is True
    assert result["privacy"] == PRIVACY_NOTICE
    assert result["interval_seconds"] == 60
    assert result["capture_mode"] == "event"
    assert result["min_interval_seconds"] == 3
    assert set(result["sources"]) == {
        "screen",
        "ocr",
        "uia",
        "apps",
        "clipboard",
        "activity",
    }
    assert set(result["sources"]["screen"]) == {"enabled", "available", "engine", "detail"}
    assert set(result["sources"]["uia"]) == {"enabled", "available", "engine", "detail"}
    for key in ("apps", "clipboard", "activity"):
        assert set(result["sources"][key]) == {"enabled", "available", "detail"}
    assert result["ocr"]["selected"] == "auto"
    assert [item["id"] for item in result["ocr"]["engines"]] == [
        "auto",
        "winsdk",
        "tesseract",
        "rapidocr",
        "off",
    ]
    assert result["uia"]["available"] is True
    assert set(result["counters"]) == {
        "frames",
        "frame_total",
        "skipped_frames",
        "skipped_privacy",
        "ocr_texts",
        "uia_texts",
        "hybrid_texts",
        "deduped_frames",
        "aligned_misses",
        "clipboard_items",
        "app_events",
        "activity_minutes",
    }
    assert result["triggers"] == []
    assert "last_frame_at" in result


def test_preview_config_set_persists_and_syncs_runtime(preview, tmp_path):
    service = preview()
    handler, _manager = make_handler(preview=service)

    response = handler.dispatch(
        request(
            31,
            "preview.config.set",
            {"patch": {"enabled": True, "interval_seconds": 3, "sources": {"clipboard": True}}},
        )
    )

    assert response["ok"] is True
    assert response["result"]["success"] is True
    status = response["result"]["status"]
    assert status["enabled"] is True
    assert status["interval_seconds"] == 5
    assert status["sources"]["clipboard"]["enabled"] is True
    assert service.running is True

    saved = json.loads((tmp_path / "preview_config.json").read_text(encoding="utf-8"))
    assert saved["enabled"] is True
    assert saved["interval_seconds"] == 5

    disabled = handler.dispatch(
        request(32, "preview.config.set", {"patch": {"enabled": False}})
    )
    assert disabled["result"]["status"]["enabled"] is False
    assert service.running is False


def test_preview_config_set_ocr_trigger_four_keys(preview, tmp_path):
    """preview.config.set 接受四个触发键，status.ocr.trigger 回显并落盘。"""
    service = preview()
    handler, _manager = make_handler(preview=service)

    response = handler.dispatch(
        request(
            36,
            "preview.config.set",
            {
                "patch": {
                    "ocr_trigger_mode": "always",
                    "ocr_min_chars": 120,
                    "ocr_min_lines": 4,
                    "ocr_force_processes": [" Notepad.EXE ", "notepad.exe"],
                }
            },
        )
    )

    assert response["ok"] is True
    trigger = response["result"]["status"]["ocr"]["trigger"]
    assert trigger == {
        "mode": "always",
        "min_chars": 120,
        "min_lines": 4,
        "force_processes": ["notepad.exe"],
    }
    saved = json.loads((tmp_path / "preview_config.json").read_text(encoding="utf-8"))
    assert saved["ocr_trigger_mode"] == "always"
    assert saved["ocr_min_chars"] == 120
    assert saved["ocr_min_lines"] == 4
    assert saved["ocr_force_processes"] == ["notepad.exe"]


def test_preview_frames_and_frame_image(preview):
    service = preview()
    assert service.capture_once() is True
    handler, _manager = make_handler(preview=service)

    frames = handler.dispatch(request(33, "preview.frames"))["result"]
    assert frames["ok"] is True
    assert frames["total"] == 1
    frame = frames["frames"][0]
    assert set(frame) == {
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
    assert frame["trigger"] == "manual"
    assert frame["text_source"] in ("uia", "hybrid")
    assert frame["text_hash"]
    assert frame["aligned"] is True
    assert frame["deduped_hits"] == 0
    assert frame["uia"]["elements"] == 2
    assert frame["elements_preview"][0]["role"] == "Window"
    assert frame["thumb"].startswith("data:image/jpeg;base64,")
    assert (frame["width"], frame["height"]) == (1600, 900)

    image = handler.dispatch(
        request(34, "preview.frame_image", {"id": frame["id"]})
    )["result"]
    assert image["mime"] == "image/jpeg"
    assert image["id"] == frame["id"]
    assert base64.b64decode(image["base64"]).startswith(b"\xff\xd8")


def test_preview_frame_image_missing_returns_invalid_params(preview):
    service = preview()
    handler, _manager = make_handler(preview=service)

    response = handler.dispatch(
        request(35, "preview.frame_image", {"id": "f404"})
    )

    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_params"


def test_preview_apps_shape(preview):
    apps = FakeApps(elapsed=[{"process": "chrome.exe", "title": "页面", "seconds": 12.0}])
    service = preview(apps=apps)
    service.poll_once()
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(36, "preview.apps", {"limit": 50}))["result"]

    assert result["ok"] is True
    assert result["available"] is True
    assert result["current"]["process"] == "chrome.exe"
    assert result["today"][0]["seconds"] == 12
    assert result["total_seconds"] == 12
    assert isinstance(result["events"], list)


def test_preview_clipboard_shape(preview):
    clipboard = FakeClipboard([{"text": "剪贴板内容", "chars": 5, "truncated": False}])
    service = preview(clipboard=clipboard)
    service.update_config({"sources": {"clipboard": True}})
    service.poll_once()
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(37, "preview.clipboard"))["result"]

    assert result["ok"] is True
    assert result["enabled"] is True
    assert result["available"] is True
    assert result["items"][0]["id"] == "c1"
    assert result["items"][0]["text"] == "剪贴板内容"


def test_preview_activity_shape(preview):
    activity = FakeActivity(idle_seconds=12.0, minute="12:28")
    service = preview(activity=activity)
    service.poll_once()
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(38, "preview.activity"))["result"]

    assert result["ok"] is True
    assert result["available"] is True
    assert result["idle_seconds"] == 12
    assert result["minutes"] == [{"minute": "12:28", "active_seconds": 2}]


def test_preview_uia_test_returns_snapshot(preview):
    """preview.uia.test 透传快照，并把节点条数限制在参数范围内。"""
    service = preview(uia=FakeUia(text="测试文本"))
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(
        request(40, "preview.uia.test", {"max_elements": 1})
    )["result"]

    assert result["ok"] is True
    snapshot = result["snapshot"]
    assert snapshot["app"] == "chrome.exe"
    assert snapshot["elements"] == 2
    assert len(snapshot["nodes"]) == 1
    assert snapshot["nodes"][0]["role"] == "Window"


def test_preview_uia_test_reports_reason_when_unavailable(preview):
    """UIA 不可用时返回 ok=false 与中文原因（不是 RPC 错误）。"""
    service = preview(uia=FakeUia(available=False, detail="UI Automation 仅 Windows 支持"))
    handler, _manager = make_handler(preview=service)

    response = handler.dispatch(request(41, "preview.uia.test"))

    assert response["ok"] is True
    assert response["result"]["ok"] is False
    assert "Windows" in response["result"]["error"]


def test_preview_uia_test_rejects_bad_params(preview):
    """非整数的 hwnd / max_elements 按 invalid_params 拒绝。"""
    service = preview()
    handler, _manager = make_handler(preview=service)

    response = handler.dispatch(
        request(42, "preview.uia.test", {"max_elements": "很多"})
    )

    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_params"


def test_preview_service_unavailable_maps_internal():
    handler, _manager = make_handler(preview=None)

    response = handler.dispatch(request(39, "preview.status"))

    assert response["ok"] is False
    assert response["error"]["code"] == "internal"
    assert "预览" in response["error"]["message"]


# ============================================================
# 事件
# ============================================================


def test_ready_event_shape():
    handler, _manager = make_handler()

    assert handler.ready_event() == {
        "event": "ready",
        "data": {"version": VERSION, "pid": PID, "platform": "win32"},
    }


def test_status_event_shape():
    handler, _manager = make_handler()

    event = handler.status_event()

    assert event["event"] == "status"
    assert event["data"]["pid"] == PID
    assert event["data"]["version"] == VERSION


def test_pump_status_events_writes_periodic_events():
    handler, _manager = make_handler()
    out = io.BytesIO()
    stop = threading.Event()
    thread = threading.Thread(
        target=ipc.pump_status_events,
        args=(ipc.LineWriter(out), handler, stop, 0.05),
        daemon=True,
    )
    thread.start()
    try:
        assert _wait_until(lambda: len(_decode_lines(out)) >= 2)
    finally:
        stop.set()
        thread.join(timeout=2.0)

    events = _decode_lines(out)
    assert all(item["event"] == "status" for item in events)
    assert events[0]["data"]["running"] is False
    assert events[0]["data"]["pid"] == PID


def test_pump_status_events_pushes_on_change_without_waiting_interval():
    handler, manager = make_handler()
    out = io.BytesIO()
    stop = threading.Event()
    thread = threading.Thread(
        target=ipc.pump_status_events,
        args=(ipc.LineWriter(out), handler, stop, 5.0),
        daemon=True,
    )
    thread.start()
    try:
        assert _wait_until(lambda: len(_decode_lines(out)) >= 1)
        manager.running = True
        assert _wait_until(lambda: len(_decode_lines(out)) >= 2, timeout=3.0)
    finally:
        stop.set()
        thread.join(timeout=2.0)

    events = _decode_lines(out)
    assert events[1]["data"]["running"] is True


# ============================================================
# run_stdio：行协议与退出
# ============================================================


def test_run_stdio_writes_ready_before_requests():
    handler, _manager = make_handler()
    out = io.BytesIO()
    cleaned: list[int] = []

    code = ipc.run_stdio(
        io.BytesIO(b""),
        out,
        handler,
        cleanup=lambda: cleaned.append(1),
        status_interval=None,
    )

    assert code == 0
    payloads = _decode_lines(out)
    assert payloads[0]["event"] == "ready"
    assert payloads[0]["data"]["version"] == VERSION
    assert cleaned == [1]


def test_run_stdio_echoes_request_ids():
    handler, _manager = make_handler()
    out = io.BytesIO()
    requests = (
        b'{"id": 11, "method": "ping", "params": {}}\n'
        b'{"id": 12, "method": "config.get", "params": {}}\n'
    )

    code = ipc.run_stdio(io.BytesIO(requests), out, handler, status_interval=None)

    assert code == 0
    payloads = _decode_lines(out)
    assert payloads[0]["event"] == "ready"
    assert [item["id"] for item in payloads[1:]] == [11, 12]
    assert all(item["ok"] is True for item in payloads[1:])


def test_run_stdio_ignores_non_json_lines():
    handler, _manager = make_handler()
    out = io.BytesIO()
    requests = b"not a json line\n" + b'{"id": 13, "method": "ping", "params": {}}\n'

    ipc.run_stdio(io.BytesIO(requests), out, handler, status_interval=None)

    payloads = _decode_lines(out)
    assert len(payloads) == 2
    assert payloads[1]["id"] == 13


def test_run_stdio_ignores_oversized_lines(monkeypatch):
    monkeypatch.setattr(ipc, "MAX_LINE_BYTES", 64)
    handler, _manager = make_handler()
    out = io.BytesIO()
    oversized = b'{"id": 14, "method": "ping", "params": {"x": "' + b"a" * 200 + b'"}}\n'
    requests = oversized + b'{"id":15,"method":"ping"}\n'

    ipc.run_stdio(io.BytesIO(requests), out, handler, status_interval=None)

    payloads = _decode_lines(out)
    assert len(payloads) == 2
    assert payloads[1]["id"] == 15


def test_run_stdio_survives_internal_error():
    handler, _manager = make_handler(manager=_FakeManager(status_error=True))
    out = io.BytesIO()
    requests = (
        b'{"id": 16, "method": "status.get", "params": {}}\n'
        b'{"id": 17, "method": "ping", "params": {}}\n'
    )

    code = ipc.run_stdio(io.BytesIO(requests), out, handler, status_interval=None)

    assert code == 0
    payloads = _decode_lines(out)
    assert payloads[1]["ok"] is False
    assert payloads[1]["error"]["code"] == "internal"
    assert payloads[2]["id"] == 17
    assert payloads[2]["ok"] is True


def test_run_stdio_exits_on_shutdown_without_stdin_eof():
    handler, _manager = make_handler()
    gated = _GatedInput(b'{"id": 18, "method": "shutdown", "params": {}}\n')
    out = io.BytesIO()
    cleaned: list[int] = []
    started = time.monotonic()
    try:
        code = ipc.run_stdio(
            gated,
            out,
            handler,
            cleanup=lambda: cleaned.append(1),
            status_interval=None,
        )
    finally:
        gated.released.set()
    elapsed = time.monotonic() - started

    assert code == 0
    assert elapsed < 3.0
    assert cleaned == [1]
    payloads = _decode_lines(out)
    assert payloads[0]["event"] == "ready"
    assert payloads[1] == {"id": 18, "ok": True, "result": {"success": True}}
    assert handler.shutdown_event.is_set() is True


def test_run_stdio_emits_status_events_when_enabled():
    handler, _manager = make_handler()
    gated = _GatedInput(b'{"id": 19, "method": "ping", "params": {}}\n')
    out = io.BytesIO()
    timer = threading.Timer(0.3, handler.shutdown_event.set)
    timer.daemon = True
    timer.start()
    try:
        ipc.run_stdio(gated, out, handler, status_interval=0.05)
    finally:
        timer.cancel()
        gated.released.set()

    payloads = _decode_lines(out)
    assert payloads[0]["event"] == "ready"
    events = [item for item in payloads if item.get("event") == "status"]
    assert events, "应至少推送一条 status 事件"
    assert events[0]["data"]["version"] == VERSION
    responses = [item for item in payloads if item.get("id") == 19]
    assert responses and responses[0]["ok"] is True


# ============================================================
# 采集历史 / 单帧详情 / 立即采集 / 窗口枚举 / 预览帧事件
# ============================================================

# preview.history 摘要字段顺序（契约 §1.1 + text_head / ocr_skip）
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


def test_preview_history_empty(preview):
    """没有帧时 history 返回 total=0 + 环形缓冲容量。"""
    service = preview()
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(60, "preview.history"))["result"]

    assert result == {"total": 0, "capacity": 20, "frames": []}


def test_preview_history_summary_fields(preview):
    """history 摘要字段顺序固定，不含缩略图与正文。"""
    service = preview()
    assert service.capture_once() is True
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(61, "preview.history", {"limit": 5}))["result"]

    assert list(result) == ["total", "capacity", "frames"]
    assert result["total"] == 1
    assert result["capacity"] == 20
    summary = result["frames"][0]
    assert list(summary) == SUMMARY_FIELDS
    for forbidden in ("thumb", "text", "ocr", "elements_preview", "uia"):
        assert forbidden not in summary
    assert summary["id"] == service.history()["frames"][0]["id"]
    assert summary["trigger"] == "manual"
    assert summary["elements"] == 2


def test_preview_history_limit_clamp_and_bad_params(preview):
    """limit 超上限被夹紧，非整数按 invalid_params 返回。"""
    service = preview()
    assert service.capture_once() is True
    handler, _manager = make_handler(preview=service)

    clamped = handler.dispatch(request(62, "preview.history", {"limit": 999}))["result"]
    assert len(clamped["frames"]) == 1

    bad = handler.dispatch(request(63, "preview.history", {"limit": "很多"}))
    assert bad["ok"] is False
    assert bad["error"]["code"] == "invalid_params"


def test_preview_frame_rpc_returns_full_record(preview):
    """preview.frame 返回完整帧（含缩略图 / 正文 / 元素表）。"""
    service = preview()
    assert service.capture_once() is True
    frame_id = service.history()["frames"][0]["id"]
    handler, _manager = make_handler(preview=service)

    record = handler.dispatch(request(64, "preview.frame", {"id": frame_id}))["result"]

    assert record["id"] == frame_id
    assert record["thumb"].startswith("data:image/jpeg;base64,")
    assert record["text"]
    assert record["elements_preview"][0]["role"] == "Window"
    assert record["trigger"] == "manual"


def test_preview_frame_rpc_missing_or_bad_params(preview):
    """不存在 / 已淘汰 / 缺参数都按 invalid_params + 中文原因返回。"""
    service = preview()
    handler, _manager = make_handler(preview=service)

    response = handler.dispatch(request(65, "preview.frame", {"id": "f404"}))
    assert response["ok"] is False
    assert response["error"] == {
        "code": "invalid_params",
        "message": "预览帧不存在或已被淘汰",
    }

    missing = handler.dispatch(request(66, "preview.frame", {}))
    assert missing["error"]["code"] == "invalid_params"
    blank = handler.dispatch(request(67, "preview.frame", {"id": "   "}))
    assert blank["error"]["code"] == "invalid_params"


def test_preview_capture_rpc_success(preview):
    """preview.capture 立即采集一帧（trigger=manual）并返回帧 id。"""
    service = preview()
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(68, "preview.capture"))["result"]

    assert set(result) == {"ok", "id", "reason"}
    assert result["ok"] is True
    assert result["reason"] == ""
    assert result["id"] == service.history()["frames"][0]["id"]
    assert service.history()["frames"][0]["trigger"] == "manual"


def test_preview_capture_rpc_reports_reason(preview):
    """未启用时给中文原因，id 为空串。"""
    service = preview()
    service.update_config({"enabled": False})
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(69, "preview.capture"))["result"]

    assert result == {"ok": False, "id": "", "reason": "本地数据预览未启用"}


def test_preview_windows_rpc_shape(preview):
    """preview.windows 透出窗口列表，limit 夹紧到 1..50。"""
    windows = FakeWindows(
        [
            fake_window(901, "记事本", "notepad.exe", 4100),
            fake_window(902, "示例页面", "chrome.exe", 4200),
        ]
    )
    service = preview(windows=windows)
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(70, "preview.windows", {"limit": 1}))["result"]
    assert set(result) == {"available", "detail", "windows"}
    assert result["available"] is True
    assert result["detail"] == ""
    assert len(result["windows"]) == 1
    assert list(result["windows"][0]) == ["hwnd", "title", "process", "pid"]
    assert windows.limits == [1]

    handler.dispatch(request(71, "preview.windows", {"limit": 999}))
    assert windows.limits[-1] == 50


def test_preview_windows_rpc_off_windows(preview):
    """非 Windows 平台：available=false + 中文原因 + 空数组。"""
    from pc_sensor.preview.windows import WindowEnumerator

    service = preview(windows=WindowEnumerator())
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(request(72, "preview.windows"))["result"]

    assert result["available"] is False
    assert result["windows"] == []
    assert "Windows" in result["detail"]


def test_preview_uia_test_passes_hwnd_through(preview):
    """preview.uia.test 把 hwnd 透传给读取器（界面「选择窗口」用）。"""
    uia = FakeUia(text="目标窗口文本")
    service = preview(uia=uia)
    handler, _manager = make_handler(preview=service)

    result = handler.dispatch(
        request(73, "preview.uia.test", {"hwnd": 5678, "max_elements": 1})
    )["result"]

    assert result["ok"] is True
    assert uia.read_hwnds == [5678]
    assert len(result["snapshot"]["nodes"]) == 1


def test_preview_status_includes_max_frames(preview):
    """preview.status 透出 max_frames 供「保留帧数」控件回显。"""
    service = preview()
    handler, _manager = make_handler(preview=service)

    assert handler.dispatch(request(74, "preview.status"))["result"]["max_frames"] == 20

    handler.dispatch(
        request(
            75,
            "preview.config.set",
            {"patch": {"max_frames": 7, "enabled": False}},
        )
    )

    assert handler.dispatch(request(76, "preview.status"))["result"]["max_frames"] == 7


# ---- preview.frame 事件 ----


def test_attach_preview_events_pushes_frame_summary(preview):
    """注册监听后，新帧事件与 preview.history 条目同构。"""
    service = preview()
    handler, _manager = make_handler(preview=service)
    out = io.BytesIO()
    assert ipc.attach_preview_events(handler, ipc.LineWriter(out)) is True

    assert service.capture_once() is True

    payloads = _decode_lines(out)
    assert payloads == [
        {"event": "preview.frame", "data": service.history()["frames"][0]}
    ]
    assert list(payloads[0]["data"]) == SUMMARY_FIELDS


def test_attach_preview_events_without_preview():
    """预览服务不可用时返回 False，且不写任何行。"""
    handler, _manager = make_handler(preview=None)
    out = io.BytesIO()

    assert ipc.attach_preview_events(handler, ipc.LineWriter(out)) is False
    assert _decode_lines(out) == []


def test_attach_preview_events_ignores_service_without_listener():
    """预览实现没有 set_frame_listener 时返回 False（旧引擎兼容）。"""

    class _BarePreview:
        def history(self, limit=30):
            return {"total": 0, "capacity": 0, "frames": []}

    handler, _manager = make_handler(preview=_BarePreview())
    out = io.BytesIO()

    assert ipc.attach_preview_events(handler, ipc.LineWriter(out)) is False


def test_attach_preview_events_write_failure_keeps_capture(preview):
    """事件写失败（管道断开）只记日志，采集照常成功。"""
    service = preview()
    handler, _manager = make_handler(preview=service)

    class _BrokenOut:
        def write(self, _data):
            raise OSError("管道已断")

        def flush(self):
            pass

    assert ipc.attach_preview_events(handler, ipc.LineWriter(_BrokenOut())) is True
    assert service.capture_once() is True
    assert service.history()["total"] == 1


def test_run_stdio_pushes_preview_frame_events(preview):
    """stdio 主循环里 preview.capture 会先推事件、再回响应。"""
    service = preview()
    handler, _manager = make_handler(preview=service)
    lines = io.BytesIO(
        b'{"id": 80, "method": "preview.capture", "params": {}}\n'
        b'{"id": 81, "method": "shutdown", "params": {}}\n'
    )
    out = io.BytesIO()

    code = ipc.run_stdio(lines, out, handler, status_interval=None)

    assert code == 0
    payloads = _decode_lines(out)
    assert payloads[0]["event"] == "ready"
    events = [item for item in payloads if item.get("event") == "preview.frame"]
    assert len(events) == 1
    assert events[0]["data"]["trigger"] == "manual"
    responses = {item["id"]: item for item in payloads if "id" in item}
    assert responses[80]["result"]["ok"] is True
    assert responses[80]["result"]["id"] == events[0]["data"]["id"]
    assert responses[81]["ok"] is True
