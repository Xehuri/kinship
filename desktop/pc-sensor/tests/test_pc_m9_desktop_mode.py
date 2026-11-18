# -*- coding: utf-8 -*-
"""PC-M9：stdio 引擎形态（进程参数、数据目录、导入安全、退出契约）。"""

import json
import os
import queue
import subprocess
import sys
import threading
import time

import pytest

import pc_sensor_app
from pc_sensor import idle_tracker, window_tracker

PC_SENSOR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _subprocess_env(tmp_path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("DISPLAY", None)
    env.pop("PC_SENSOR_CONFIG_PATH", None)
    env["PC_SENSOR_DATA_DIR"] = str(tmp_path / "data")
    env["PYTHONPATH"] = PC_SENSOR_DIR + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _start_reader(stream):
    """把子进程的 stdout 逐行收集到队列（避免 readline 阻塞测试）。"""
    lines: "queue.Queue[str]" = queue.Queue()

    def _run() -> None:
        for raw in iter(stream.readline, b""):
            lines.put(raw.decode("utf-8", "replace").strip())

    threading.Thread(target=_run, daemon=True).start()
    return lines


def _next_json(lines, timeout: float = 15.0) -> dict:
    """读取下一条 JSON 输出；非 JSON 行忽略。"""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError("等待引擎输出超时")
        try:
            raw = lines.get(timeout=remaining)
        except queue.Empty:
            raise AssertionError("等待引擎输出超时") from None
        try:
            return json.loads(raw)
        except ValueError:
            continue


def _await_response(lines, request_id: int, timeout: float = 15.0) -> dict:
    """跳过中间的事件，直到收到指定 id 的响应。"""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"等待 id={request_id} 的响应超时")
        payload = _next_json(lines, timeout=remaining)
        if payload.get("id") == request_id:
            return payload


# ============ 参数与数据目录 ============


def test_parse_arg_value_supports_space_form():
    argv = ["--silent", "--data-dir", "/tmp/pc-data"]
    assert pc_sensor_app.parse_arg_value(argv, "--data-dir") == "/tmp/pc-data"


def test_parse_arg_value_supports_equals_form():
    argv = ["--data-dir=/tmp/pc-data"]
    assert pc_sensor_app.parse_arg_value(argv, "--data-dir") == "/tmp/pc-data"


def test_parse_arg_value_returns_none_when_missing():
    assert pc_sensor_app.parse_arg_value(["--silent"], "--data-dir") is None
    assert pc_sensor_app.parse_arg_value(["--data-dir"], "--data-dir") is None


def test_data_dir_cli_wins_over_env(tmp_path):
    cli_dir = tmp_path / "cli"
    env_dir = tmp_path / "env"
    resolved = pc_sensor_app.resolve_data_dir(
        ["--data-dir", str(cli_dir)],
        {"PC_SENSOR_DATA_DIR": str(env_dir)},
    )
    assert resolved == os.path.abspath(str(cli_dir))


def test_data_dir_env_wins_over_default(tmp_path):
    env_dir = tmp_path / "env"
    resolved = pc_sensor_app.resolve_data_dir(
        [],
        {"PC_SENSOR_DATA_DIR": str(env_dir)},
    )
    assert resolved == os.path.abspath(str(env_dir))


def test_data_dir_defaults_to_app_dir():
    assert pc_sensor_app.resolve_data_dir([], {}) == pc_sensor_app.APP_DIR


def test_parse_parent_pid_ignores_invalid_values():
    assert pc_sensor_app.parse_parent_pid(["--parent-pid", "1234"]) == 1234
    assert pc_sensor_app.parse_parent_pid(["--parent-pid=0"]) == 0
    assert pc_sensor_app.parse_parent_pid(["--parent-pid", "-5"]) == 0
    assert pc_sensor_app.parse_parent_pid(["--parent-pid", "abc"]) == 0


# ============ 导入平台安全 ============


def test_import_does_not_pull_http_or_tray_modules(tmp_path):
    """引擎不得再导入 FastAPI / uvicorn / pystray（HTTP 与托盘均已退役）。"""
    env = _subprocess_env(tmp_path)
    code = (
        "import sys;"
        "import pc_sensor_app;"
        "print(' '.join(name for name in ('fastapi', 'uvicorn', 'pystray') if name in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PC_SENSOR_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_import_succeeds_without_http_or_tray_installed(tmp_path):
    env = _subprocess_env(tmp_path)
    code = (
        "import sys;"
        "sys.modules['fastapi'] = None;"
        "sys.modules['uvicorn'] = None;"
        "sys.modules['pystray'] = None;"
        "import pc_sensor_app;"
        "print(pc_sensor_app.VERSION)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PC_SENSOR_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == pc_sensor_app.VERSION


@pytest.mark.skipif(sys.platform == "win32", reason="仅验证非 Windows 平台守卫")
def test_platform_trackers_are_safe_on_non_windows():
    assert window_tracker.get_foreground_window() is None
    assert idle_tracker.get_idle_seconds() == 0.0
    assert idle_tracker.is_screen_locked() is False


# ============ 进程形态 ============


def test_non_stdio_start_reports_retired(tmp_path):
    """不带 --stdio 启动时写日志 + stderr 提示，退出码 2。"""
    env = _subprocess_env(tmp_path)
    result = subprocess.run(
        [sys.executable, os.path.join(PC_SENSOR_DIR, "pc_sensor_app.py")],
        cwd=PC_SENSOR_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 2
    assert "独立采集端已退役" in result.stderr
    assert "请使用桌面端" in result.stderr


def test_stdio_mode_answers_ready_and_shutdown(tmp_path):
    """真实子进程：ready -> ping -> shutdown，退出码 0。"""
    data_dir = tmp_path / "data"
    env = _subprocess_env(tmp_path)
    proc = subprocess.Popen(
        [
            sys.executable,
            os.path.join(PC_SENSOR_DIR, "pc_sensor_app.py"),
            "--stdio",
            "--data-dir",
            str(data_dir),
            "--parent-pid",
            str(os.getpid()),
            "--silent",
            "--no-tray",
        ],
        cwd=PC_SENSOR_DIR,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        lines = _start_reader(proc.stdout)
        ready = _next_json(lines)
        assert ready["event"] == "ready"
        assert ready["data"]["version"] == pc_sensor_app.VERSION
        assert ready["data"]["pid"] == proc.pid
        assert ready["data"]["platform"] == sys.platform

        proc.stdin.write(b'{"id": 1, "method": "ping", "params": {}}\n')
        proc.stdin.flush()
        response = _await_response(lines, 1)
        assert response["ok"] is True
        assert response["result"]["dataDir"] == str(data_dir)
        assert response["result"]["version"] == pc_sensor_app.VERSION

        proc.stdin.write(b'{"id": 2, "method": "shutdown", "params": {}}\n')
        proc.stdin.flush()
        shutdown = _await_response(lines, 2)
        assert shutdown["ok"] is True
        assert shutdown["result"] == {"success": True}
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
