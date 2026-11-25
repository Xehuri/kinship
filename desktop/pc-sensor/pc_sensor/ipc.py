# -*- coding: utf-8 -*-
"""桌面端与采集引擎之间的 stdio JSON-RPC 服务端。

传输约定（契约 v1，本机不再监听任何端口）：
- 子进程 stdin/stdout，UTF-8，每行一条 JSON；
- 请求：``{"id": 1, "method": "status.get", "params": {}}``；
- 响应：``{"id": 1, "ok": true, "result": {...}}``
        ``{"id": 1, "ok": false, "error": {"code": ..., "message": ...}}``；
- 事件：``{"event": "ready", "data": {...}}`` / ``{"event": "status", "data": {...}}``
        / ``{"event": "preview.frame", "data": {...}}``；
- stdin EOF 表示父进程已退出，本模块负责优雅收尾。

设计要点：
- :class:`RpcHandler` 只做「方法表 + 参数校验 + 结果组装」，外部依赖
  （manager / preview / instance_id）全部通过 :class:`EngineContext` 注入，
  因此可以脱离真实采集器做单元测试；
- :func:`run_stdio` 负责行读写、状态事件推送与退出编排；
- 任何内部异常都转成 ``error.code="internal"`` 的响应，绝不让引擎进程退出。
"""

from __future__ import annotations

import base64
import copy
import json
import logging
import os
import queue
import sys
import threading
import time
from collections import deque
from typing import Any, Callable

from . import pairing
from .transport import CandidateError

logger = logging.getLogger("pc_sensor.ipc")

# 单行上限 16 MiB（含 base64 帧图），超过即忽略该行
MAX_LINE_BYTES = 16 * 1024 * 1024
# status 事件的周期（秒）与轮询粒度；状态变化时不等周期立即推送
STATUS_INTERVAL_SECONDS = 2.0
STATUS_POLL_SECONDS = 0.5
# 日志尾部读取默认 / 上限行数
LOG_TAIL_DEFAULT = 300
LOG_TAIL_MAX = 5000
# 预览方法默认条数
FRAMES_LIMIT_DEFAULT = 12
APPS_LIMIT_DEFAULT = 50
CLIPBOARD_LIMIT_DEFAULT = 20
ACTIVITY_MINUTES_DEFAULT = 30
# 手动 UIA 测试返回的节点条数上限
UIA_TEST_NODES_MAX = 200
# 预览历史（preview.history）与窗口枚举（preview.windows）的默认 / 上限条数
HISTORY_LIMIT_DEFAULT = 30
HISTORY_LIMIT_MAX = 60
WINDOWS_LIMIT_DEFAULT = 20
WINDOWS_LIMIT_MAX = 50

# 契约 §1 冻结的错误码
ERROR_UNKNOWN_METHOD = "unknown_method"
ERROR_INVALID_PARAMS = "invalid_params"
ERROR_INTERNAL = "internal"

# 行读取线程投递到主循环的哨兵
_EOF_MARKER = object()
_OVERSIZE_MARKER = object()
# JSON 解析失败的哨兵（合法 JSON ``null`` 与失败要区分开）
_PARSE_FAILED = object()


class RpcError(Exception):
    """带协议错误码的请求错误；message 为可直接展示的中文原因。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ============================================================
# 参数校验（非法参数一律转 invalid_params）
# ============================================================


def _invalid(message: str) -> RpcError:
    """构造 invalid_params 错误。"""
    return RpcError(ERROR_INVALID_PARAMS, message)


def _require_mapping(params: dict[str, Any], key: str) -> dict[str, Any]:
    """取必填的对象参数。"""
    value = params.get(key)
    if not isinstance(value, dict):
        raise _invalid(f"参数 {key} 必须是对象")
    return value


def _optional_text(params: dict[str, Any], key: str) -> str:
    """取可选字符串参数；缺省返回空串，类型错误抛 invalid_params。"""
    value = params.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _invalid(f"参数 {key} 必须是字符串")
    return value.strip()


def _require_text(params: dict[str, Any], key: str) -> str:
    """取必填非空字符串参数。"""
    value = _optional_text(params, key)
    if not value:
        raise _invalid(f"缺少参数 {key}")
    return value


def _optional_int(
    params: dict[str, Any],
    key: str,
    default: int,
    minimum: int = 1,
    maximum: int | None = None,
) -> int:
    """取可选整数参数（超范围夹紧，类型非法抛 invalid_params）。"""
    value = params.get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        raise _invalid(f"参数 {key} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise _invalid(f"参数 {key} 必须是整数") from None
    number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def read_log_tail(path: str, limit: int) -> list[str]:
    """读取文本文件末尾 limit 行；内存占用与 limit 成正比，失败返回空列表。"""
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return [line.rstrip("\r\n") for line in deque(f, maxlen=max(1, limit))]
    except Exception as e:  # noqa: BLE001 - 读日志失败不影响引擎
        logger.warning("读取日志失败: %s", e)
        return []


# ============================================================
# 运行环境（依赖注入，便于单测）
# ============================================================


class EngineContext:
    """分发器所需的运行环境。

    Args:
        version: 引擎版本号（ready 事件 / ping / status 使用）。
        data_dir: 数据目录（日志与配置文件所在）。
        log_path: 日志文件路径（logs.tail 使用）。
        manager_getter: 返回采集管理器单例的函数。
        preview_getter: 返回本地数据预览服务单例的函数，不可用时抛异常。
        instance_id_getter: 返回桌面端写入的实例标识的函数，可缺省。
        platform: 平台标识，缺省用 sys.platform。
        pid: 进程号，缺省用当前进程。
    """

    def __init__(
        self,
        *,
        version: str,
        data_dir: str,
        log_path: str,
        manager_getter: Callable[[], Any],
        preview_getter: Callable[[], Any],
        instance_id_getter: Callable[[], str] | None = None,
        platform: str | None = None,
        pid: int | None = None,
    ) -> None:
        self.version = version
        self.data_dir = data_dir
        self.log_path = log_path
        self.manager_getter = manager_getter
        self.preview_getter = preview_getter
        self.instance_id_getter = instance_id_getter or (lambda: "")
        self.platform = sys.platform if platform is None else platform
        self.pid = os.getpid() if pid is None else pid


# ============================================================
# 方法分发
# ============================================================


class RpcHandler:
    """JSON-RPC 方法表与分发。

    :meth:`dispatch` 永不向调用方抛异常：未知方法返回 ``unknown_method``，
    参数问题返回 ``invalid_params``，其余异常返回 ``internal``（同时记日志）。
    """

    def __init__(
        self,
        context: EngineContext,
        shutdown_event: threading.Event | None = None,
    ) -> None:
        self.context = context
        self.shutdown_event = shutdown_event or threading.Event()
        self._handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "ping": self._ping,
            "status.get": self._status_get,
            "config.get": self._config_get,
            "config.set": self._config_set,
            "sensor.start": self._sensor_start,
            "sensor.stop": self._sensor_stop,
            "sensor.restart": self._sensor_restart,
            "sensor.test_login": self._sensor_test_login,
            "auth.token": self._auth_token,
            "logs.tail": self._logs_tail,
            "pair.enroll": self._pair_enroll,
            "preview.status": self._preview_status,
            "preview.config.set": self._preview_config_set,
            "preview.frames": self._preview_frames,
            "preview.history": self._preview_history,
            "preview.frame": self._preview_frame,
            "preview.frame_image": self._preview_frame_image,
            "preview.capture": self._preview_capture,
            "preview.windows": self._preview_windows,
            "preview.apps": self._preview_apps,
            "preview.clipboard": self._preview_clipboard,
            "preview.activity": self._preview_activity,
            "preview.uia.test": self._preview_uia_test,
            "shutdown": self._shutdown,
        }

    # ---- 事件载荷 ----

    def ready_event(self) -> dict[str, Any]:
        """启动就绪事件（契约 §1：版本 / 进程号 / 平台）。"""
        return {
            "event": "ready",
            "data": {
                "version": self.context.version,
                "pid": self.context.pid,
                "platform": self.context.platform,
            },
        }

    def status_event(self) -> dict[str, Any]:
        """状态推送事件（data 与 status.get 的 result 同构）。"""
        return {"event": "status", "data": self.status_snapshot()}

    def status_snapshot(self) -> dict[str, Any]:
        """生成状态快照；供 status 事件与 status.get 共用。"""
        return self._status_get({})

    # ---- 分发 ----

    def dispatch(self, payload: Any) -> dict[str, Any] | None:
        """处理一条请求，返回响应 dict；通知（无 id）返回 None。"""
        if not isinstance(payload, dict):
            logger.warning("忽略非对象请求: %s", type(payload).__name__)
            return None

        has_id = "id" in payload
        request_id = payload.get("id")
        method = payload.get("method")
        if not isinstance(method, str) or not method.strip():
            logger.warning("请求缺少 method 字段，已忽略")
            return self._respond(request_id, has_id, error=self._error_payload(
                ERROR_INVALID_PARAMS, "缺少 method 字段"
            ))

        params = payload.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._respond(request_id, has_id, error=self._error_payload(
                ERROR_INVALID_PARAMS, "params 必须是对象"
            ))

        handler = self._handlers.get(method.strip())
        if handler is None:
            logger.info("收到未实现的方法: %s", method)
            return self._respond(request_id, has_id, error=self._error_payload(
                ERROR_UNKNOWN_METHOD, f"未实现的方法: {method}"
            ))

        try:
            result = handler(params)
        except RpcError as e:
            logger.info("方法 %s 参数错误: %s", method, e.message)
            return self._respond(
                request_id, has_id, error=self._error_payload(e.code, e.message)
            )
        except Exception as e:  # noqa: BLE001 - 内部异常不得让进程退出
            logger.exception("处理方法 %s 时发生内部异常: %s", method, e)
            return self._respond(request_id, has_id, error=self._error_payload(
                ERROR_INTERNAL, f"内部错误: {e}"
            ))
        return self._respond(request_id, has_id, result=result)

    @staticmethod
    def _error_payload(code: str, message: str) -> dict[str, str]:
        """构造契约 §1 的 error 对象。"""
        return {"code": code, "message": message}

    @staticmethod
    def _respond(
        request_id: Any,
        has_id: bool,
        *,
        result: Any = None,
        error: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """组装响应；无 id 的通知不写响应。"""
        if not has_id:
            return None
        if error is not None:
            return {"id": request_id, "ok": False, "error": error}
        return {"id": request_id, "ok": True, "result": result}

    # ---- 依赖读取 ----

    def _manager(self) -> Any:
        """取采集管理器；不可用时按内部错误处理。"""
        manager = self.context.manager_getter()
        if manager is None:
            raise RpcError(ERROR_INTERNAL, "采集管理器不可用")
        return manager

    def _preview(self) -> Any:
        """取本地数据预览服务；不可用时按内部错误处理。"""
        service = self.context.preview_getter()
        if service is None:
            raise RpcError(ERROR_INTERNAL, "本地数据预览服务不可用")
        return service

    def _instance_id(self) -> str:
        """读取实例标识；失败只告警并返回空串。"""
        try:
            return str(self.context.instance_id_getter() or "")
        except Exception as e:  # noqa: BLE001 - 实例标识读取失败不影响主流程
            logger.warning("读取 instance_id 失败: %s", e)
            return ""

    # ---- 基础方法 ----

    def _ping(self, _params: dict[str, Any]) -> dict[str, Any]:
        """连通性探测（字段名见契约 §2，此处为 camelCase）。"""
        return {
            "version": self.context.version,
            "pid": self.context.pid,
            "platform": self.context.platform,
            "dataDir": self.context.data_dir,
            "instanceId": self._instance_id(),
        }

    def _status_get(self, _params: dict[str, Any]) -> dict[str, Any]:
        """采集状态（与旧 /pc-sensor/status 同构，另补进程与目录信息）。"""
        status = dict(self._manager().get_status() or {})
        status.update(
            {
                "pid": self.context.pid,
                "data_dir": self.context.data_dir,
                "instance_id": self._instance_id(),
                "version": self.context.version,
            }
        )
        return status

    def _config_get(self, _params: dict[str, Any]) -> dict[str, Any]:
        """采集配置（manager 已做脱敏）。"""
        return dict(self._manager().config or {})

    def _config_set(self, params: dict[str, Any]) -> dict[str, Any]:
        """更新采集配置，并按需启停采集器。"""
        patch = _require_mapping(params, "patch")
        manager = self._manager()
        old_enabled = bool((manager.config or {}).get("enabled", False))
        try:
            new_config = manager.update_config(patch)
        except CandidateError as e:
            raise _invalid(str(e)) from None

        new_enabled = bool((new_config or {}).get("enabled", False))
        if old_enabled != new_enabled:
            if new_enabled:
                manager.start()
            else:
                manager.stop()
        elif new_enabled and not manager.running:
            manager.start()
        return {"success": True, "config": new_config}

    # ---- 采集器控制 ----

    def _sensor_start(self, _params: dict[str, Any]) -> dict[str, Any]:
        """启动采集器。"""
        manager = self._manager()
        manager.start()
        return {"running": bool(manager.running)}

    def _sensor_stop(self, _params: dict[str, Any]) -> dict[str, Any]:
        """停止采集器。"""
        manager = self._manager()
        manager.stop()
        return {"running": bool(manager.running)}

    def _sensor_restart(self, _params: dict[str, Any]) -> dict[str, Any]:
        """重启采集器（停 -> 等 0.2s -> 启）。"""
        manager = self._manager()
        manager.stop()
        time.sleep(0.2)
        manager.start()
        return {"running": bool(manager.running)}

    def _sensor_test_login(self, _params: dict[str, Any]) -> dict[str, Any]:
        """重新测试后端登录；不改变采集状态，不回显密码或 Token。"""
        manager = self._manager()
        uploader = getattr(manager, "uploader", None)
        try:
            success = bool(uploader.force_relogin()) if uploader is not None else False
        except Exception as e:  # noqa: BLE001 - 测试登录绝不抛给桌面端
            logger.warning("测试登录异常: %s", e)
            success = False

        logged_in = bool(getattr(uploader, "has_token", False))
        auth_error = str(getattr(uploader, "auth_error", "") or "")
        if success and logged_in:
            message = "登录成功"
        elif auth_error:
            message = auth_error
        else:
            message = "登录失败，请检查账号密码与服务器地址"
        return {
            "success": success and logged_in,
            "logged_in": logged_in,
            "auth_error": auth_error,
            "message": message,
        }

    def _auth_token(self, _params: dict[str, Any]) -> dict[str, Any]:
        """返回后端 Bearer Token 快照（不写日志、不落盘）。"""
        uploader = getattr(self._manager(), "uploader", None)
        if uploader is None:
            raise RpcError(ERROR_INTERNAL, "上传器不可用")
        snapshot = uploader.auth_token_snapshot()
        return dict(snapshot) if isinstance(snapshot, dict) else {"token": "", "expires_in": 0}

    def _logs_tail(self, params: dict[str, Any]) -> dict[str, Any]:
        """读取运行日志尾部（桌面端也可直接读文件）。"""
        limit = _optional_int(params, "lines", LOG_TAIL_DEFAULT, 1, LOG_TAIL_MAX)
        return {
            "ok": True,
            "path": self.context.log_path,
            "lines": read_log_tail(self.context.log_path, limit),
        }

    def _pair_enroll(self, params: dict[str, Any]) -> dict[str, Any]:
        """用配对码换取设备 Token，并写回上报配置（脱敏后返回）。"""
        pairing_code = _require_text(params, "pairing_code")
        server_url = _optional_text(params, "server_url")
        manager = self._manager()
        config = dict(manager.config or {})
        target_url = server_url or str(config.get("server_url") or "").strip()

        try:
            result = pairing.enroll(
                server_url=target_url,
                pairing_code=pairing_code,
                device_id=str(config.get("agent_id") or "default-agent"),
                device_name=str(config.get("agent_name") or ""),
                platform=pairing.detect_platform(),
                ssl_verify=bool(config.get("ssl_verify", True)),
                ssl_ca_file=str(config.get("ssl_ca_file") or ""),
            )
        except pairing.PairingError as e:
            raise _invalid(str(e)) from None

        updates: dict[str, Any] = {
            "server_url": target_url,
            "backend_token": str(result.get("device_token") or ""),
            "endpoint_candidates": pairing.candidates_from_endpoints(
                result.get("endpoints")
            ),
        }
        try:
            new_config = manager.update_config(updates, encrypt_backend_token=True)
        except CandidateError as e:
            raise _invalid(str(e)) from None

        logger.info("设备配对完成，上报配置已更新")
        return {"success": True, "config": new_config}

    # ---- 本地数据预览（可选上传，默认关闭） ----

    def _preview_status(self, _params: dict[str, Any]) -> dict[str, Any]:
        """预览状态（契约 §3.1）。"""
        return self._preview().status()

    def _preview_config_set(self, params: dict[str, Any]) -> dict[str, Any]:
        """更新预览配置并同步启停调度循环。"""
        patch = _require_mapping(params, "patch")
        service = self._preview()
        config_snapshot = service.update_config(patch)
        if (config_snapshot or {}).get("enabled"):
            service.start()
        else:
            service.stop()
        return {"success": True, "status": service.status()}

    def _preview_frames(self, params: dict[str, Any]) -> dict[str, Any]:
        """最近的预览帧（契约 §3.2）。"""
        limit = _optional_int(params, "limit", FRAMES_LIMIT_DEFAULT, 1)
        return self._preview().frames(limit)

    def _preview_history(self, params: dict[str, Any]) -> dict[str, Any]:
        """采集历史的轻量摘要（契约 §1.1，新 -> 旧）。"""
        limit = _optional_int(
            params, "limit", HISTORY_LIMIT_DEFAULT, 1, HISTORY_LIMIT_MAX
        )
        return self._preview().history(limit)

    def _preview_frame(self, params: dict[str, Any]) -> dict[str, Any]:
        """单帧完整记录（契约 §1.2）；不存在或已淘汰按 invalid_params 返回。"""
        frame_id = _require_text(params, "id")
        record = self._preview().frame(frame_id)
        if not isinstance(record, dict):
            raise RpcError(ERROR_INVALID_PARAMS, "预览帧不存在或已被淘汰")
        return record

    def _preview_capture(self, _params: dict[str, Any]) -> dict[str, Any]:
        """立即采集一帧（契约 §1.3，trigger 固定 manual）。"""
        return self._preview().capture_now()

    def _preview_windows(self, params: dict[str, Any]) -> dict[str, Any]:
        """可见且有标题的顶层窗口（契约 §1.4）。"""
        limit = _optional_int(
            params, "limit", WINDOWS_LIMIT_DEFAULT, 1, WINDOWS_LIMIT_MAX
        )
        return self._preview().windows(limit)

    def _preview_frame_image(self, params: dict[str, Any]) -> dict[str, Any]:
        """预览帧全图（base64 JPEG）；帧不存在按 invalid_params 返回。"""
        frame_id = _require_text(params, "id")
        jpeg = self._preview().frame_image(frame_id)
        if not jpeg:
            raise RpcError(ERROR_INVALID_PARAMS, "预览帧不存在或已被淘汰")
        return {
            "id": frame_id,
            "mime": "image/jpeg",
            "base64": base64.b64encode(bytes(jpeg)).decode("ascii"),
        }

    def _preview_apps(self, params: dict[str, Any]) -> dict[str, Any]:
        """前台应用时间线（契约 §3.3）。"""
        limit = _optional_int(params, "limit", APPS_LIMIT_DEFAULT, 1)
        return self._preview().apps(limit)

    def _preview_clipboard(self, params: dict[str, Any]) -> dict[str, Any]:
        """剪贴板记录（契约 §3.4）。"""
        limit = _optional_int(params, "limit", CLIPBOARD_LIMIT_DEFAULT, 1)
        return self._preview().clipboard(limit)

    def _preview_activity(self, params: dict[str, Any]) -> dict[str, Any]:
        """输入活跃度分钟桶（契约 §3.5）。"""
        minutes = _optional_int(params, "minutes", ACTIVITY_MINUTES_DEFAULT, 1)
        return self._preview().activity(minutes)

    def _preview_uia_test(self, params: dict[str, Any]) -> dict[str, Any]:
        """手动读一次可访问性树（界面「测试读取 UIA」按钮，契约 §4）。"""
        hwnd = _optional_int(params, "hwnd", 0, 0)
        max_elements = _optional_int(params, "max_elements", 0, 0, UIA_TEST_NODES_MAX)
        return self._preview().uia_test(hwnd, max_elements)

    # ---- 退出 ----

    def _shutdown(self, _params: dict[str, Any]) -> dict[str, Any]:
        """响应后由 :func:`run_stdio` 收尾并退出进程。"""
        logger.info("收到 shutdown 请求，准备退出")
        self.shutdown_event.set()
        return {"success": True}


# ============================================================
# 行读写
# ============================================================


class LineWriter:
    """线程安全地把一条 JSON 写成一行（自动适配二进制 / 文本流）。"""

    def __init__(self, io_out: Any) -> None:
        self._io_out = io_out
        self._lock = threading.Lock()
        self._binary: bool | None = None

    def write(self, payload: dict[str, Any]) -> bool:
        """写入一行并 flush；写失败返回 False（不抛异常）。"""
        try:
            line = json.dumps(payload, ensure_ascii=False) + "\n"
        except (TypeError, ValueError) as e:
            # 序列化失败属于单条消息问题，丢弃它但不影响后续请求
            logger.error("消息无法序列化为 JSON，已丢弃: %s", e)
            return True
        data = line.encode("utf-8")
        with self._lock:
            try:
                if self._binary is None:
                    try:
                        self._io_out.write(data)
                    except TypeError:
                        self._io_out.write(line)
                        self._binary = False
                    else:
                        self._binary = True
                elif self._binary:
                    self._io_out.write(data)
                else:
                    self._io_out.write(line)
                flush = getattr(self._io_out, "flush", None)
                if callable(flush):
                    flush()
            except Exception as e:  # noqa: BLE001 - 写失败说明管道已断
                logger.warning("写入 stdout 失败: %s", e)
                return False
        return True


def _emit_raw_line(raw: bytes, lines: "queue.Queue[Any]") -> None:
    """把一行原始字节解码后投递；空白行丢弃。"""
    text = raw.decode("utf-8", "replace").strip()
    if text:
        lines.put(text)


def _read_fd_lines(fd: int, lines: "queue.Queue[Any]") -> bool:
    """用裸 fd 读取并按换行切行；返回 True 表示应回退到文本流读取。

    刻意不使用 ``io.BufferedReader.readline``：进程退出时若有守护线程仍阻塞在
    缓冲对象上，CPython 会因无法获取缓冲区锁而 abort；``os.read`` 只占原始 fd，
    不会触发该问题，同时便于在累积阶段就执行 16 MiB 单行上限。
    """
    buffer = bytearray()
    discarding = False
    first_read = True
    read_bytes = 0
    while True:
        try:
            chunk = os.read(fd, 65536)
        except OSError as e:  # noqa: BLE001 - 首次读失败时回退到缓冲流
            if first_read and not read_bytes:
                logger.warning("裸 fd 读取 stdin 失败，回退到缓冲流: %s", e)
                return True
            logger.warning("读取 stdin 失败: %s", e)
            lines.put(_EOF_MARKER)
            return False
        except ValueError as e:  # fd 已关闭
            logger.warning("读取 stdin 失败: %s", e)
            lines.put(_EOF_MARKER)
            return False

        first_read = False
        read_bytes += len(chunk)
        if not chunk:
            if buffer and not discarding:
                _emit_raw_line(bytes(buffer), lines)
            lines.put(_EOF_MARKER)
            return False

        buffer.extend(chunk)
        while True:
            index = buffer.find(b"\n")
            if index < 0:
                break
            raw = bytes(buffer[:index])
            del buffer[: index + 1]
            if discarding:
                # 超长行的剩余部分，丢弃到下一个换行为止
                discarding = False
                continue
            if len(raw) > MAX_LINE_BYTES:
                logger.warning(
                    "忽略超长输入行（%d 字节，上限 %d）", len(raw), MAX_LINE_BYTES
                )
                lines.put(_OVERSIZE_MARKER)
                continue
            _emit_raw_line(raw, lines)

        if not discarding and len(buffer) > MAX_LINE_BYTES:
            logger.warning(
                "忽略超长输入行（已累积 %d 字节，上限 %d）", len(buffer), MAX_LINE_BYTES
            )
            discarding = True
            buffer.clear()
            lines.put(_OVERSIZE_MARKER)


def _read_text_lines(io_in: Any, lines: "queue.Queue[Any]") -> None:
    """文本流 / 测试替身的逐行读取路径（无 fileno 时使用）。"""
    while True:
        try:
            line = io_in.readline()
        except Exception as e:  # noqa: BLE001 - 读失败按 EOF 处理，避免线程异常
            logger.warning("读取 stdin 失败: %s", e)
            lines.put(_EOF_MARKER)
            return
        if not line:
            lines.put(_EOF_MARKER)
            return
        if isinstance(line, (bytes, bytearray)):
            raw = bytes(line)
        else:
            raw = str(line).encode("utf-8", "replace")
        if len(raw) > MAX_LINE_BYTES:
            logger.warning("忽略超长输入行（%d 字节，上限 %d）", len(raw), MAX_LINE_BYTES)
            lines.put(_OVERSIZE_MARKER)
            continue
        text = raw.decode("utf-8", "replace").strip()
        if text:
            lines.put(text)


def _read_input_lines(io_in: Any, lines: "queue.Queue[Any]") -> None:
    """后台线程：逐行读取 stdin 并投递到队列（EOF / 超长行用哨兵表示）。"""
    fd: int | None = None
    try:
        fileno = getattr(io_in, "fileno", None)
        if callable(fileno):
            fd = int(fileno())
    except (OSError, ValueError):
        fd = None
    if fd is not None and not _read_fd_lines(fd, lines):
        return
    _read_text_lines(io_in, lines)


def _parse_line(text: str) -> Any:
    """把一行文本解析为 JSON；失败返回哨兵并记录日志。"""
    try:
        return json.loads(text)
    except (TypeError, ValueError) as e:
        logger.warning("忽略非 JSON 输入行（%d 字符）: %s", len(text), e)
        return _PARSE_FAILED


# ============================================================
# 事件推送
# ============================================================


def pump_status_events(
    writer: LineWriter,
    handler: RpcHandler,
    stop_event: threading.Event,
    interval: float = STATUS_INTERVAL_SECONDS,
) -> None:
    """按周期推送 status 事件；状态变化时立即推送一次。"""
    previous: dict[str, Any] | None = None
    deadline = time.monotonic() + interval
    poll = min(STATUS_POLL_SECONDS, max(0.05, interval / 4.0))
    while not stop_event.is_set():
        now = time.monotonic()
        try:
            snapshot = handler.status_snapshot()
        except Exception as e:  # noqa: BLE001 - 状态推送失败不影响请求循环
            logger.warning("生成状态事件失败: %s", e)
            stop_event.wait(poll)
            continue
        # 深拷贝后再比较：status 内的列表可能被 manager 原地修改
        comparable = copy.deepcopy(snapshot)
        if comparable != previous or now >= deadline:
            if not writer.write({"event": "status", "data": snapshot}):
                return
            previous = comparable
            deadline = time.monotonic() + interval
        stop_event.wait(poll)


def attach_preview_events(handler: RpcHandler, writer: LineWriter) -> bool:
    """把 ``preview.frame`` 事件接到 LineWriter（契约 §1.6）。

    由 :func:`run_stdio` 在创建 writer 后调用一次。预览服务不可用、或实现里
    没有 ``set_frame_listener`` 时只记日志并返回 False，不影响协议主流程；
    事件写失败只记日志，不影响采集。
    """
    try:
        service = handler.context.preview_getter()
    except Exception as e:  # noqa: BLE001 - 预览不可用不影响 JSON-RPC 主流程
        logger.info("预览服务不可用，不推送 preview.frame 事件: %s", e)
        return False
    setter = getattr(service, "set_frame_listener", None)
    if not callable(setter):
        return False

    def _push(summary: Any) -> None:
        payload = summary if isinstance(summary, dict) else {}
        if not writer.write({"event": "preview.frame", "data": payload}):
            logger.warning("preview.frame 事件写入失败，已丢弃（采集不受影响）")

    try:
        setter(_push)
    except Exception as e:  # noqa: BLE001 - 注册失败只记日志，不影响请求循环
        logger.warning("注册 preview.frame 事件监听失败: %s", e)
        return False
    logger.info("已注册 preview.frame 事件推送")
    return True


# ============================================================
# 主循环
# ============================================================


def run_stdio(
    io_in: Any,
    io_out: Any,
    handler: RpcHandler,
    *,
    shutdown_event: threading.Event | None = None,
    cleanup: Callable[[], None] | None = None,
    status_interval: float | None = STATUS_INTERVAL_SECONDS,
) -> int:
    """在 stdin/stdout 上运行 JSON-RPC 循环，返回进程退出码。

    Args:
        io_in: 行输入流（二进制或文本均可，通常为 ``sys.stdin.buffer``）。
        io_out: 行输出流（二进制或文本均可，通常为 ``sys.stdout.buffer``）。
        handler: 请求分发器。
        shutdown_event: 外部退出事件（父进程看门狗 / 信号处理器共用）；
            缺省用 handler 自带的事件。
        cleanup: 返回前的收尾回调（停止采集器与预览服务），只调用一次。
        status_interval: status 事件周期；None 表示不启动状态推送线程（单测用）。

    Returns:
        0 表示优雅退出。
    """
    stop_event = shutdown_event if shutdown_event is not None else handler.shutdown_event
    writer = LineWriter(io_out)
    writer.write(handler.ready_event())
    # 预览帧事件：新帧存入后主动推一行（写失败只记日志，不影响采集）
    attach_preview_events(handler, writer)

    status_thread: threading.Thread | None = None
    if status_interval and status_interval > 0:
        status_thread = threading.Thread(
            target=pump_status_events,
            args=(writer, handler, stop_event, float(status_interval)),
            daemon=True,
            name="pc-sensor-status-events",
        )
        status_thread.start()

    lines: "queue.Queue[Any]" = queue.Queue()
    reader = threading.Thread(
        target=_read_input_lines,
        args=(io_in, lines),
        daemon=True,
        name="pc-sensor-stdin-reader",
    )
    reader.start()

    try:
        while not stop_event.is_set():
            try:
                item = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is _EOF_MARKER:
                logger.info("stdin 已关闭（父进程退出），采集引擎收尾")
                break
            if item is _OVERSIZE_MARKER:
                continue
            payload = _parse_line(item)
            if payload is _PARSE_FAILED:
                continue
            response = handler.dispatch(payload)
            if response is not None and not writer.write(response):
                logger.warning("stdout 已关闭，采集引擎收尾")
                break
    finally:
        stop_event.set()
        if status_thread is not None:
            status_thread.join(timeout=1.0)
        if cleanup is not None:
            try:
                cleanup()
            except Exception as e:  # noqa: BLE001 - 收尾失败只告警
                logger.warning("退出清理失败: %s", e)
    return 0
