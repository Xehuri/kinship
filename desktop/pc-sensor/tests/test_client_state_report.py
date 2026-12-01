# -*- coding: utf-8 -*-
"""PC 客户端状态上报（POST /api/clients/state）单元测试。

契约真源：docs/dev/api-sources-status.md「客户端上报内容 → PC（采集引擎）」。
覆盖点：

- ``build_snapshot`` 九源顺序 / 开关 / running / detail / config 映射；
- 预览关闭、预览源不可用、无 preview provider、无 upload 配置的降级；
- 隐私边界：不输出 server_url / token / password / 隐私进程名，也不透传
  引擎配置与 ``last_events``（进程名与窗口标题）；
- ``Uploader.report_client_state`` 的 200 / 401 / 网络错误 / 其它 4xx，
  且不进入事件队列、不影响待发 buffer；
- ``SensorManager`` 60 秒限频、未配置目标/未登录跳过、上报异常不影响采集循环。

全部用例 Linux 可跑，不依赖 Windows API。
"""

import json
import sys
import threading
import time
from urllib.error import HTTPError, URLError

import pytest

from pc_sensor import client_state
from pc_sensor.client_state import PC_SOURCE_CATALOG, build_snapshot
from pc_sensor.manager import CLIENT_STATE_REPORT_INTERVAL, SensorManager
from pc_sensor.uploader import Uploader

AGENT_ID = "pc-agent-01"
AGENT_NAME = "测试电脑"
VERSION = "2.1.0"
PLATFORM = "windows 11"

PREVIEW_SOURCE_IDS = ("screen", "uia", "ocr", "apps", "clipboard", "activity")


# ============================================================
# 测试数据
# ============================================================


def _engine_config(**overrides):
    """引擎配置：故意带上 server_url / token / password 验证绝不外泄。"""
    config = {
        "enabled": True,
        "server_url": "https://secret-host.invalid:8768",
        "backend_token": "token-secret-123",
        "password": "password-secret-123",
        "window_enabled": True,
        "idle_enabled": False,
        "screen_enabled": True,
        "idle_threshold": 300,
        "agent_id": AGENT_ID,
        "agent_name": AGENT_NAME,
    }
    config.update(overrides)
    return config


def _preview_config(**overrides):
    config = {
        "enabled": True,
        "capture_mode": "event",
        "interval_seconds": 60,
        "min_interval_seconds": 3,
        "min_change_ratio": 0.02,
        "max_frames": 20,
        "max_clipboard": 30,
        "ocr_engine": "auto",
        "ocr_trigger_mode": "auto",
        "ocr_min_chars": 0,
        "ocr_min_lines": 7,
        "ocr_force_processes": ["chrome.exe"],
        "upload_enabled": True,
        "upload_images_enabled": False,
        "upload_image_quality": "thumb",
        "sources": {
            "screen": True,
            "uia": False,
            "ocr": True,
            "apps": True,
            "clipboard": False,
            "activity": True,
        },
        "privacy": {"skip_processes": ["KeePassXC.exe", "1Password.exe", "Bitwarden.exe"]},
    }
    config.update(overrides)
    return config


def _preview_status():
    return {
        "ok": True,
        "enabled": True,
        "capture_mode": "event",
        "interval_seconds": 60,
        "min_interval_seconds": 3,
        "max_frames": 20,
        "platform": "win32",
        "privacy": "预览隐私说明",
        "sources": {
            "screen": {"enabled": True, "available": True, "engine": "", "detail": ""},
            "ocr": {
                "enabled": True,
                "available": False,
                "engine": "",
                "detail": "OCR 引擎不可用",
            },
            "uia": {"enabled": False, "available": False, "engine": "", "detail": "已关闭"},
            "apps": {"enabled": True, "available": True, "detail": ""},
            "clipboard": {
                "enabled": False,
                "available": False,
                "detail": "已关闭",
            },
            "activity": {
                "enabled": True,
                "available": False,
                "detail": "输入活跃度不可用",
            },
        },
        "ocr": {
            "selected": "auto",
            "engine": "",
            "available": False,
            "detail": "OCR 引擎不可用",
            "engines": [],
            "trigger": {
                "mode": "auto",
                "min_chars": 0,
                "min_lines": 7,
                "force_processes": ["chrome.exe"],
            },
        },
        "uia": {"selected": "", "available": False, "detail": "UIA 不可用", "last": None},
        "upload": {"enabled": True, "images_enabled": False, "image_quality": "thumb"},
    }


def _snapshot(**overrides):
    params = {
        "config": _engine_config(),
        "status": {"running": True, "auth_error": "", "logged_in": True},
        "preview_status": _preview_status(),
        "preview_config": _preview_config(),
        "agent_id": AGENT_ID,
        "agent_name": AGENT_NAME,
        "version": VERSION,
        "platform": PLATFORM,
    }
    params.update(overrides)
    return build_snapshot(**params)


def _by_id(snapshot):
    return {source["id"]: source for source in snapshot["sources"]}


# ============================================================
# build_snapshot：九源映射
# ============================================================


def test_snapshot_header_and_nine_sources_in_contract_order():
    snapshot = _snapshot()

    assert snapshot["schema"] == 1
    assert snapshot["client_type"] == "pc"
    assert snapshot["client_id"] == AGENT_ID
    assert snapshot["client_name"] == AGENT_NAME
    assert snapshot["app_version"] == VERSION
    assert snapshot["platform"] == PLATFORM
    assert snapshot["reported_at"]

    expected_catalog = [
        ("window", "前台窗口", "基础感知"),
        ("idle", "空闲检测", "基础感知"),
        ("screen_lock", "锁屏状态", "基础感知"),
        ("screen", "屏幕帧", "数据预览"),
        ("uia", "界面结构", "数据预览"),
        ("ocr", "OCR 文本", "数据预览"),
        ("apps", "应用时长", "数据预览"),
        ("clipboard", "剪贴板", "数据预览"),
        ("activity", "输入活跃度", "数据预览"),
    ]
    assert [(s["id"], s["name"], s["group"]) for s in snapshot["sources"]] == expected_catalog
    assert [item[0] for item in PC_SOURCE_CATALOG] == [item[0] for item in expected_catalog]


def test_base_sources_map_config_switches_and_engine_running():
    snapshot = _snapshot()
    sources = _by_id(snapshot)

    # window / screen_lock 开关来自引擎配置；idle 关闭但采集器整体在运行
    assert sources["window"]["enabled"] is True
    assert sources["window"]["running"] is True
    assert sources["idle"]["enabled"] is False
    assert sources["idle"]["running"] is True
    assert sources["screen_lock"]["enabled"] is True
    assert sources["idle"]["config"] == {"idle_threshold": 300}
    assert sources["window"]["config"] == {}
    assert sources["screen_lock"]["config"] == {}


def test_preview_sources_map_status_enabled_available_and_detail():
    snapshot = _snapshot()
    sources = _by_id(snapshot)

    assert sources["screen"]["enabled"] is True
    assert sources["screen"]["running"] is True
    assert sources["ocr"]["enabled"] is True
    assert sources["ocr"]["running"] is False
    assert sources["ocr"]["detail"] == "OCR 引擎不可用"
    assert sources["uia"]["enabled"] is False
    assert sources["uia"]["running"] is False
    assert sources["uia"]["detail"] == "已关闭"
    assert sources["clipboard"]["enabled"] is False
    assert sources["activity"]["enabled"] is True
    assert sources["activity"]["running"] is False
    assert sources["activity"]["detail"] == "输入活跃度不可用"


def test_source_configs_follow_contract():
    snapshot = _snapshot()
    sources = _by_id(snapshot)

    assert sources["screen"]["config"] == {
        "capture_mode": "event",
        "interval_seconds": 60,
        "min_interval_seconds": 3,
        "max_frames": 20,
        "min_change_ratio": 0.02,
    }
    ocr_config = sources["ocr"]["config"]
    assert ocr_config["engine"] == "auto"
    assert ocr_config["available"] is False
    trigger = ocr_config["trigger"]
    assert trigger["mode"] == "auto"
    assert trigger["min_chars"] == 0
    assert trigger["min_lines"] == 7
    assert trigger["force_processes"] == ["chrome.exe"]
    assert sources["uia"]["config"].get("available") is False
    assert sources["clipboard"]["config"] == {"max_clipboard": 30}
    assert sources["apps"]["config"] == {}
    assert sources["activity"]["config"] == {}


def test_settings_and_client_rules():
    snapshot = _snapshot()

    settings = snapshot["settings"]
    assert settings["preview_enabled"] is True
    assert settings["upload_enabled"] is True
    assert settings["upload_images_enabled"] is False
    assert settings["upload_image_quality"] == "thumb"
    assert settings["privacy_skip_processes"] == 3
    assert settings["capture_mode"] == "event"
    assert settings["interval_seconds"] == 60
    assert settings["engine_version"] == VERSION
    assert settings["system_platform"] == PLATFORM

    rules = {rule["key"]: rule for rule in snapshot["rules"]}
    assert set(rules) == {"ocr_trigger_mode", "ocr_min_chars", "ocr_min_lines"}
    assert rules["ocr_trigger_mode"]["value"] == "自动（按条件判断）"
    assert rules["ocr_min_chars"]["value"] == "不按字符数判断"
    assert rules["ocr_min_lines"]["value"] == "7 行"


def test_base_sources_report_auth_error_detail_when_not_running():
    snapshot = _snapshot(
        status={"running": False, "auth_error": "无法连接服务器", "logged_in": False}
    )
    sources = _by_id(snapshot)

    for source_id in ("window", "idle", "screen_lock"):
        assert sources[source_id]["running"] is False
        assert sources[source_id]["detail"] == "无法连接服务器"


# ============================================================
# build_snapshot：降级路径
# ============================================================


def test_preview_switched_off_reports_closed_sources():
    preview_status = _preview_status()
    preview_status["enabled"] = False
    preview_status["upload"] = {
        "enabled": False,
        "images_enabled": False,
        "image_quality": "full",
    }
    for entry in preview_status["sources"].values():
        entry["enabled"] = False
        entry["available"] = False
        entry["detail"] = "已关闭"
    preview_config = _preview_config(
        enabled=False,
        upload_enabled=False,
        upload_images_enabled=False,
        upload_image_quality="full",
        sources={key: False for key in PREVIEW_SOURCE_IDS},
    )

    snapshot = _snapshot(preview_status=preview_status, preview_config=preview_config)
    sources = _by_id(snapshot)

    for source_id in PREVIEW_SOURCE_IDS:
        assert sources[source_id]["enabled"] is False
        assert sources[source_id]["running"] is False
        assert sources[source_id]["detail"] == "已关闭"
    assert snapshot["settings"]["preview_enabled"] is False
    assert snapshot["settings"]["upload_enabled"] is False
    assert snapshot["settings"]["upload_images_enabled"] is False
    assert snapshot["settings"]["upload_image_quality"] == "full"


def test_without_preview_providers_sources_report_unreported():
    snapshot = _snapshot(preview_status=None, preview_config=None)
    sources = _by_id(snapshot)

    for source_id in PREVIEW_SOURCE_IDS:
        assert sources[source_id]["enabled"] is None
        assert sources[source_id]["running"] is None
        assert sources[source_id]["detail"] == "本地数据预览未启动"
        assert sources[source_id]["config"] == {}
    # 降级时设置项仍给安全的默认值，不编造预览运行态
    settings = snapshot["settings"]
    assert "preview_enabled" not in settings
    assert "capture_mode" not in settings
    assert "interval_seconds" not in settings
    assert settings["upload_enabled"] is False
    assert settings["upload_images_enabled"] is False
    assert settings["upload_image_quality"] == "full"
    assert settings["privacy_skip_processes"] == 0
    assert snapshot["rules"] == []


def test_missing_upload_config_falls_back_to_defaults():
    preview_config = _preview_config()
    for key in (
        "upload_enabled",
        "upload_images_enabled",
        "upload_image_quality",
    ):
        preview_config.pop(key)
    preview_config.pop("privacy", None)
    preview_status = _preview_status()
    preview_status.pop("upload", None)

    snapshot = _snapshot(preview_status=preview_status, preview_config=preview_config)
    settings = snapshot["settings"]

    assert settings["upload_enabled"] is False
    assert settings["upload_images_enabled"] is False
    assert settings["upload_image_quality"] == "full"
    assert settings["privacy_skip_processes"] == 0


def test_platform_defaults_from_sys_platform_without_hardcoding_windows():
    snapshot = _snapshot(platform=None)
    if sys.platform.startswith("linux"):
        assert snapshot["platform"] == "linux"
    else:  # pragma: no cover - 仅说明非 Linux 环境也不硬编码 windows
        assert snapshot["platform"] not in ("", "windows")


def test_client_id_falls_back_to_device_name(monkeypatch):
    monkeypatch.setattr(client_state, "_default_device_name", lambda: "我的电脑")

    snapshot = _snapshot(agent_id="", agent_name="")

    assert snapshot["client_id"] == "我的电脑"
    assert snapshot["client_name"] == "我的电脑"


# ============================================================
# build_snapshot：隐私边界
# ============================================================


def test_snapshot_never_leaks_credentials_or_private_process_names():
    status = {
        "running": True,
        "auth_error": "",
        "logged_in": True,
        "queue_size": 0,
        "current_endpoint": "https://secret-host.invalid:8768",
        "last_events": [
            {
                "type": "pc_window",
                "payload": {"process": "SecretProcess.exe", "title": "秘密窗口标题"},
            }
        ],
    }
    snapshot = _snapshot(status=status)
    raw = json.dumps(snapshot, ensure_ascii=False)

    for forbidden in (
        "secret-host.invalid",
        "token-secret-123",
        "password-secret-123",
        "KeePassXC.exe",
        "1Password.exe",
        "Bitwarden.exe",
        "SecretProcess.exe",
        "秘密窗口标题",
    ):
        assert forbidden not in raw


# ============================================================
# Uploader.report_client_state
# ============================================================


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


def _make_uploader(monkeypatch, *, token: str = "tok") -> Uploader:
    """构造 Uploader，绕过 __init__ 里的真实登录网络调用。"""
    monkeypatch.setattr(Uploader, "_login", lambda self: True)
    uploader = Uploader("https://example.invalid", "", "", "agent")
    uploader._token = token
    uploader._token_expiry = time.monotonic() + 3600
    return uploader


def test_report_client_state_200_posts_contract_body(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=None, context=None):
        captured["req"] = req
        return _FakeResponse(200, {"status": "ok"})

    monkeypatch.setattr("pc_sensor.uploader.urlopen", fake_urlopen)
    uploader = _make_uploader(monkeypatch)
    uploader.enqueue({"type": "pc_window", "payload": {}})
    assert uploader.buffer_size == 1

    snapshot = _snapshot()
    assert uploader.report_client_state(snapshot) is True

    request = captured["req"]
    assert request.full_url == "https://example.invalid/api/clients/state"
    assert request.get_header("Authorization") == "Bearer tok"
    assert request.get_header("Content-type") == "application/json"
    body = json.loads(request.data.decode("utf-8"))
    assert body["schema"] == 1
    assert body["client_type"] == "pc"
    assert len(body["sources"]) == 9
    # 状态上报不进入事件队列、不影响待发 buffer
    assert uploader.buffer_size == 1


def test_report_client_state_401_invalidates_token(monkeypatch):
    def failing_urlopen(req, timeout=None, context=None):
        raise HTTPError(req.full_url, 401, "Unauthorized", None, None)

    monkeypatch.setattr("pc_sensor.uploader.urlopen", failing_urlopen)
    uploader = _make_uploader(monkeypatch)
    uploader._auth_token = "static-token"
    uploader.enqueue({"type": "pc_window"})

    assert uploader.report_client_state(_snapshot()) is False
    assert uploader._token is None
    assert uploader.has_token is False
    assert uploader._auth_token_rejected is True
    assert uploader.buffer_size == 1


def test_report_client_state_network_error_is_recoverable(monkeypatch):
    def failing_urlopen(req, timeout=None, context=None):
        raise URLError("offline")

    monkeypatch.setattr("pc_sensor.uploader.urlopen", failing_urlopen)
    uploader = _make_uploader(monkeypatch)
    uploader.enqueue({"type": "pc_window"})

    assert uploader.report_client_state(_snapshot()) is False
    # 网络失败不清 token、不动 buffer，下轮可重试
    assert uploader.has_token is True
    assert uploader.buffer_size == 1


def test_report_client_state_other_4xx_is_not_poison(monkeypatch):
    def failing_urlopen(req, timeout=None, context=None):
        raise HTTPError(req.full_url, 400, "Bad Request", None, None)

    monkeypatch.setattr("pc_sensor.uploader.urlopen", failing_urlopen)
    uploader = _make_uploader(monkeypatch)

    assert uploader.report_client_state(_snapshot()) is True
    assert uploader.has_token is True


def test_report_client_state_skips_without_destination_or_token(monkeypatch):
    def unexpected_urlopen(req, timeout=None, context=None):  # pragma: no cover
        raise AssertionError("未配置目标/无 token 时不应发起网络请求")

    monkeypatch.setattr("pc_sensor.uploader.urlopen", unexpected_urlopen)
    no_destination = _make_uploader(monkeypatch)
    no_destination.server_url = ""
    no_destination.transport = None
    assert no_destination.report_client_state(_snapshot()) is False

    monkeypatch.setattr(Uploader, "_login", lambda self: False)
    uploader = _make_uploader(monkeypatch)
    uploader._token = None
    uploader._token_expiry = 0
    assert uploader.report_client_state(_snapshot()) is False


# ============================================================
# SensorManager：60 秒限频 / 跳过 / 异常隔离
# ============================================================


class _FakeClientStateUploader:
    """记录客户端状态快照的假上报器（结构对齐 Uploader 的读取字段）。"""

    def __init__(self, *, accepted: bool = True, raise_error: bool = False):
        self.has_token = True
        self.destination_configured = True
        self.buffer_size = 0
        self.auth_error = ""
        self.current_endpoint = ""
        self.accepted = accepted
        self.raise_error = raise_error
        self.calls: list[dict] = []
        self.flush_count = 0

    def flush(self) -> None:
        self.flush_count += 1

    def force_relogin(self) -> bool:
        return True

    def enqueue(self, data) -> None:
        pass

    def report_client_state(self, snapshot: dict) -> bool:
        self.calls.append(snapshot)
        if self.raise_error:
            raise RuntimeError("report boom")
        return self.accepted


def _make_manager(tmp_path, **fake_kwargs):
    """最小配置的 SensorManager（无上报目标，不会发起网络请求）。"""
    config_path = tmp_path / "pc_sensor_config.json"
    config_path.write_text(
        json.dumps(
            {
                "enabled": True,
                "server_url": "",
                "window_enabled": False,
                "idle_enabled": False,
                "screen_enabled": False,
                "agent_id": AGENT_ID,
                "agent_name": AGENT_NAME,
            }
        ),
        encoding="utf-8",
    )
    manager = SensorManager(config_path=str(config_path), version=VERSION)
    uploader = _FakeClientStateUploader(**fake_kwargs)
    manager.uploader = uploader
    manager._running = True
    manager.set_preview_status_provider(_preview_status)
    manager.set_preview_config_provider(_preview_config)
    return manager, uploader


def test_manager_reports_at_most_once_per_60_seconds(tmp_path):
    manager, uploader = _make_manager(tmp_path)

    assert manager._maybe_report_client_state(100.0) is True
    assert len(uploader.calls) == 1
    assert manager._maybe_report_client_state(100.0 + 30.0) is False
    assert manager._maybe_report_client_state(100.0 + 59.9) is False
    assert len(uploader.calls) == 1
    assert manager._maybe_report_client_state(100.0 + 60.0) is True
    assert len(uploader.calls) == 2

    snapshot = uploader.calls[0]
    assert snapshot["client_id"] == AGENT_ID
    assert snapshot["app_version"] == VERSION
    assert len(snapshot["sources"]) == 9
    assert snapshot["settings"]["privacy_skip_processes"] == 3


def test_manager_skips_report_without_destination_or_token(tmp_path):
    manager, uploader = _make_manager(tmp_path)
    uploader.destination_configured = False

    assert manager._maybe_report_client_state(0.0) is False
    assert uploader.calls == []
    # 跳过时不推进计时，配置好之后下一轮立即上报
    assert manager._last_client_state_report is None

    uploader.destination_configured = True
    uploader.has_token = False
    assert manager._maybe_report_client_state(0.0) is False
    assert uploader.calls == []
    assert manager._last_client_state_report is None


def test_manager_report_failure_retries_next_cycle_only(tmp_path):
    manager, uploader = _make_manager(tmp_path, accepted=False)

    assert manager._maybe_report_client_state(0.0) is False
    assert len(uploader.calls) == 1
    # 可恢复失败在 60 秒内不重复轰炸，下个周期再试
    assert manager._maybe_report_client_state(30.0) is False
    assert len(uploader.calls) == 1
    assert manager._maybe_report_client_state(60.0) is False
    assert len(uploader.calls) == 2


def test_manager_report_exception_does_not_escape(tmp_path):
    manager, uploader = _make_manager(tmp_path, raise_error=True)

    assert manager._maybe_report_client_state(0.0) is False
    assert len(uploader.calls) == 1
    # 异常被吞掉，计时照常推进
    assert manager._maybe_report_client_state(30.0) is False
    assert len(uploader.calls) == 1


def test_manager_loop_survives_report_exception(tmp_path):
    manager, uploader = _make_manager(tmp_path, raise_error=True)
    thread = threading.Thread(target=manager._run_loop, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not uploader.calls:
            time.sleep(0.02)
        assert thread.is_alive()
        assert len(uploader.calls) >= 1
    finally:
        manager._running = False
        thread.join(timeout=5.0)
    assert not thread.is_alive()


def test_report_interval_constant_is_sixty_seconds():
    assert CLIENT_STATE_REPORT_INTERVAL == 60.0


# ============================================================
# 组合根 pc_sensor_app：注入预览提供方与引擎版本
# ============================================================


def test_app_binds_preview_providers_and_degrades_without_service(monkeypatch):
    import pc_sensor_app

    class _FakeManager:
        def __init__(self):
            self.status_provider = None
            self.config_provider = None

        def set_preview_status_provider(self, provider):
            self.status_provider = provider

        def set_preview_config_provider(self, provider):
            self.config_provider = provider

    manager = _FakeManager()
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", manager)
    monkeypatch.setattr(pc_sensor_app, "_preview_service", None)
    pc_sensor_app._bind_preview_state_providers()

    assert manager.status_provider is pc_sensor_app._preview_status_snapshot
    assert manager.config_provider is pc_sensor_app._preview_config_snapshot
    # 预览服务尚未创建时两个提供方都返回 None（快照降级为未上报）
    assert manager.status_provider() is None
    assert manager.config_provider() is None

    class _FakeService:
        def status(self):
            return {"ok": True, "sources": {}}

        @property
        def config(self):
            return {"enabled": True}

    monkeypatch.setattr(pc_sensor_app, "_preview_service", _FakeService())
    assert manager.status_provider() == {"ok": True, "sources": {}}
    assert manager.config_provider() == {"enabled": True}


def test_app_get_manager_passes_engine_version(monkeypatch):
    import pc_sensor_app

    captured = {}

    class _FakeSensorManager:
        def __init__(self, config_path, version=""):
            captured["config_path"] = config_path
            captured["version"] = version

    monkeypatch.setattr(pc_sensor_app, "SensorManager", _FakeSensorManager)
    monkeypatch.setattr(pc_sensor_app, "_pc_sensor_manager", None)

    manager = pc_sensor_app.get_manager()

    assert isinstance(manager, _FakeSensorManager)
    assert captured["version"] == pc_sensor_app.VERSION
    assert captured["config_path"] == pc_sensor_app.PC_SENSOR_CONFIG_PATH
