# -*- coding: utf-8 -*-
"""客户端状态快照：POST /api/clients/state 的请求体（PC 采集引擎侧）。

契约唯一真源：docs/dev/api-sources-status.md 的「客户端上报内容 → PC（采集引擎）」
与「端点一：POST /api/clients/state」。

本模块只做纯数据组装：不发网络请求、不读写磁盘、不碰任何 Windows API。
采集管理器每 60 秒把 ``build_snapshot(...)`` 的结果交给
``Uploader.report_client_state(...)``。

隐私边界（契约「背景与边界」）：

- 只输出开关、规则、配置数值与中文标签；
- 绝不输出 Token / 密码 / 证书 / 服务器地址，也不透传引擎配置对象；
- 预览配置只取白名单键；``privacy.skip_processes`` 只报数量，不报进程名；
- OCR 触发条件里的 ``force_processes`` 按契约 ``trigger.force_processes`` 输出。
"""

import platform as _platform_info
import socket
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

CST = timezone(timedelta(hours=8))

# PC 九项数据源目录（id / name / group），顺序与后端 services/source_catalog.py 一致
PC_SOURCE_CATALOG: tuple[tuple[str, str, str], ...] = (
    ("window", "前台窗口", "基础感知"),
    ("idle", "空闲检测", "基础感知"),
    ("screen_lock", "锁屏状态", "基础感知"),
    ("screen", "屏幕帧", "数据预览"),
    ("uia", "界面结构", "数据预览"),
    ("ocr", "OCR 文本", "数据预览"),
    ("apps", "应用时长", "数据预览"),
    ("clipboard", "剪贴板", "数据预览"),
    ("activity", "输入活跃度", "数据预览"),
)

# 基础感知三项的开关字段（取引擎配置）
BASE_SOURCE_ENABLE_KEYS: dict[str, str] = {
    "window": "window_enabled",
    "idle": "idle_enabled",
    "screen_lock": "screen_enabled",
}
# 预览六项的 source id（取 preview.status.sources / preview_config.sources）
PREVIEW_SOURCE_IDS = ("screen", "uia", "ocr", "apps", "clipboard", "activity")

# 可选上传的三个默认值（与预览配置默认一致）；仅在这些项完全拿不到时兜底，
# 其它未知字段一律省略（None / 空字典），绝不凭空编造运行状态。
DEFAULT_UPLOAD_ENABLED = False
DEFAULT_UPLOAD_IMAGES_ENABLED = False
DEFAULT_UPLOAD_IMAGE_QUALITY = "full"
UPLOAD_IMAGE_QUALITIES = ("full", "thumb")


# ============================================================
# 小工具（全部做防御性取值，异常不抛出）
# ============================================================


def _text(value: Any, limit: int) -> str:
    """转成去空白的短文本并截断；None / 异常返回空串。"""
    try:
        return str(value or "").strip()[:limit]
    except Exception:  # noqa: BLE001 - 展示字段取值失败按空处理
        return ""


def _pick(*values: Any) -> Any:
    """返回第一个非 None 的值；全为 None 时返回 None。"""
    for value in values:
        if value is not None:
            return value
    return None


def _as_bool(value: Any) -> bool | None:
    """宽松布尔化；None 保持 None（表示未上报），其余按真值判断。"""
    if value is None:
        return None
    return bool(value)


def _as_int(value: Any) -> int | None:
    """转整数；非法值返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    """转浮点；非法值（含 NaN）返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _default_device_name() -> str:
    """默认设备名（与 manager.default_device_name 同语义，避免循环导入）。"""
    try:
        name = socket.gethostname().strip()
        return name or "我的电脑"
    except Exception:  # noqa: BLE001 - 主机名获取失败不应影响上报
        return "我的电脑"


def _platform_label(platform: str | None) -> str:
    """平台文案：显式传入优先；否则按 sys.platform 映射，绝不硬编码 windows。

    契约要求 PC 为 ``windows <release>``（Linux 测试环境为 ``linux``）。
    """
    if platform is not None:
        return _text(platform, 64)
    raw = str(sys.platform or "")
    if raw.startswith("win"):
        try:
            release = _platform_info.release().strip()
        except Exception:  # noqa: BLE001 - 版本读取失败时只留系统名
            release = ""
        return _text(f"windows {release}", 64)
    if raw.startswith("linux"):
        return "linux"
    if raw == "darwin":
        return "macos"
    return _text(raw, 64)


def _diff_value(value: Any, limit: int = 128) -> str:
    """规则条目的展示值：转字符串并截断到契约允许长度。"""
    return _text(value, limit)


# ============================================================
# 预览状态 / 配置的防御性读取
# ============================================================


def _dict(value: Any) -> dict[str, Any]:
    """dict 或空字典。"""
    return value if isinstance(value, dict) else {}


def _preview_config_sources(preview_config: dict[str, Any] | None) -> dict[str, Any]:
    return _dict(_dict(preview_config).get("sources"))


def _preview_status_sources(preview_status: dict[str, Any] | None) -> dict[str, Any]:
    return _dict(_dict(preview_status).get("sources"))


def _normalize_force_processes(value: Any) -> list[str]:
    """OCR 强制进程名单：只保留字符串项、去空白、限长限量（契约上限 20）。"""
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value:
        name = _text(item, 120)
        if name and name not in result:
            result.append(name)
        if len(result) >= 20:
            break
    return result


# ============================================================
# 数据源条目
# ============================================================


def _base_source_entry(
    config: dict[str, Any] | None,
    status: dict[str, Any] | None,
    source_id: str,
    name: str,
    group: str,
) -> dict[str, Any]:
    """基础感知（window / idle / screen_lock）：开关取引擎配置，running 取整体状态。"""
    cfg = _dict(config)
    engine_status = _dict(status)
    enable_key = BASE_SOURCE_ENABLE_KEYS[source_id]

    # 引擎默认配置这三项都是 True；配置里缺字段时按引擎行为取 True
    enabled = bool(cfg.get(enable_key, True)) if config is not None else None

    running: bool | None = None
    detail = ""
    if status is not None:
        running = bool(engine_status.get("running"))
        if not running:
            detail = _text(engine_status.get("auth_error"), 500) or "采集器未运行"

    source_config: dict[str, Any] = {}
    if source_id == "idle":
        threshold = _as_int(_pick(cfg.get("idle_threshold")))
        if threshold is not None:
            source_config["idle_threshold"] = threshold

    return {
        "id": source_id,
        "name": name,
        "group": group,
        "enabled": enabled,
        "running": running,
        "config": source_config,
        "rules": [],
        "detail": detail,
    }


def _screen_config(
    preview_status: dict[str, Any] | None,
    preview_config: dict[str, Any] | None,
) -> dict[str, Any]:
    """屏幕帧采集配置：值优先取预览运行态，其次取预览配置。"""
    st = _dict(preview_status)
    pc = _dict(preview_config)
    out: dict[str, Any] = {}
    capture_mode = _text(_pick(st.get("capture_mode"), pc.get("capture_mode")), 32)
    if capture_mode:
        out["capture_mode"] = capture_mode
    for key in ("interval_seconds", "min_interval_seconds", "max_frames"):
        number = _as_int(_pick(st.get(key), pc.get(key)))
        if number is not None:
            out[key] = number
    ratio = _as_float(_pick(pc.get("min_change_ratio"), st.get("min_change_ratio")))
    if ratio is not None:
        out["min_change_ratio"] = ratio
    return out


def _ocr_config(
    preview_status: dict[str, Any] | None,
    preview_config: dict[str, Any] | None,
) -> dict[str, Any]:
    """OCR 配置：选中引擎 / 实际生效引擎 / 可用性 / 触发条件。"""
    st = _dict(preview_status)
    pc = _dict(preview_config)
    ocr = _dict(st.get("ocr"))
    trigger = _dict(ocr.get("trigger"))
    out: dict[str, Any] = {}

    engine = _text(_pick(ocr.get("selected"), pc.get("ocr_engine")), 32)
    if engine:
        out["engine"] = engine
    engine_active = _text(ocr.get("engine"), 32)
    if engine_active or "engine" in ocr:
        out["engine_active"] = engine_active
    if "available" in ocr:
        out["available"] = bool(ocr.get("available"))

    trigger_out: dict[str, Any] = {}
    mode = _text(_pick(trigger.get("mode"), pc.get("ocr_trigger_mode")), 16)
    if mode:
        trigger_out["mode"] = mode
    for key, config_key in (("min_chars", "ocr_min_chars"), ("min_lines", "ocr_min_lines")):
        number = _as_int(_pick(trigger.get(key), pc.get(config_key)))
        if number is not None:
            trigger_out[key] = number
    force = _normalize_force_processes(
        _pick(trigger.get("force_processes"), pc.get("ocr_force_processes"))
    )
    if force:
        trigger_out["force_processes"] = force
    if trigger_out:
        out["trigger"] = trigger_out
    return out


def _uia_config(
    preview_status: dict[str, Any] | None,
) -> dict[str, Any]:
    """UIA 配置：实际生效引擎（未就绪时为空串）与可用性。"""
    st = _dict(preview_status)
    uia = _dict(st.get("uia"))
    sources = _preview_status_sources(preview_status)
    out: dict[str, Any] = {}
    engine = _text(_pick(uia.get("selected"), _dict(sources.get("uia")).get("engine")), 32)
    if engine:
        out["engine"] = engine
    if "available" in uia:
        out["available"] = bool(uia.get("available"))
    return out


def _preview_source_entry(
    preview_status: dict[str, Any] | None,
    preview_config: dict[str, Any] | None,
    source_id: str,
    name: str,
    group: str,
) -> dict[str, Any]:
    """预览六项：enabled 取 preview.status.sources.<id>.enabled，running 取 available。"""
    entry = _dict(_preview_status_sources(preview_status).get(source_id))
    config_sources = _preview_config_sources(preview_config)

    enabled: bool | None = None
    if "enabled" in entry:
        enabled = bool(entry.get("enabled"))
    elif source_id in config_sources:
        enabled = bool(config_sources.get(source_id))
    elif preview_config is not None or preview_status is not None:
        # 预览信息可见但缺这一项（旧版本）：按未知处理，不猜测
        enabled = None

    running: bool | None = None
    if "available" in entry:
        running = bool(entry.get("available"))

    detail = _text(entry.get("detail"), 500)
    if not detail:
        if preview_status is None and preview_config is None:
            detail = "本地数据预览未启动"
        elif enabled is False:
            detail = "已关闭"
        elif enabled is True and running is False:
            detail = "预览源暂不可用"

    source_config: dict[str, Any] = {}
    if source_id == "screen":
        source_config = _screen_config(preview_status, preview_config)
    elif source_id == "ocr":
        source_config = _ocr_config(preview_status, preview_config)
    elif source_id == "uia":
        source_config = _uia_config(preview_status)
    elif source_id == "clipboard":
        max_clipboard = _as_int(_dict(preview_config).get("max_clipboard"))
        if max_clipboard is not None:
            source_config = {"max_clipboard": max_clipboard}

    return {
        "id": source_id,
        "name": name,
        "group": group,
        "enabled": enabled,
        "running": running,
        "config": source_config,
        "rules": [],
        "detail": detail,
    }


# ============================================================
# settings / rules
# ============================================================


def _privacy_skip_count(preview_config: dict[str, Any] | None) -> int:
    """隐私跳过进程数量；只报个数，绝不输出进程名。"""
    privacy = _dict(_dict(preview_config).get("privacy"))
    skip = privacy.get("skip_processes")
    return len(skip) if isinstance(skip, (list, tuple)) else 0


def _build_settings(
    preview_status: dict[str, Any] | None,
    preview_config: dict[str, Any] | None,
    version: str,
    platform_label: str,
) -> dict[str, Any]:
    """客户端级配置（契约 settings 字段 + 引擎/系统版本）。"""
    st = _dict(preview_status)
    pc = _dict(preview_config)
    upload = _dict(st.get("upload"))

    settings: dict[str, Any] = {}
    preview_enabled = _as_bool(_pick(st.get("enabled"), pc.get("enabled")))
    if preview_enabled is not None:
        settings["preview_enabled"] = preview_enabled

    upload_enabled = _as_bool(_pick(pc.get("upload_enabled"), upload.get("enabled")))
    settings["upload_enabled"] = (
        upload_enabled if upload_enabled is not None else DEFAULT_UPLOAD_ENABLED
    )
    images_enabled = _as_bool(
        _pick(pc.get("upload_images_enabled"), upload.get("images_enabled"))
    )
    settings["upload_images_enabled"] = (
        images_enabled if images_enabled is not None else DEFAULT_UPLOAD_IMAGES_ENABLED
    )
    quality = _text(
        _pick(pc.get("upload_image_quality"), upload.get("image_quality")), 16
    ).lower()
    settings["upload_image_quality"] = (
        quality if quality in UPLOAD_IMAGE_QUALITIES else DEFAULT_UPLOAD_IMAGE_QUALITY
    )
    settings["privacy_skip_processes"] = _privacy_skip_count(preview_config)

    capture_mode = _text(_pick(st.get("capture_mode"), pc.get("capture_mode")), 32)
    if capture_mode:
        settings["capture_mode"] = capture_mode
    interval_seconds = _as_int(_pick(st.get("interval_seconds"), pc.get("interval_seconds")))
    if interval_seconds is not None:
        settings["interval_seconds"] = interval_seconds

    # 引擎/系统版本：app_version / platform 在报文体顶层已给，这里再放一份供
    # AI 工具在 settings 摘要里直接看到（settings 是自由 JSON 对象）。
    settings["engine_version"] = _text(version, 64)
    settings["system_platform"] = platform_label
    return settings


def _trigger_values(
    preview_status: dict[str, Any] | None,
    preview_config: dict[str, Any] | None,
) -> dict[str, Any]:
    """取 OCR 触发条件三个值（运行态优先，其次预览配置）。"""
    st = _dict(preview_status)
    pc = _dict(preview_config)
    trigger = _dict(_dict(st.get("ocr")).get("trigger"))
    return {
        "mode": _text(_pick(trigger.get("mode"), pc.get("ocr_trigger_mode")), 16),
        "min_chars": _as_int(_pick(trigger.get("min_chars"), pc.get("ocr_min_chars"))),
        "min_lines": _as_int(_pick(trigger.get("min_lines"), pc.get("ocr_min_lines"))),
    }


def _trigger_mode_label(mode: str) -> str:
    if mode == "auto":
        return "自动（按条件判断）"
    if mode == "always":
        return "每帧都跑"
    return mode


def _build_rules(
    preview_status: dict[str, Any] | None,
    preview_config: dict[str, Any] | None,
) -> list[dict[str, str]]:
    """客户端级规则：OCR 触发条件的中文标签化条目。"""
    values = _trigger_values(preview_status, preview_config)
    rules: list[dict[str, str]] = []
    mode = values.get("mode") or ""
    if mode:
        rules.append(
            {
                "key": "ocr_trigger_mode",
                "label": "OCR 触发模式",
                "value": _diff_value(_trigger_mode_label(mode)),
            }
        )
    min_chars = values.get("min_chars")
    if min_chars is not None:
        value = "不按字符数判断" if min_chars <= 0 else f"{min_chars} 字符"
        rules.append({"key": "ocr_min_chars", "label": "OCR 字符数门槛", "value": value})
    min_lines = values.get("min_lines")
    if min_lines is not None:
        value = "不按行数判断" if min_lines <= 0 else f"{min_lines} 行"
        rules.append({"key": "ocr_min_lines", "label": "OCR 行数门槛", "value": value})
    return rules


# ============================================================
# 对外入口
# ============================================================


def build_snapshot(
    config: dict[str, Any] | None,
    status: dict[str, Any] | None,
    preview_status: dict[str, Any] | None,
    preview_config: dict[str, Any] | None,
    agent_id: str,
    agent_name: str,
    version: str,
    platform: str | None = None,
) -> dict[str, Any]:
    """构造 ``POST /api/clients/state`` 请求体（纯函数，无 I/O）。

    Args:
        config: 引擎采集配置（``pc_sensor_config.json`` 的内存副本）。只读取
            ``window_enabled`` / ``idle_enabled`` / ``screen_enabled`` /
            ``idle_threshold``，其它字段（server_url、token 等）绝不输出。
        status: ``SensorManager.get_status()`` 的快照（只读 running/auth_error）。
        preview_status: ``PreviewService.status()`` 的快照；None 表示预览不可用。
        preview_config: ``PreviewService.config`` 的副本；只按白名单键取值。
        agent_id: 设备标识（client_id）；空时回退设备名。
        agent_name: 设备显示名（client_name）；空时回退 client_id。
        version: 引擎版本（``pc_sensor_app.VERSION``）。
        platform: 平台文案；None 时按 ``sys.platform`` 映射（不硬编码 windows）。

    Returns:
        契约端点一的请求体字典：schema / client_type / client_id / client_name /
        app_version / platform / reported_at / sources（固定九项）/ settings / rules。
    """
    platform_label = _platform_label(platform)
    client_id = _text(agent_id, 64) or _default_device_name()
    client_name = _text(agent_name, 128) or client_id

    sources: list[dict[str, Any]] = []
    for source_id, name, group in PC_SOURCE_CATALOG:
        if source_id in BASE_SOURCE_ENABLE_KEYS:
            entry = _base_source_entry(config, status, source_id, name, group)
        else:
            entry = _preview_source_entry(
                preview_status, preview_config, source_id, name, group
            )
        sources.append(entry)

    return {
        "schema": 1,
        "client_type": "pc",
        "client_id": client_id,
        "client_name": client_name,
        "app_version": _text(version, 64),
        "platform": platform_label,
        "reported_at": datetime.now(CST).isoformat(timespec="seconds"),
        "sources": sources,
        "settings": _build_settings(preview_status, preview_config, version, platform_label),
        "rules": _build_rules(preview_status, preview_config),
    }
