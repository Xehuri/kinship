# -*- coding: utf-8 -*-
"""Kinship PC 感知采集引擎（stdio JSON-RPC）。

桌面端（Electron 主进程）以子进程方式启动本模块，通过 stdin/stdout 收发
「每行一条 JSON」的请求 / 响应 / 事件；引擎**不监听任何端口**，也不再提供
网页或系统托盘。

单一进程，多线程模型：
- 主线程：stdio 请求循环（:func:`pc_sensor.ipc.run_stdio`）；
- 子线程：采集管理器主循环（pc_sensor.SensorManager）、本地数据预览调度、
  父进程看门狗、status 事件推送。

启动方式::

    python pc_sensor_app.py --stdio --data-dir DIR --parent-pid PID

``--silent`` / ``--no-tray`` 仅为兼容旧桌面端启动参数而保留，会被忽略。
不带 ``--stdio`` 启动时提示「独立采集端已退役」，退出码 2。
"""

import json
import logging
import os
import signal
import sys
import threading
from collections.abc import Mapping, Sequence
from logging.handlers import RotatingFileHandler
from typing import Any

# 作为入口脚本运行时，脚本目录在 sys.path 上，pc_sensor 为同级包
from pc_sensor import SensorManager, default_device_name  # pyright: ignore[reportImplicitRelativeImport]
from pc_sensor import ipc  # pyright: ignore[reportImplicitRelativeImport]

# 本地数据预览（默认不上传、只存本机内存）：导入失败不得阻断采集端启动
try:
    from pc_sensor.preview.service import PreviewService  # pyright: ignore[reportImplicitRelativeImport]
except Exception:  # noqa: BLE001 - 预览模块异常时降级为不可用
    PreviewService = None  # type: ignore[assignment]


# ============================================================
# 路径处理
# ============================================================

VERSION = "2.1.0"


def get_app_dir() -> str:
    """应用目录：本模块所在目录（未指定 --data-dir 时的默认数据目录）。"""
    return os.path.dirname(os.path.abspath(__file__))


def parse_arg_value(argv: Sequence[str], flag: str) -> str | None:
    """从命令行参数中取值，支持 `--flag value` 与 `--flag=value`。"""
    prefix = flag + "="
    for index, arg in enumerate(argv):
        if arg.startswith(prefix):
            value = arg[len(prefix):].strip()
            return value or None
        if arg == flag:
            if index + 1 >= len(argv):
                return None
            value = str(argv[index + 1]).strip()
            if value and not value.startswith("--"):
                return value
            return None
    return None


def resolve_data_dir(
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """解析数据目录：CLI > PC_SENSOR_DATA_DIR > 当前应用目录。"""
    args = list(sys.argv[1:] if argv is None else argv)
    environ = os.environ if env is None else env
    cli_value = parse_arg_value(args, "--data-dir")
    if cli_value:
        return os.path.abspath(os.path.expanduser(cli_value))
    env_value = str(environ.get("PC_SENSOR_DATA_DIR", "") or "").strip()
    if env_value:
        return os.path.abspath(os.path.expanduser(env_value))
    return get_app_dir()


APP_DIR = get_app_dir()
DATA_DIR = resolve_data_dir()
os.makedirs(DATA_DIR, exist_ok=True)

# agent 配置：桌面端只写入 instance_id，引擎只读
CONFIG_PATH = os.environ.get("PC_SENSOR_CONFIG_PATH") or os.path.join(DATA_DIR, "config.json")
# 采集配置：由 manager 读写（含端点候选、凭据密文等）
PC_SENSOR_CONFIG_PATH = os.path.join(DATA_DIR, "pc_sensor_config.json")
LOG_PATH = os.path.join(DATA_DIR, "pc-sensor.log")


# ============================================================
# 日志
# ============================================================

_logging_configured = False


def setup_logging() -> None:
    """配置日志：只写轮转文件。

    stdio 模式下 stdout 承载 JSON-RPC 通道、stderr 只留给异常输出，
    因此不能像旧版那样把日志同时输出到控制台。
    """
    global _logging_configured
    if _logging_configured:
        return
    _logging_configured = True

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )

    try:
        file_handler = RotatingFileHandler(
            LOG_PATH, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except Exception:  # noqa: BLE001 - 日志文件不可写时不能阻断启动
        pass


logger = logging.getLogger("pc_sensor_app")


# ============================================================
# agent 配置（config.json，只读）
# ============================================================

DEFAULT_CONFIG: dict[str, Any] = {"instance_id": ""}

# --shutdown / 父进程看门狗 / 信号处理统一使用的退出事件
shutdown_event = threading.Event()


def load_config() -> dict[str, Any]:
    """加载 config.json；缺失、损坏或字段冗余时回退到默认值。

    旧版字段（agent_token / server_host / server_port）即使读到也忽略，
    只取 instance_id（由桌面端写入）。
    """
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {"instance_id": str(data.get("instance_id") or "")}
    except Exception as e:  # noqa: BLE001
        logger.warning("读取 config.json 失败，使用默认配置: %s", e)
    return dict(DEFAULT_CONFIG)


config = load_config()


# ============================================================
# PC 感知管理器（懒加载单例）
# ============================================================

_pc_sensor_manager: SensorManager | None = None


def _preview_status_snapshot() -> dict[str, Any] | None:
    """本地预览状态快照（供采集管理器周期上报客户端状态）。"""
    service = _preview_service
    if service is None:
        return None
    try:
        return service.status()
    except Exception as e:  # noqa: BLE001 - 状态读取失败只降级该快照
        logger.warning("读取本地预览状态失败（客户端状态上报降级）: %s", e)
        return None


def _preview_config_snapshot() -> dict[str, Any] | None:
    """本地预览配置快照（只读副本；预览服务未创建时返回 None）。"""
    service = _preview_service
    if service is None:
        return None
    try:
        config = getattr(service, "config", None)
        if callable(config):  # 兼容把 config 暴露为方法的实现
            config = config()
        return config if isinstance(config, dict) else None
    except Exception as e:  # noqa: BLE001 - 配置读取失败只降级该快照
        logger.warning("读取本地预览配置失败（客户端状态上报降级）: %s", e)
        return None


def _bind_preview_state_providers() -> None:
    """把预览状态/配置提供方注入采集管理器（客户端状态上报用）。

    管理器或预览服务尚未创建时静默跳过；两边谁先创建都会再调一次本函数，
    因此不依赖初始化顺序。
    """
    manager = _pc_sensor_manager
    if manager is None:
        return
    for setter_name, provider in (
        ("set_preview_status_provider", _preview_status_snapshot),
        ("set_preview_config_provider", _preview_config_snapshot),
    ):
        setter = getattr(manager, setter_name, None)
        if callable(setter):
            try:
                setter(provider)
            except Exception as e:  # noqa: BLE001 - 注入失败只影响状态上报
                logger.warning("注入预览状态提供方失败（%s）: %s", setter_name, e)


def get_manager() -> SensorManager:
    """获取 SensorManager 单例（首次调用时创建）。"""
    global _pc_sensor_manager
    if _pc_sensor_manager is None:
        _pc_sensor_manager = SensorManager(
            config_path=PC_SENSOR_CONFIG_PATH,
            version=VERSION,
        )
        _bind_preview_state_providers()
    return _pc_sensor_manager


def load_device_identity() -> tuple[str, str]:
    """读取设备身份 (agent_id, agent_name)，不触发 manager 初始化。

    设备身份归属 pc_sensor_config.json；agent_name 缺失时回退计算机名。
    """
    cfg: dict[str, Any] = {}
    try:
        if os.path.exists(PC_SENSOR_CONFIG_PATH):
            with open(PC_SENSOR_CONFIG_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                cfg = loaded
    except Exception as e:  # noqa: BLE001 - 读取失败回退默认身份
        logger.debug("读取设备身份失败: %s", e)
    agent_id = str(cfg.get("agent_id") or "").strip() or "default-agent"
    agent_name = str(cfg.get("agent_name") or "").strip() or default_device_name()
    return agent_id, agent_name


def load_instance_id() -> str:
    """读取桌面端写入的实例标识；缺失或读取失败时返回空串。"""
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                return str(loaded.get("instance_id") or "")
    except Exception as e:  # noqa: BLE001 - 身份读取失败不影响服务
        logger.debug("读取 instance_id 失败: %s", e)
    return str(config.get("instance_id") or "")


# ============================================================
# PC 事件聚合（纯函数，便于单元测试）
# ============================================================

def hms_to_seconds(t: Any) -> int:
    """把 "HH:MM:SS" / "HH:MM" 转成自 0 点起的秒数；解析失败返回 0。"""
    try:
        parts = str(t or "").split(":")
        if len(parts) < 2:
            return 0
        h = int(parts[0])
        m = int(parts[1])
        s = int(parts[2]) if len(parts) > 2 else 0
        return h * 3600 + m * 60 + s
    except (ValueError, TypeError):
        return 0


def _event_seconds(ev: dict) -> int:
    """取事件的当日秒数，优先 t；缺失时从 t_iso 中提取时分秒。"""
    t_val = ev.get("t")
    if not t_val:
        iso = ev.get("t_iso") or ""
        if "T" in iso:
            t_val = iso.split("T", 1)[1][:8]
    return hms_to_seconds(t_val)


def aggregate_pc_events(events: list[dict], cutoff_seconds: int | None = None) -> dict:
    """把一天的 pc_* 事件聚合成统计结构（纯函数，无 I/O）。

    Args:
        events: pc_* 事件列表。
        cutoff_seconds: 末段截止的当日秒数（PC-M3）。末个事件没有后继事件，
            其持续时长默认按到当天结束(86400)计算，会虚增活跃时长；当日数据
            应传入当前时刻秒数截断。None 表示按完整一天处理（历史日期）。

    返回:
        {
          "totals": {active_seconds, idle_seconds, locked_seconds},
          "top_processes": [{process, title, seconds} ...] (倒序，最多 10),
          "hourly_active_minutes": [24 个一位小数],
          "timeline": [{type, t, value} ...] (按时间升序),
        }
    """
    empty = {
        "totals": {"active_seconds": 0, "idle_seconds": 0, "locked_seconds": 0},
        "top_processes": [],
        "hourly_active_minutes": [0.0] * 24,
        "timeline": [],
    }
    if not events:
        return empty

    pc_events = [
        ev
        for ev in events
        if isinstance(ev, dict)
        and isinstance(ev.get("type"), str)
        and ev["type"].startswith("pc_")
    ]
    if not pc_events:
        return empty

    pc_events.sort(key=lambda ev: str(ev.get("t_iso") or ev.get("t") or ""))

    active_seconds = 0
    idle_seconds = 0
    locked_seconds = 0
    proc_seconds: dict[str, int] = {}
    proc_titles: dict[str, str] = {}
    hourly_active = [0.0] * 24
    timeline: list[dict] = []

    total = len(pc_events)
    for i, ev in enumerate(pc_events):
        etype = ev["type"]
        payload = ev.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        start = _event_seconds(ev)
        if i + 1 < total:
            # 存在后继事件：持续到下一个事件的时刻
            end = _event_seconds(pc_events[i + 1])
        elif cutoff_seconds is not None:
            # 末个事件：按给出的截止时刻（当日当前时刻）截断，避免虚增（PC-M3）
            end = max(0, int(cutoff_seconds))
        else:
            # 历史日期：无更精确的截止时间，按当天结束处理
            end = 86400
        if end < start:  # 跨午夜：补一天
            end += 86400
        duration = max(0, end - start)

        # 状态与时间轴取值
        if etype == "pc_window":
            state = "active"
            value = str(payload.get("process") or "")
        elif etype == "pc_idle":
            raw = str(payload.get("state") or "")
            state = "idle" if raw == "idle" else "active"
            value = raw
        elif etype == "pc_screen":
            raw = str(payload.get("state") or "")
            state = "locked" if raw == "lock" else "active"
            value = raw
        else:
            state = "active"
            value = ""

        if state == "active":
            active_seconds += duration
        elif state == "idle":
            idle_seconds += duration
        else:
            locked_seconds += duration

        # 前台窗口进程累计（仅活跃段，记录最新非空标题）
        if etype == "pc_window" and state == "active" and value:
            proc_seconds[value] = proc_seconds.get(value, 0) + duration
            title = str(payload.get("title") or "")
            if title:
                proc_titles[value] = title

        # 活跃时长按小时桶按比例分配
        if state == "active" and duration > 0:
            for h in range(24):
                hs = h * 3600
                overlap = min(end, hs + 3600) - max(start, hs)
                if overlap > 0:
                    hourly_active[h] += overlap

        timeline.append(
            {"type": etype[len("pc_"):], "t": ev.get("t"), "value": value}
        )

    top_processes = [
        {
            "process": name,
            "title": proc_titles.get(name, ""),
            "seconds": int(round(secs)),
        }
        for name, secs in sorted(
            proc_seconds.items(), key=lambda kv: kv[1], reverse=True
        )[:10]
    ]

    return {
        "totals": {
            "active_seconds": int(round(active_seconds)),
            "idle_seconds": int(round(idle_seconds)),
            "locked_seconds": int(round(locked_seconds)),
        },
        "top_processes": top_processes,
        "hourly_active_minutes": [round(v / 60, 1) for v in hourly_active],
        "timeline": timeline,
    }


# ============================================================
# 本地数据预览（数据只存本机内存 + 配置写 preview_config.json；
# 可选的「上传到服务器」默认关闭，打开后只上传文本与元数据）
# ============================================================

_preview_service: Any = None


def preview_upload_sink(event: dict[str, Any]) -> bool:
    """预览上传投递回调：把事件交给采集管理器的上报队列（组合根）。

    Returns:
        是否入队成功。管理器尚未创建（采集配置还没初始化）时返回 False，
        不抛异常；异常只记日志，绝不影响预览采集。
    """
    manager = _pc_sensor_manager
    if manager is None:
        return False
    enqueue = getattr(manager, "enqueue_preview", None)
    if not callable(enqueue):
        return False
    try:
        return bool(enqueue(event))
    except Exception as e:  # noqa: BLE001 - 投递失败绝不影响预览采集
        logger.warning("预览数据投递失败（不影响采集）: %s", e)
        return False


def preview_upload_status(service: Any) -> dict[str, Any]:
    """拼装 ``preview.status.upload`` 的统计字段（契约 §2.3，共七个）。

    ``enabled`` / ``images_enabled`` / ``image_quality`` 是配置回显，由预览服务
    ``_upload_status`` 自己补齐，本函数只负责统计字段：

    - ``enqueued`` / ``last_enqueue_at``：预览服务自己的投递统计；
    - ``pending`` / ``last_upload_at``：采集管理器的上报队列统计；
    - ``last_error``：优先取上报队列的失败原因，其次取预览投递失败原因；
    - ``images_enqueued`` / ``last_image_at``：其中附带截图且投递成功的帧数与
      最近一次带图投递时间（关闭截图开关后保留）。
    """
    stats: dict[str, Any] = {}
    if service is not None:
        getter = getattr(service, "upload_stats", None)
        if callable(getter):
            try:
                stats = dict(getter() or {})
            except Exception as e:  # noqa: BLE001 - 统计读取失败按空处理
                logger.debug("读取预览上传统计失败: %s", e)
    queue_stats: dict[str, Any] = {}
    manager = _pc_sensor_manager
    if manager is not None:
        getter = getattr(manager, "upload_stats", None)
        if callable(getter):
            try:
                queue_stats = dict(getter() or {})
            except Exception as e:  # noqa: BLE001 - 队列统计失败按空处理
                logger.debug("读取上报队列统计失败: %s", e)
    last_error = str(queue_stats.get("last_error") or "") or str(
        stats.get("last_error") or ""
    )
    return {
        "enqueued": int(stats.get("delivered") or 0),
        "pending": int(queue_stats.get("pending") or 0),
        "last_enqueue_at": str(stats.get("last_delivered_at") or ""),
        "last_upload_at": str(queue_stats.get("last_upload_at") or ""),
        "last_error": last_error,
        "images_enqueued": int(stats.get("images_delivered") or 0),
        "last_image_at": str(stats.get("last_image_delivered_at") or ""),
    }


def _preview_upload_status() -> dict[str, Any]:
    """``status.upload`` 的完整状态块（含 enabled，由预览服务的配置决定）。"""
    return preview_upload_status(_preview_service)


def get_preview_service() -> Any:
    """获取本地数据预览服务单例（首次调用时创建，不自动启动调度循环）。

    实例标识只从 ``config.json`` 读取（``load_instance_id()``，不触发登录/网络），
    作为帧 uid 的前缀透传给预览服务：``<instance8>-<epoch_ms>-<seq>-<rand4>``。
    """
    global _preview_service
    if _preview_service is None:
        if PreviewService is None:
            raise RuntimeError("本地数据预览模块不可用")
        service = PreviewService(
            os.path.join(DATA_DIR, "preview_config.json"),
            instance_id=load_instance_id(),
            upload_sink=preview_upload_sink,
        )
        service.set_upload_status_provider(_preview_upload_status)
        _preview_service = service
        # 采集管理器已存在时补注入预览状态/配置提供方（客户端状态上报）
        _bind_preview_state_providers()
    return _preview_service


def set_preview_service(service: Any | None) -> None:
    """注入本地数据预览服务（测试用）；传 None 清除单例。"""
    global _preview_service
    _preview_service = service


def _safe_start_preview() -> None:
    """启动本地数据预览服务；任何失败只告警，不影响采集与上报。"""
    try:
        service = get_preview_service()
        cfg = service.config if hasattr(service, "config") else {}
        service.start()
        logger.info(
            "本地数据预览服务已启动（上传到服务器：%s）",
            "已开启" if (cfg or {}).get("upload_enabled") else "默认关闭",
        )
    except Exception as e:  # noqa: BLE001 - 预览失败绝不影响采集端
        logger.warning("启动本地数据预览服务失败（不影响采集）: %s", e)


def _safe_stop_preview() -> None:
    """停止本地数据预览服务；任何失败只告警。"""
    service = _preview_service
    if service is None:
        return
    try:
        service.stop()
    except Exception as e:  # noqa: BLE001 - 停止失败不影响退出
        logger.warning("停止本地数据预览服务异常: %s", e)


# ============================================================
# 生命周期：启动、看门狗、信号、收尾
# ============================================================

def _safe_start_manager() -> None:
    """后台启动采集器（登录可能阻塞，不能卡住 stdio 请求循环）。"""
    try:
        get_manager().start()
    except Exception as e:  # noqa: BLE001
        logger.error("启动采集器失败: %s", e)


def parse_parent_pid(argv: Sequence[str]) -> int:
    """解析 --parent-pid；非法或 <=0 返回 0（不启用看门狗）。"""
    raw = parse_arg_value(argv, "--parent-pid")
    if raw is None:
        return 0
    try:
        pid = int(raw)
    except (TypeError, ValueError):
        return 0
    return pid if pid > 0 else 0


def _pid_exists(pid: int) -> bool:
    """检查进程是否仍存在；优先 psutil，失败时回退 os.kill(pid, 0)。"""
    if pid <= 0:
        return False
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            return bool(psutil.pid_exists(pid))
        except Exception as e:  # noqa: BLE001 - 回退到 os.kill
            logger.debug("psutil 检查进程 %s 失败: %s", pid, e)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _watch_parent(parent_pid: int) -> None:
    """父进程消失时触发退出（不杀父进程）。"""
    while not shutdown_event.wait(2.0):
        if not _pid_exists(parent_pid):
            logger.info("父进程 %s 已退出，触发关闭", parent_pid)
            shutdown_event.set()


def _install_shutdown_signal_handlers() -> None:
    """把 SIGINT / SIGTERM 映射到 shutdown_event。"""

    def _handle(signum, _frame) -> None:
        logger.info("收到退出信号: %s", signum)
        shutdown_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle)
        except (OSError, ValueError) as e:
            logger.warning("注册信号处理器失败 (%s): %s", sig, e)


def _shutdown_resources() -> None:
    """停止采集器与本地数据预览（幂等；异常只告警）。"""
    manager = _pc_sensor_manager
    if manager is not None:
        try:
            manager.stop()
        except Exception as e:  # noqa: BLE001
            logger.warning("停止采集器异常: %s", e)
    _safe_stop_preview()
    logger.info("Kinship 采集引擎已退出")


def build_rpc_context() -> ipc.EngineContext:
    """构造 stdio 分发器的运行环境（依赖注入，便于测试替换）。"""
    return ipc.EngineContext(
        version=VERSION,
        data_dir=DATA_DIR,
        log_path=LOG_PATH,
        manager_getter=get_manager,
        preview_getter=get_preview_service,
        instance_id_getter=load_instance_id,
    )


# ============================================================
# 主入口
# ============================================================

def main(argv: Sequence[str] | None = None) -> int:
    """入口：只支持 stdio 引擎形态。"""
    args = list(sys.argv[1:] if argv is None else argv)
    setup_logging()

    if "--stdio" not in args:
        message = "独立采集端已退役，请使用桌面端（Kinship Desktop）"
        logger.error(message)
        try:
            print(message, file=sys.stderr)
        except Exception:  # noqa: BLE001 - --noconsole 下 stderr 可能不可用
            pass
        return 2

    parent_pid = parse_parent_pid(args)
    agent_id, agent_name = load_device_identity()
    logger.info("=" * 50)
    logger.info("Kinship 采集引擎启动（stdio JSON-RPC）")
    logger.info("版本: %s", VERSION)
    logger.info("进程号: %s", os.getpid())
    logger.info("Agent ID: %s", agent_id)
    logger.info("Agent 名称: %s", agent_name)
    logger.info("数据目录: %s", DATA_DIR)
    if parent_pid:
        logger.info("父进程看门狗: %s", parent_pid)
    logger.info("=" * 50)

    io_in = getattr(sys.stdin, "buffer", sys.stdin) if sys.stdin is not None else None
    io_out = getattr(sys.stdout, "buffer", sys.stdout) if sys.stdout is not None else None
    if io_in is None or io_out is None:
        logger.error("stdio 模式需要可用的 stdin/stdout")
        return 1

    # 预创建管理器单例：避免状态事件线程与采集线程并发首次创建
    try:
        get_manager()
    except Exception as e:  # noqa: BLE001 - 管理器创建失败时仍提供预览方法
        logger.warning("预创建采集管理器失败（相关方法将返回 internal）: %s", e)
    handler = ipc.RpcHandler(build_rpc_context(), shutdown_event=shutdown_event)

    # 采集器启动可能阻塞（登录网络请求），放到后台线程
    threading.Thread(
        target=_safe_start_manager, daemon=True, name="pc-sensor-start"
    ).start()

    # 本地数据预览服务（可选上传默认关闭；启动失败只告警，不影响采集与上报）
    _safe_start_preview()

    # 父进程看门狗：父进程消失即退出；stdin EOF 是同一语义的兜底
    if parent_pid:
        threading.Thread(
            target=_watch_parent,
            args=(parent_pid,),
            daemon=True,
            name="parent-watchdog",
        ).start()

    _install_shutdown_signal_handlers()

    try:
        return ipc.run_stdio(
            io_in,
            io_out,
            handler,
            shutdown_event=shutdown_event,
            cleanup=_shutdown_resources,
        )
    except KeyboardInterrupt:
        logger.info("收到键盘中断，Kinship 采集引擎退出")
        return 0


if __name__ == "__main__":
    sys.exit(main())
