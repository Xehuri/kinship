# -*- coding: utf-8 -*-
"""本地数据预览服务：事件驱动调度、同帧配对与只读快照（仅内存、默认不上传）。

采集模型（借鉴 screenpipe 的取舍，见 desktop/pc-sensor/README.md）：

- **事件驱动**：应用切换 / 窗口焦点 / 剪贴板 / 输入停顿 / 画面变化 / 空闲兜底 /
  手动。硬检查点（``app_switch`` / ``window_focus`` / ``clipboard`` / ``idle`` /
  ``manual``）不受最小间隔限制；软触发（``typing_pause`` / ``visual_change``）
  至少间隔 ``min_interval_seconds``，避免打字、动画造成采集风暴。
- **文本优先**：先读 Windows UI Automation 可访问性树；树文本"薄"、终端类
  应用或读不到树时才回退 OCR。触发条件可配置（``ocr_trigger_mode`` /
  ``ocr_min_chars`` / ``ocr_min_lines`` / ``ocr_force_processes``）：默认不按
  字符数判断（``ocr_min_chars = 0``）、非空行数少于 7 就跑 OCR
  （``ocr_min_lines = 7``），也可改成每帧都跑；未跑 OCR 的原因写入帧的
  ``ocr_skip``。
- **同帧配对**：采集前后各取一次焦点窗口，不一致就丢弃文本并在帧上标记
  ``aligned=False``，避免把上一个窗口的文字配到新窗口的截图上。
- **内容去重**：软触发的文本 hash 与上一帧相同时不写新帧，只把事件挂到上一帧
  （帧上 ``deduped_hits`` 累加），并为 30 秒级兜底帧保留时间线检查点。
- **空闲兜底双闸**：事件模式下无触发时的空闲兜底帧，要求画面变化超过
  ``min_change_ratio``（默认 0.02；设 0 等于关掉这道闸），屏不动就不落帧；
  这类兜底检查点帧也不附带截图（截图只跟窗口切换 / 焦点 / 画面变化等事件帧走，
  上传事件里写 ``image_skip`` 原因）；固定间隔模式的定时帧不是检查点，照常附图。
- **省 CPU**：调度线程每 0.5 秒 tick；快速源每 2 秒采样；画面变化探针每 3 秒抓
  一帧做 64x36 灰度差异；OCR 有最小间隔与像素指纹缓存。

预览数据默认只保存在本机内存，不上传、不落盘（只有 ``preview_config.json``
可落盘）。可选的「上传到服务器」开关（``upload_enabled``，默认关闭）打开后，
每存入一帧就把**文本与元数据**交给注入的投递回调；只有再单独打开
``upload_images_enabled``（默认关闭）才会在事件里附带一帧 JPEG 截图
（``image_mime`` / ``image_quality`` / ``image_bytes`` / ``image_base64``，
命中体积 / 队列积压规则时改为 ``image_skip``）。本包不直接依赖上报链路，
也没有任何网络客户端。
"""

import base64
import copy
import hashlib
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime
from typing import Any, Callable

from .activity import (
    ACTIVITY_RETAIN_MINUTES,
    ACTIVITY_SAMPLE_INTERVAL,
    ActivitySampler,
)
from .apps import AppTimelineTracker
from .capture import (
    DEFAULT_MIN_CHANGE_RATIO,
    FULL_MAX_WIDTH,
    FULL_QUALITY,
    THUMB_MAX_WIDTH,
    THUMB_QUALITY,
    ScreenCapturer,
)
from .clipboard import ClipboardReader
from .ocr import OCRChain, normalize_text
from .store import APP_EVENT_LIMIT, PreviewStore, normalize_instance_slug
from .uia import UiaReader
from .windows import (
    WINDOWS_LIMIT_DEFAULT,
    WINDOWS_LIMIT_MAX,
    WindowEnumerator,
)

logger = logging.getLogger("pc_sensor.preview.service")

# 预览数据隐私说明（页面横幅与状态接口共用）
PRIVACY_NOTICE = (
    "所有预览数据默认只保存在本机内存；可在设置里开启上传，开启后只上传"
    "文本与元数据（时间、触发、应用/窗口/网址、结构化文本、OCR 文本、字数、来源），"
    "默认不上传截图或缩略图；如需随帧上传截图，必须再单独开启「上传截图」（默认关闭）。"
)

# 最终文本上限（UIA 树文本 + OCR 文本再截断）
TEXT_MAX_CHARS = 4000
# 可选上传：帧文本字段各自的字符上限（与帧文本上限一致）
UPLOAD_TEXT_MAX_CHARS = TEXT_MAX_CHARS
# 可选上传：单条事件序列化（UTF-8）后的字节上限（契约 §2.2：16 KiB）
UPLOAD_EVENT_MAX_BYTES = 16 * 1024
# 可选上传截图（契约 §2.1）：质量档位 full（1280 宽 JPEG）/ thumb（800 宽缩略图）
UPLOAD_IMAGE_QUALITIES = ("full", "thumb")
# 附带截图的原始 JPEG 字节上限（契约 §2.2：1 MiB）
UPLOAD_IMAGE_MAX_BYTES = 1024 * 1024
# 上报队列待发条数门槛（契约 §2.2：超过 100 条本帧不附截图）
UPLOAD_IMAGE_PENDING_LIMIT = 100
# 含 base64 的整条事件序列化上限（契约 §2.2：2 MiB）
UPLOAD_IMAGE_EVENT_MAX_BYTES = 2 * 1024 * 1024
# 三条跳过截图规则的中文原因（契约 §2.2，文案固定，界面与后端直接展示）
IMAGE_SKIP_TOO_LARGE = "截图超过 1 MiB，本次跳过"
IMAGE_SKIP_QUEUE_BACKLOG = "上报队列积压，本次跳过截图"
IMAGE_SKIP_EVENT_TOO_LARGE = "事件体积超过 2 MiB，本次跳过截图"
# 事件模式的空闲兜底检查点帧不附截图：截图只跟窗口切换 / 焦点 / 画面变化等事件帧走
# （固定间隔模式的定时帧不是检查点，照常附图）
IMAGE_SKIP_IDLE_FRAME = "空闲兜底帧不附截图"
# UI Automation 文本少于该字符数视为"薄文本"，需要 OCR 兜底
# （旧常量，保留作 ocr_min_chars 的默认值：0 = 不按字符数判断）
MIN_UIA_CHARS = 0
# 帧上附带的结构化节点条数上限（供界面展示元素表；详情视图需要较多节点）
ELEMENTS_PREVIEW_LIMIT = 120
# OCR 最小间隔（秒）：两个触发之间太近就复用上一次结果或跳过 OCR
OCR_MIN_INTERVAL_SECONDS = 8.0
# 输入停顿判定阈值（秒）：空闲后恢复输入视为一次"打字停顿"
TYPING_PAUSE_SECONDS = 2.0
# 手动 UIA 测试返回的节点条数上限
UIA_TEST_NODE_LIMIT = 40
UIA_TEST_NODE_LIMIT_MAX = 200
# 终端类进程：可访问性树里没有正文，必须 OCR
TERMINAL_PROCESSES = frozenset(
    {
        "windowsterminal.exe",
        "cmd.exe",
        "conhost.exe",
        "powershell.exe",
        "pwsh.exe",
        "wsl.exe",
        "wezterm-gui.exe",
        "alacritty.exe",
        "mintty.exe",
        "hyper.exe",
        "conemu64.exe",
        "conemu.exe",
        "tabby.exe",
        "terminus.exe",
    }
)
# 触发原因优先级（硬检查点优先于软触发）
TRIGGER_PRIORITY = (
    "manual",
    "app_switch",
    "window_focus",
    "clipboard",
    "visual_change",
    "typing_pause",
    "idle",
)
HARD_TRIGGERS = frozenset({"app_switch", "window_focus", "clipboard", "idle", "manual"})
SOFT_TRIGGERS = frozenset({"typing_pause", "visual_change"})
CAPTURE_MODES = ("event", "interval")
# OCR 触发策略：auto 按条件判断 / always 每帧都跑（仍受引擎可用性与限流约束）
OCR_TRIGGER_MODES = ("auto", "always")

# 配置字段与默认值（字段名与预览契约一致）
DEFAULT_PREVIEW_CONFIG: dict[str, Any] = {
    "enabled": True,
    "capture_mode": "event",
    "interval_seconds": 60,
    "min_interval_seconds": 3,
    "min_change_ratio": DEFAULT_MIN_CHANGE_RATIO,
    "max_frames": 20,
    "max_clipboard": 30,
    "ocr_engine": "auto",
    "ocr_lang": "",
    "ocr_scale": 0,
    "ocr_trigger_mode": "auto",
    "ocr_min_chars": MIN_UIA_CHARS,
    "ocr_min_lines": 7,
    "ocr_force_processes": [],
    # 可选上传：默认关闭；打开后只把文本与元数据交给注入的投递回调
    "upload_enabled": False,
    # 可选上传截图：默认关闭；必须 upload_enabled 为真时才生效
    "upload_images_enabled": False,
    # 截图质量：full（1280 宽 JPEG）/ thumb（帧上 800 宽缩略图）
    "upload_image_quality": "full",
    "sources": {
        "screen": True,
        "ocr": True,
        "uia": True,
        "apps": True,
        "clipboard": False,
        "activity": True,
    },
    "privacy": {"skip_processes": []},
}
PREVIEW_SOURCE_KEYS = ("screen", "ocr", "uia", "apps", "clipboard", "activity")
OCR_ENGINE_KEYS = ("auto", "winsdk", "tesseract", "rapidocr", "off")

# 配置夹紧范围
INTERVAL_SECONDS_MIN = 5
INTERVAL_SECONDS_MAX = 600
MIN_INTERVAL_SECONDS_MIN = 1
MIN_INTERVAL_SECONDS_MAX = 60
MIN_CHANGE_RATIO_MIN = 0.0
MIN_CHANGE_RATIO_MAX = 1.0
MAX_FRAMES_MIN = 1
MAX_FRAMES_MAX = 60
MAX_CLIPBOARD_MIN = 1
MAX_CLIPBOARD_MAX = 100
OCR_SCALE_MIN = 0.0
OCR_SCALE_MAX = 3.0
OCR_LANG_MAX_CHARS = 40
# OCR 触发阈值范围（契约 §1.1）
OCR_MIN_CHARS_MIN = 0
OCR_MIN_CHARS_MAX = 4000
OCR_MIN_LINES_MIN = 0
OCR_MIN_LINES_MAX = 400
# 额外强制 OCR 的进程名单上限（契约：最多 20 项；单项长度是防御性上限）
OCR_FORCE_PROCESS_LIMIT = 20
OCR_FORCE_PROCESS_MAX_CHARS = 120
SKIP_PROCESS_LIMIT = 50
SKIP_PROCESS_MAX_CHARS = 120
# 快速源采样间隔（秒）、调度线程轮询粒度（秒）与画面变化探针间隔（秒）
FAST_TICK_SECONDS = 2.0
LOOP_WAIT_SECONDS = 0.5
VISUAL_PROBE_SECONDS = 3.0
# stop() 等待调度线程退出的最长时间（秒）
STOP_TIMEOUT = 5.0
# 帧 / 剪贴板接口的 limit 上限
FRAMES_LIMIT_MAX = 30
CLIPBOARD_LIMIT_MAX = 100
# 预览历史（preview.history）的默认 / 上限条数（契约 §1.1）
HISTORY_LIMIT_DEFAULT = 30
HISTORY_LIMIT_MAX = 60
# 摘要里的正文开头长度（列表行展示用，压成单行）
TEXT_HEAD_MAX_CHARS = 120
# preview.history 与 preview.frame 事件的摘要字段顺序（契约 §1.1 的字段在前，
# text_head / ocr_skip 是追加字段；uid 是追加的全局唯一标识）
FRAME_SUMMARY_FIELDS = (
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
)


def _now() -> datetime:
    """当前本地时间（带时区偏移）。"""
    return datetime.now().astimezone()


def _iso(moment: datetime) -> str:
    """把时间转成本地 ISO 字符串（秒级精度）。"""
    return moment.isoformat(timespec="seconds")


def _clamp_int(value: Any, minimum: int, maximum: int, fallback: int) -> int:
    """把值夹紧到整数区间；非法值返回 fallback。"""
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return int(fallback)
    return max(int(minimum), min(int(maximum), number))


def _clamp_float(value: Any, minimum: float, maximum: float, fallback: float) -> float:
    """把值夹紧到浮点区间；非法值返回 fallback。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(fallback)
    if number != number:  # NaN
        return float(fallback)
    return max(float(minimum), min(float(maximum), number))


def _safe_available(provider: Any) -> bool:
    """安全读取提供方 available（异常视为不可用）。"""
    try:
        return bool(provider.available)
    except Exception:  # noqa: BLE001 - 状态读取失败不影响主流程
        return False


def _safe_detail(provider: Any) -> str:
    """安全读取提供方的中文原因说明。"""
    try:
        return str(getattr(provider, "detail", "") or "")
    except Exception:  # noqa: BLE001 - 说明读取失败不影响主流程
        return ""


def _text_hash(text: str) -> str:
    """文本内容指纹（规范化后 sha1 前 16 位）；空文本返回空串。"""
    normalized = normalize_text(text or "")
    if not normalized:
        return ""
    return hashlib.sha1(normalized.encode("utf-8", "replace")).hexdigest()[:16]


def text_head(text: Any, limit: int = TEXT_HEAD_MAX_CHARS) -> str:
    """把正文压成一行摘要：换行与连续空白压成单空格，最多 limit 个字符。"""
    collapsed = " ".join(str(text or "").split())
    return collapsed[: max(0, int(limit))]


def frame_summary(frame: dict[str, Any]) -> dict[str, Any]:
    """把完整帧压成摘要（``preview.history`` 条目 / ``preview.frame`` 事件 data）。

    字段与顺序见契约 §1.1：不含 ``thumb`` / ``text`` / ``ocr.text`` /
    ``elements_preview``，也不含以下划线开头的内部字段。``text_head`` 是追加
    字段（正文前 120 字，压成单行）。缺失字段一律降级为空串或 0（旧帧不崩）。
    """
    payload = frame if isinstance(frame, dict) else {}
    uia = payload.get("uia")
    ocr = payload.get("ocr")
    uia_info = uia if isinstance(uia, dict) else {}
    ocr_info = ocr if isinstance(ocr, dict) else {}
    return {
        "id": str(payload.get("id") or ""),
        "uid": str(payload.get("uid") or ""),
        "ts": str(payload.get("ts") or ""),
        "trigger": str(payload.get("trigger") or ""),
        "trigger_detail": str(payload.get("trigger_detail") or ""),
        "process": str(payload.get("process") or ""),
        "title": str(payload.get("title") or ""),
        "text_source": str(payload.get("text_source") or ""),
        "text_chars": _clamp_int(payload.get("text_chars"), 0, 2**31 - 1, 0),
        "ocr_engine": str(ocr_info.get("engine") or ""),
        "ocr_chars": _clamp_int(ocr_info.get("chars"), 0, 2**31 - 1, 0),
        "ocr_ms": _clamp_int(ocr_info.get("ms"), 0, 2**31 - 1, 0),
        "elements": _clamp_int(uia_info.get("elements"), 0, 2**31 - 1, 0),
        "aligned": bool(payload.get("aligned", True)),
        "deduped_hits": _clamp_int(payload.get("deduped_hits"), 0, 2**31 - 1, 0),
        "text_head": text_head(payload.get("text")),
        "ocr_skip": str(payload.get("ocr_skip") or ""),
    }


def _event_size(event: dict[str, Any]) -> int:
    """事件序列化后的 UTF-8 字节数（契约 §2.2 的 16 KiB 口径）。"""
    try:
        return len(json.dumps(event, ensure_ascii=False).encode("utf-8"))
    except Exception:  # noqa: BLE001 - 序列化失败按超限处理
        return UPLOAD_EVENT_MAX_BYTES + 1


def _fit_upload_event(event: dict[str, Any]) -> dict[str, Any]:
    """把上传事件收到 16 KiB 以内（契约 §2.2）。

    正文先各自按 ``UPLOAD_TEXT_MAX_CHARS``（4000 字）截断；若序列化后仍超过
    ``UPLOAD_EVENT_MAX_BYTES``（16 KiB，中文正文按 UTF-8 三字节计很容易超），
    再按 3/4 逐轮收缩正文，并把 ``payload.truncated`` 置 true。
    """
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return event
    text = str(payload.get("text") or "")
    ocr_text = str(payload.get("ocr_text") or "")
    text_cap = min(len(text), UPLOAD_TEXT_MAX_CHARS)
    ocr_cap = min(len(ocr_text), UPLOAD_TEXT_MAX_CHARS)
    payload["text"] = text[:text_cap]
    payload["ocr_text"] = ocr_text[:ocr_cap]
    payload["text_chars"] = len(payload["text"])
    while _event_size(event) > UPLOAD_EVENT_MAX_BYTES and (text_cap or ocr_cap):
        text_cap = int(text_cap * 3 / 4)
        ocr_cap = int(ocr_cap * 3 / 4)
        payload["text"] = text[:text_cap]
        payload["ocr_text"] = ocr_text[:ocr_cap]
        payload["text_chars"] = len(payload["text"])
        payload["truncated"] = True
    # 元数据本身异常大时的兜底（窗口标题 / 网址 / 触发细节都有上限）
    for field, limit in (("title", 512), ("url", 512), ("trigger_detail", 256)):
        if _event_size(event) <= UPLOAD_EVENT_MAX_BYTES:
            break
        value = str(payload.get(field) or "")
        if len(value) > limit:
            payload[field] = value[:limit]
            payload["truncated"] = True
    return event


def _event_hms(ts: str, fallback: datetime) -> str:
    """从帧 ts 取 ``HH:MM:SS``（与上报事件的 ``t`` 字段同口径）；解析失败用当前时间。"""
    try:
        return datetime.fromisoformat(str(ts or "")).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return fallback.strftime("%H:%M:%S")


def _image_quality(value: Any) -> str:
    """归一化截图质量：``full`` / ``thumb``；非法值回退默认 ``full``（契约 §2.1）。"""
    quality = str(value or "").strip().lower()
    return (
        quality
        if quality in UPLOAD_IMAGE_QUALITIES
        else DEFAULT_PREVIEW_CONFIG["upload_image_quality"]
    )


def _thumb_jpeg_bytes(frame: dict[str, Any]) -> bytes:
    """从帧上的缩略图 data URL 取出 JPEG 原始字节（格式不符或解码失败返回空）。"""
    data_url = str(frame.get("thumb") or "")
    prefix = "data:image/jpeg;base64,"
    if not data_url.startswith(prefix):
        return b""
    try:
        return base64.b64decode(data_url[len(prefix):], validate=False)
    except Exception:  # noqa: BLE001 - 缩略图损坏视为本帧没有截图
        return b""


def _image_jpeg_bytes(
    frame: dict[str, Any],
    full_jpeg: Any,
    quality: Any,
) -> bytes:
    """取本帧要附带的 JPEG 原始字节（契约 §2.2）。

    ``full`` 用采集时编码的整图 JPEG（``FULL_MAX_WIDTH`` / ``FULL_QUALITY``）；
    ``thumb`` 用帧上缩略图 data URL 解码出的 JPEG（与缩略图逐字节一致）。
    缺少对应数据时返回空字节串，调用方按「本帧没有截图」处理。
    """
    if _image_quality(quality) == "thumb":
        return _thumb_jpeg_bytes(frame)
    if isinstance(full_jpeg, (bytes, bytearray, memoryview)):
        return bytes(full_jpeg)
    return b""


def _strip_upload_image(payload: dict[str, Any]) -> None:
    """移除 payload 上的截图字段（事件体积超过 2 MiB 时回退用）。"""
    for key in ("image_mime", "image_quality", "image_bytes", "image_base64"):
        payload.pop(key, None)


def _attach_upload_image(
    event: dict[str, Any],
    frame: dict[str, Any],
    *,
    full_jpeg: Any,
    quality: Any,
    pending: Any,
) -> dict[str, Any]:
    """按契约 §2.2 给上传事件附加截图字段；命中跳过规则时只写 ``image_skip``。

    跳过规则按契约顺序求值，命中即停：

    1. 原始 JPEG 字节 > 1 MiB → ``截图超过 1 MiB，本次跳过``；
    2. 上报队列待发条数 > 100 → ``上报队列积压，本次跳过截图``；
    3. 含 base64 的整条事件序列化 > 2 MiB → ``事件体积超过 2 MiB，本次跳过截图``。

    本帧没有可用 JPEG（``full`` 却没给整图、缩略图缺失）时不附图片也不写
    ``image_skip``，保持上一轮的纯文本载荷。
    """
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return event
    image_bytes = _image_jpeg_bytes(frame, full_jpeg, quality)
    if not image_bytes:
        return event
    if len(image_bytes) > UPLOAD_IMAGE_MAX_BYTES:
        payload["image_skip"] = IMAGE_SKIP_TOO_LARGE
        return event
    if _clamp_int(pending, 0, 2**31 - 1, 0) > UPLOAD_IMAGE_PENDING_LIMIT:
        payload["image_skip"] = IMAGE_SKIP_QUEUE_BACKLOG
        return event
    payload["image_mime"] = "image/jpeg"
    payload["image_quality"] = _image_quality(quality)
    payload["image_bytes"] = len(image_bytes)
    payload["image_base64"] = base64.b64encode(image_bytes).decode("ascii")
    if _event_size(event) > UPLOAD_IMAGE_EVENT_MAX_BYTES:
        _strip_upload_image(payload)
        payload["image_skip"] = IMAGE_SKIP_EVENT_TOO_LARGE
    return event


def build_upload_event(
    frame: dict[str, Any],
    *,
    at: datetime | None = None,
    full_jpeg: Any = None,
    images_enabled: bool = False,
    image_quality: Any = "full",
    pending: Any = 0,
) -> dict[str, Any]:
    """把一帧预览记录压成上传事件（契约 §2.2：文本 + 元数据，可选一帧截图）。

    Args:
        frame: ``_capture_screen`` 存入的完整帧记录（含缩略图与文本）。
        at: 事件时刻兜底（帧 ts 不可解析时用于 ``t``）。
        full_jpeg: 采集时编码的整图 JPEG 字节（``full`` 质量用）。
        images_enabled: 是否附带截图；``False`` 时保持上一轮的纯文本载荷。
        image_quality: ``full``（整图 JPEG）/ ``thumb``（帧上缩略图）。
        pending: 上报队列待发条数（组合根提供的统计；缺省 0）。

    Returns:
        ``{"type": "pc_preview", "t": "HH:MM:SS", "t_iso": "<帧 ts>", "payload": {...}}``。
        未附图时 payload 只有文本与元数据（不含 ``thumb`` / JPEG / base64 图像）；
        ``frame_id`` 是帧的全局唯一 ``uid``（旧帧缺失时回退短号），``frame_local_id``
        是会话内短号（``f12``）；``text`` 与 ``ocr_text`` 各不超过 4000 字，文本部分
        序列化后不超过 16 KiB。附图时 payload 追加 ``image_mime`` / ``image_quality`` /
        ``image_bytes`` / ``image_base64``，命中跳过规则时改为只写 ``image_skip``（中文原因）。
    """
    record = frame if isinstance(frame, dict) else {}
    uia = record.get("uia")
    ocr = record.get("ocr")
    uia_info = uia if isinstance(uia, dict) else {}
    ocr_info = ocr if isinstance(ocr, dict) else {}
    moment = at if at is not None else _now()
    payload: dict[str, Any] = {
        # 上传载荷用全局唯一 uid（旧帧没有 uid 时回退短号），短号另开一栏便于对照
        "frame_id": str(record.get("uid") or record.get("id") or ""),
        "frame_local_id": str(record.get("id") or ""),
        "ts": str(record.get("ts") or ""),
        "process": str(record.get("process") or ""),
        "title": str(record.get("title") or ""),
        "url": str(uia_info.get("url") or ""),
        "trigger": str(record.get("trigger") or ""),
        "trigger_detail": str(record.get("trigger_detail") or ""),
        "text_source": str(record.get("text_source") or ""),
        "text": str(record.get("text") or ""),
        "text_chars": _clamp_int(record.get("text_chars"), 0, 2**31 - 1, 0),
        "ocr_engine": str(ocr_info.get("engine") or ""),
        "ocr_text": str(ocr_info.get("text") or ""),
        "ocr_ms": _clamp_int(ocr_info.get("ms"), 0, 2**31 - 1, 0),
        "ocr_skip": str(record.get("ocr_skip") or ""),
        "elements": _clamp_int(uia_info.get("elements"), 0, 2**31 - 1, 0),
        "change_ratio": _clamp_float(record.get("change_ratio"), 0.0, 1.0, 0.0),
        "aligned": bool(record.get("aligned", True)),
        "deduped_hits": _clamp_int(record.get("deduped_hits"), 0, 2**31 - 1, 0),
        "width": _clamp_int(record.get("width"), 0, 2**31 - 1, 0),
        "height": _clamp_int(record.get("height"), 0, 2**31 - 1, 0),
        "truncated": False,
    }
    event = {
        "type": "pc_preview",
        "t": _event_hms(payload["ts"], moment),
        "t_iso": payload["ts"] or _iso(moment),
        "payload": payload,
    }
    event = _fit_upload_event(event)
    if not images_enabled:
        return event
    return _attach_upload_image(
        event,
        record,
        full_jpeg=full_jpeg,
        quality=image_quality,
        pending=pending,
    )


def _normalize_skip_processes(raw: Any) -> list[str]:
    """归一化隐私进程名单：去空白、去重、限长限数量。"""
    if not isinstance(raw, (list, tuple)):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        name = str(item or "").strip()
        if not name or len(name) > SKIP_PROCESS_MAX_CHARS:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(name)
        if len(result) >= SKIP_PROCESS_LIMIT:
            break
    return result


def _normalize_force_processes(raw: Any) -> list[str]:
    """归一化强制 OCR 进程名单：去空白、转小写、去重、限长限数量。"""
    if not isinstance(raw, (list, tuple)):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        name = item.strip().lower()
        if not name or len(name) > OCR_FORCE_PROCESS_MAX_CHARS:
            continue
        if name in seen:
            continue
        seen.add(name)
        result.append(name)
        if len(result) >= OCR_FORCE_PROCESS_LIMIT:
            break
    return result


def _ocr_rate_limit_skip_reason() -> str:
    """8 秒限流导致本帧没跑 OCR 的中文原因（数值取实际限流常量）。"""
    return f"OCR 限流：距上次识别不足 {OCR_MIN_INTERVAL_SECONDS:g} 秒，本帧跳过"


def _process_name(process: Any) -> str:
    """取进程 basename 并转小写（兼容 Windows 反斜杠路径）。"""
    text = str(process or "").replace("\\", "/").strip()
    return os.path.basename(text).strip().lower()


def _source_entry(
    enabled: Any,
    available: bool,
    engine: str | None = None,
    detail: str = "",
) -> dict[str, Any]:
    """构造 status.sources 里的单个数据源条目。"""
    entry: dict[str, Any] = {
        "enabled": bool(enabled),
        "available": bool(available),
    }
    if engine is not None:
        entry["engine"] = str(engine or "") if available else ""
    entry["detail"] = str(detail or "") or ("" if enabled else "已关闭")
    return entry


def _normalize_config(raw: Any) -> dict[str, Any]:
    """把任意来源的配置归一化为完整合法配置（缺失字段用默认值）。"""
    config = copy.deepcopy(DEFAULT_PREVIEW_CONFIG)
    if not isinstance(raw, dict):
        return config
    if "enabled" in raw:
        config["enabled"] = bool(raw.get("enabled"))
    if "upload_enabled" in raw:
        config["upload_enabled"] = bool(raw.get("upload_enabled"))
    if "upload_images_enabled" in raw:
        config["upload_images_enabled"] = bool(raw.get("upload_images_enabled"))
    config["upload_image_quality"] = _image_quality(raw.get("upload_image_quality"))
    mode = str(raw.get("capture_mode") or "").strip().lower()
    config["capture_mode"] = mode if mode in CAPTURE_MODES else DEFAULT_PREVIEW_CONFIG["capture_mode"]
    config["interval_seconds"] = _clamp_int(
        raw.get("interval_seconds"),
        INTERVAL_SECONDS_MIN,
        INTERVAL_SECONDS_MAX,
        DEFAULT_PREVIEW_CONFIG["interval_seconds"],
    )
    config["min_interval_seconds"] = _clamp_int(
        raw.get("min_interval_seconds"),
        MIN_INTERVAL_SECONDS_MIN,
        MIN_INTERVAL_SECONDS_MAX,
        DEFAULT_PREVIEW_CONFIG["min_interval_seconds"],
    )
    config["min_change_ratio"] = _clamp_float(
        raw.get("min_change_ratio"),
        MIN_CHANGE_RATIO_MIN,
        MIN_CHANGE_RATIO_MAX,
        DEFAULT_PREVIEW_CONFIG["min_change_ratio"],
    )
    config["max_frames"] = _clamp_int(
        raw.get("max_frames"),
        MAX_FRAMES_MIN,
        MAX_FRAMES_MAX,
        DEFAULT_PREVIEW_CONFIG["max_frames"],
    )
    config["max_clipboard"] = _clamp_int(
        raw.get("max_clipboard"),
        MAX_CLIPBOARD_MIN,
        MAX_CLIPBOARD_MAX,
        DEFAULT_PREVIEW_CONFIG["max_clipboard"],
    )
    engine = str(raw.get("ocr_engine") or "").strip().lower()
    config["ocr_engine"] = engine if engine in OCR_ENGINE_KEYS else DEFAULT_PREVIEW_CONFIG["ocr_engine"]
    config["ocr_lang"] = str(raw.get("ocr_lang") or "").strip()[:OCR_LANG_MAX_CHARS]
    config["ocr_scale"] = _clamp_float(
        raw.get("ocr_scale"),
        OCR_SCALE_MIN,
        OCR_SCALE_MAX,
        DEFAULT_PREVIEW_CONFIG["ocr_scale"],
    )
    trigger_mode = str(raw.get("ocr_trigger_mode") or "").strip().lower()
    config["ocr_trigger_mode"] = (
        trigger_mode
        if trigger_mode in OCR_TRIGGER_MODES
        else DEFAULT_PREVIEW_CONFIG["ocr_trigger_mode"]
    )
    config["ocr_min_chars"] = _clamp_int(
        raw.get("ocr_min_chars"),
        OCR_MIN_CHARS_MIN,
        OCR_MIN_CHARS_MAX,
        DEFAULT_PREVIEW_CONFIG["ocr_min_chars"],
    )
    config["ocr_min_lines"] = _clamp_int(
        raw.get("ocr_min_lines"),
        OCR_MIN_LINES_MIN,
        OCR_MIN_LINES_MAX,
        DEFAULT_PREVIEW_CONFIG["ocr_min_lines"],
    )
    config["ocr_force_processes"] = _normalize_force_processes(
        raw.get("ocr_force_processes")
    )
    raw_sources = raw.get("sources")
    if isinstance(raw_sources, dict):
        for key in PREVIEW_SOURCE_KEYS:
            if key in raw_sources:
                config["sources"][key] = bool(raw_sources[key])
    raw_privacy = raw.get("privacy")
    if isinstance(raw_privacy, dict) and "skip_processes" in raw_privacy:
        config["privacy"]["skip_processes"] = _normalize_skip_processes(
            raw_privacy.get("skip_processes")
        )
    return config


class PreviewService:
    """本地数据预览服务（幂等 start/stop，线程安全快照）。"""

    def __init__(
        self,
        config_path: str,
        *,
        instance_id: str = "",
        capturer: Any | None = None,
        ocr_chain: Any | None = None,
        clipboard: Any | None = None,
        activity: Any | None = None,
        apps: Any | None = None,
        uia: Any | None = None,
        windows: Any | None = None,
        on_frame: Callable[[dict[str, Any]], None] | None = None,
        upload_sink: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        """创建服务但不启动调度线程。

        Args:
            config_path: preview_config.json 路径；空串表示不持久化。
            instance_id: 桌面端写入的实例标识（``config.json`` 的 ``instance_id``）；
                只取前 8 位 slug（小写字母 / 数字）作帧 uid 前缀，空则回退 ``local``。
            capturer / ocr_chain / clipboard / activity / apps / uia: 可注入替身
                （测试用），默认使用真实平台实现。
            windows: 窗口枚举器替身（``preview.windows`` 用），缺省用 Windows 实现。
            on_frame: 新帧存入后的回调（事件推送用）；只接收摘要，异常会被吞掉。
            upload_sink: 可选上传的投递回调（组合根注入）；只在
                ``upload_enabled`` 为真且成功存入新帧后调用，参数是上传事件
                dict。返回 ``False`` 视为入队失败，抛异常只记日志。
        """
        self._config_path = str(config_path or "")
        self._lock = threading.RLock()
        self._config = self._load_config()
        self._store = PreviewStore(
            max_frames=self._config["max_frames"],
            max_clipboard=self._config["max_clipboard"],
            instance_slug=normalize_instance_slug(instance_id),
        )
        self._capturer = capturer if capturer is not None else ScreenCapturer()
        self._ocr = ocr_chain if ocr_chain is not None else OCRChain()
        self._clipboard = clipboard if clipboard is not None else ClipboardReader()
        self._activity = activity if activity is not None else ActivitySampler()
        self._apps = apps if apps is not None else AppTimelineTracker()
        self._uia = uia if uia is not None else UiaReader()
        self._windows = windows if windows is not None else WindowEnumerator()
        self._frame_listener = on_frame
        self._upload_sink = upload_sink
        self._upload_status_provider: Callable[[], dict[str, Any]] | None = None
        # 可选上传统计（本次进程启动以来累计；关闭开关时保留，供界面回显）
        self._upload_delivered = 0
        self._upload_last_delivered_at = ""
        # 其中「附带截图且投递成功」的帧数（契约 §2.3）
        self._upload_images_delivered = 0
        self._upload_last_image_delivered_at = ""
        self._upload_error = ""
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        # 采集与探针基线
        self._last_image: Any = None
        self._last_probe_image: Any = None
        self._last_probe_ratio = 0.0
        self._last_text_hash = ""
        self._last_screen_error = ""
        # 最近一次采集未保存新帧的中文原因（preview.capture 用）
        self._last_capture_error = ""
        # 调度时间戳（monotonic 秒）
        self._last_fast_poll = 0.0
        self._last_probe_at = 0.0
        self._last_capture_at = 0.0
        self._last_ocr_at = 0.0
        # 待处理触发（名称 -> 细节说明）
        self._pending: dict[str, str] = {}
        # 快速源上一次采样（用于切换 / 焦点 / 停顿判定）
        self._last_app_key: tuple[str, str] | None = None
        self._last_idle_seconds = 0.0
        # OCR 像素指纹缓存
        self._ocr_cache_key = ""
        self._ocr_cache_result: Any = None
        self._last_ocr_error = ""
        # 最近一次 UIA 读取摘要（状态页展示）
        self._last_uia: dict[str, Any] | None = None
        self._apply_selected_engine()

    # ---- 配置 ----

    def _load_config(self) -> dict[str, Any]:
        """读取预览配置；缺失或损坏时回退默认配置（不主动创建文件）。"""
        if not self._config_path:
            return copy.deepcopy(DEFAULT_PREVIEW_CONFIG)
        try:
            if os.path.exists(self._config_path):
                with open(self._config_path, "r", encoding="utf-8") as file:
                    return _normalize_config(json.load(file))
        except Exception as e:  # noqa: BLE001 - 配置损坏时回退默认
            logger.warning("读取预览配置失败，使用默认配置: %s", e)
        return copy.deepcopy(DEFAULT_PREVIEW_CONFIG)

    def _save_config(self, config: dict[str, Any]) -> bool:
        """原子写入预览配置（同目录 tmp + os.replace）。"""
        if not self._config_path:
            return False
        directory = os.path.dirname(os.path.abspath(self._config_path))
        temp_path = f"{self._config_path}.tmp"
        try:
            os.makedirs(directory, exist_ok=True)
            with open(temp_path, "w", encoding="utf-8") as file:
                json.dump(config, file, ensure_ascii=False, indent=2)
            os.replace(temp_path, self._config_path)
            return True
        except Exception as e:  # noqa: BLE001 - 写盘失败不影响内存配置生效
            logger.warning("保存预览配置失败: %s", e)
            try:
                os.remove(temp_path)
            except OSError:
                pass
            return False

    @property
    def config(self) -> dict[str, Any]:
        """当前配置副本。"""
        with self._lock:
            return copy.deepcopy(self._config)

    def _apply_selected_engine(self) -> None:
        """把配置里的 OCR 引擎选择同步给 OCR 链（失败只记日志）。"""
        setter = getattr(self._ocr, "set_selected", None)
        if not callable(setter):
            return
        try:
            setter(str(self._config.get("ocr_engine") or "auto"))
        except Exception as e:  # noqa: BLE001 - 引擎选择失败不影响采集
            logger.warning("应用 OCR 引擎选择失败: %s", e)

    def update_config(self, data: dict[str, Any]) -> dict[str, Any]:
        """更新并持久化预览配置（夹紧后生效），返回新配置副本。"""
        payload = data if isinstance(data, dict) else {}
        with self._lock:
            merged = copy.deepcopy(self._config)
            for key in (
                "enabled",
                "capture_mode",
                "interval_seconds",
                "min_interval_seconds",
                "min_change_ratio",
                "max_frames",
                "max_clipboard",
                "ocr_engine",
                "ocr_lang",
                "ocr_scale",
                "ocr_trigger_mode",
                "ocr_min_chars",
                "ocr_min_lines",
                "ocr_force_processes",
                "upload_enabled",
                "upload_images_enabled",
                "upload_image_quality",
            ):
                if key in payload:
                    merged[key] = payload[key]
            raw_sources = payload.get("sources")
            if isinstance(raw_sources, dict):
                merged.setdefault("sources", {})
                for key in PREVIEW_SOURCE_KEYS:
                    if key in raw_sources:
                        merged["sources"][key] = raw_sources[key]
            raw_privacy = payload.get("privacy")
            if isinstance(raw_privacy, dict) and "skip_processes" in raw_privacy:
                merged.setdefault("privacy", {})
                merged["privacy"]["skip_processes"] = raw_privacy.get("skip_processes")
            normalized = _normalize_config(merged)
            self._config = normalized
            self._store.set_limits(
                max_frames=normalized["max_frames"],
                max_clipboard=normalized["max_clipboard"],
            )
            self._apply_selected_engine()
            if not self._save_config(normalized):
                logger.warning("预览配置未写入磁盘，仅在本次运行内生效")
        return copy.deepcopy(normalized)

    # ---- 生命周期 ----

    @property
    def running(self) -> bool:
        """调度线程是否在运行。"""
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self) -> bool:
        """启动调度线程（幂等）；已在运行时返回 False。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._run_loop,
                name="preview-loop",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        logger.info("本地数据预览服务已启动（配置: %s）", self._config_path or "内存")
        return True

    def stop(self) -> bool:
        """停止调度线程（幂等）；返回本次是否停止了一个已启动的服务。"""
        with self._lock:
            thread = self._thread
            self._thread = None
            self._stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=STOP_TIMEOUT)
        self._close_provider(self._capturer, "截屏后端")
        self._close_provider(self._uia, "UI Automation")
        self._close_provider(self._ocr, "OCR 引擎")
        if thread is not None:
            logger.info("本地数据预览服务已停止")
        return thread is not None

    def _close_provider(self, provider: Any, label: str) -> None:
        """释放提供方资源（幂等，异常只记日志）。"""
        closer = getattr(provider, "close", None)
        if not callable(closer):
            return
        try:
            closer()
        except Exception as e:  # noqa: BLE001 - 关闭失败不影响退出
            logger.info("关闭%s失败: %s", label, e)

    # ---- 调度 ----

    def _run_loop(self) -> None:
        """单线程调度循环；整体异常保护，不外溢到主程序。"""
        while not self._stop_event.is_set():
            try:
                self._tick_once()
            except Exception as e:  # noqa: BLE001 - 预览异常绝不影响采集端
                logger.warning("本地数据预览调度异常: %s", e)
            if self._stop_event.wait(LOOP_WAIT_SECONDS):
                break
        logger.info("本地数据预览循环已退出")

    def _tick_once(self) -> None:
        """按事件驱动 / 固定间隔两种模式执行一次调度。"""
        with self._lock:
            config = copy.deepcopy(self._config)
        if not config.get("enabled"):
            return
        now = time.monotonic()
        if now - self._last_fast_poll >= FAST_TICK_SECONDS:
            self._last_fast_poll = now
            self._poll_fast(config)
        if config.get("capture_mode") == "interval":
            interval = float(config.get("interval_seconds") or 60)
            if now - self._last_capture_at >= interval:
                self._capture_screen(config, "idle", "固定间隔采集")
            return
        probe_image = self._probe_visual(config, now)
        trigger = self._next_trigger(config, now)
        # 兜底帧单独标出来：只有它要求画面变化（避免屏幕不动也按间隔落帧）
        checkpoint = trigger is None and now - self._last_capture_at >= float(
            config.get("interval_seconds") or 60
        )
        if checkpoint:
            trigger = ("idle", "空闲兜底")
        if trigger is None:
            return
        self._capture_screen(
            config,
            trigger[0],
            trigger[1],
            image=probe_image,
            require_change=checkpoint,
        )

    def _sources(self, config: dict[str, Any]) -> dict[str, Any]:
        """读取配置里的数据源开关字典。"""
        sources = config.get("sources")
        return sources if isinstance(sources, dict) else {}

    def _probe_visual(self, config: dict[str, Any], now: float) -> Any:
        """每 3 秒抓一帧做画面变化探针；变化超阈值时登记软触发并返回该帧。"""
        sources = self._sources(config)
        if not sources.get("screen"):
            return None
        if now - self._last_probe_at < VISUAL_PROBE_SECONDS:
            return None
        self._last_probe_at = now
        if not _safe_available(self._capturer):
            return None
        try:
            image = self._capturer.grab()
        except Exception as e:  # noqa: BLE001 - 探针失败不影响后续调度
            self._note_screen_failure(f"截屏异常: {e}")
            return None
        if image is None:
            self._note_screen_failure("未获取到屏幕图像")
            return None
        ratio = ScreenCapturer.change_ratio(self._last_probe_image, image)
        self._last_probe_ratio = float(ratio)
        threshold = float(config.get("min_change_ratio", DEFAULT_MIN_CHANGE_RATIO))
        if self._last_probe_image is not None and ratio >= threshold:
            self._queue_trigger("visual_change", f"画面变化 {ratio:.3f}")
        self._last_probe_image = image
        return image

    def _queue_trigger(self, name: str, detail: str = "") -> None:
        """登记一个待采集触发（同一名称保留最新细节）。"""
        if not name:
            return
        self._pending[name] = str(detail or "")

    def _next_trigger(self, config: dict[str, Any], now: float) -> tuple[str, str] | None:
        """按优先级取一个待处理触发；软触发受最小采集间隔限制。"""
        if not self._pending:
            return None
        min_interval = float(config.get("min_interval_seconds") or 0)
        for name in TRIGGER_PRIORITY:
            if name not in self._pending:
                continue
            if name in SOFT_TRIGGERS and (now - self._last_capture_at) < min_interval:
                continue
            detail = self._pending.pop(name)
            return name, detail
        return None

    # ---- 快速源 ----

    def _poll_fast(self, config: dict[str, Any]) -> None:
        """采样 activity / apps / clipboard，单个源失败不影响其他源。"""
        sources = self._sources(config)
        if sources.get("apps") and _safe_available(self._apps):
            try:
                self._poll_apps()
            except Exception as e:  # noqa: BLE001 - 单个源失败不中断调度
                logger.warning("前台应用采样失败: %s", e)
        if sources.get("activity") and _safe_available(self._activity):
            try:
                self._poll_activity()
            except Exception as e:  # noqa: BLE001
                logger.warning("输入活跃度采样失败: %s", e)
        if sources.get("clipboard") and _safe_available(self._clipboard):
            try:
                self._poll_clipboard()
            except Exception as e:  # noqa: BLE001
                logger.warning("剪贴板采样失败: %s", e)

    def _poll_apps(self) -> None:
        """采样一次前台窗口：累计时长、写入切换事件并登记切换 / 焦点触发。"""
        result = self._apps.poll()
        for delta in result.get("elapsed") or []:
            self._store.add_app_seconds(
                str(delta.get("process") or ""),
                str(delta.get("title") or ""),
                float(delta.get("seconds") or 0.0),
            )
        event = result.get("event")
        if isinstance(event, dict):
            self._store.add_app_event(event)
        current = result.get("current")
        if not isinstance(current, dict):
            try:
                current = self._apps.current()
            except Exception:  # noqa: BLE001 - 当前窗口读取失败按无窗口处理
                current = None
        if not isinstance(current, dict):
            return
        process = str(current.get("process") or "")
        title = str(current.get("title") or "")
        key = (process, title)
        previous = self._last_app_key
        self._last_app_key = key
        if previous is None:
            return
        if process != previous[0]:
            self._queue_trigger(
                "app_switch",
                f"{previous[0] or '未知'} → {process or '未知'}",
            )
        elif title != previous[1]:
            self._queue_trigger("window_focus", title[:120])

    def _poll_activity(self) -> None:
        """采样一次输入活跃度：累加分钟桶，并在空闲恢复时登记输入停顿触发。"""
        sample = self._activity.sample()
        idle_seconds = float(sample.get("idle_seconds") or 0.0)
        self._store.set_idle_seconds(idle_seconds)
        if sample.get("active"):
            self._store.add_activity(
                str(sample.get("minute") or ""),
                float(getattr(self._activity, "interval_seconds", ACTIVITY_SAMPLE_INTERVAL)),
            )
            if self._last_idle_seconds >= TYPING_PAUSE_SECONDS:
                self._queue_trigger(
                    "typing_pause",
                    f"输入恢复（此前空闲 {int(self._last_idle_seconds)} 秒）",
                )
        self._last_idle_seconds = idle_seconds

    def _poll_clipboard(self) -> None:
        """采样一次剪贴板，有新文本时写入存储并登记剪贴板触发。"""
        item = self._clipboard.poll()
        if not item:
            return
        chars = int(item.get("chars") or 0)
        self._store.add_clipboard(
            {
                "ts": _iso(_now()),
                "chars": chars,
                "truncated": bool(item.get("truncated")),
                "text": str(item.get("text") or ""),
            }
        )
        self._queue_trigger("clipboard", f"剪贴板新增 {chars} 字符")

    # ---- 采集 ----

    def poll_once(self) -> None:
        """手动触发一次快速源采样（activity / apps / clipboard）。"""
        with self._lock:
            config = copy.deepcopy(self._config)
        self._poll_fast(config)

    def capture_once(self, trigger: str = "manual", detail: str = "") -> bool:
        """手动触发一次屏幕采集（含 UIA / OCR），返回是否保存了新帧。"""
        with self._lock:
            config = copy.deepcopy(self._config)
        frame_id = self._capture_screen(
            config, str(trigger or "manual"), str(detail or "")
        )
        return bool(frame_id)

    def capture_now(self) -> dict[str, Any]:
        """立即采集一帧（trigger 固定 ``manual``，契约 §1.3）。

        Returns:
            ``{"ok": bool, "id": str, "reason": str}``；失败时 ``id`` 为空串，
            ``reason`` 是可直接展示的中文原因（未启用 / 屏幕源关闭 / 隐私进程
            命中 / 截屏失败等）。
        """
        with self._lock:
            config = copy.deepcopy(self._config)
        if not config.get("enabled"):
            return {"ok": False, "id": "", "reason": "本地数据预览未启用"}
        frame_id = self._capture_screen(config, "manual", "手动采集")
        if frame_id:
            return {"ok": True, "id": frame_id, "reason": ""}
        return {
            "ok": False,
            "id": "",
            "reason": self._last_capture_error or "本次采集未产生新帧",
        }

    def _capture_failed(self, reason: str, *, log: bool = False) -> str:
        """记录本次采集未出帧的中文原因，返回空帧 id。"""
        self._last_capture_error = str(reason or "")
        if log:
            self._note_screen_failure(self._last_capture_error)
        return ""

    def _capture_screen(
        self,
        config: dict[str, Any],
        trigger: str,
        detail: str = "",
        image: Any = None,
        require_change: bool = False,
    ) -> str:
        """采集一帧：隐私门 -> 同帧配对 -> UIA/OCR -> 去重 -> 存内存。

        ``require_change=True`` 时（只用于空闲兜底帧）在隐私门之后、读 UIA 之前
        多一道画面变化闸：变化量低于 ``min_change_ratio`` 就跳过本次落帧。跳过时
        只推进 ``_last_capture_at``（避免调度线程每 0.5 秒 tick 反复抓屏），
        **不更新** ``_last_image``（变化量按「最后一帧已落盘的画面」累计，慢变化
        最终仍会超过阈值落一帧）、**不更新** ``_last_text_hash``、**不清空**
        ``_pending``（不吞掉被最小间隔挡住的软触发）。该标记同时透传给上传投递，
        兜底检查点帧不附图（固定间隔模式的定时帧不受影响）。

        Returns:
            新帧 id；未保存新帧时返回空串，中文原因写入 ``_last_capture_error``。
        """
        sources = self._sources(config)
        if not sources.get("screen"):
            return self._capture_failed("屏幕帧数据源已关闭")
        capturer = self._capturer
        if not _safe_available(capturer):
            return self._capture_failed(_safe_detail(capturer) or "截屏后端不可用")
        if image is None:
            try:
                image = capturer.grab()
            except Exception as e:  # noqa: BLE001 - 截屏失败不中断调度
                return self._capture_failed(f"截屏失败: {e}", log=True)
        if image is None:
            return self._capture_failed("截屏失败: 未获取到屏幕图像", log=True)
        before = self._foreground_info()
        process = str(before.get("process") or "")
        title = str(before.get("title") or "")
        if self._is_private(process, config):
            self._store.inc_skipped_privacy()
            self._pending.clear()
            logger.info("命中隐私进程名单，跳过本次采集: %s", process)
            return self._capture_failed("命中隐私进程名单，已跳过本次采集")
        try:
            ratio = (
                1.0
                if self._last_image is None
                else float(ScreenCapturer.change_ratio(self._last_image, image))
            )
        except Exception as e:  # noqa: BLE001 - 计算失败按变化处理
            logger.warning("计算画面变化失败，按变化处理: %s", e)
            ratio = 1.0
        if require_change:
            threshold = _clamp_float(
                config.get("min_change_ratio"),
                MIN_CHANGE_RATIO_MIN,
                MIN_CHANGE_RATIO_MAX,
                DEFAULT_MIN_CHANGE_RATIO,
            )
            if ratio < threshold:
                # 只记触发计数 + 推进时间戳：_last_image / _last_text_hash / _pending
                # 一律不动，保证变化量相对「最后一帧已落盘的画面」累计。
                self._store.note_trigger(trigger)
                self._last_capture_at = time.monotonic()
                logger.info(
                    "空闲兜底：画面变化 %.4f 低于阈值 %.4f，跳过落帧", ratio, threshold
                )
                return self._capture_failed("空闲兜底：画面没有明显变化，跳过本次落帧")
        after = self._foreground_info()
        aligned = True
        if before.get("hwnd") and after.get("hwnd"):
            aligned = int(before.get("hwnd")) == int(after.get("hwnd"))
        uia_snapshot = None
        if sources.get("uia") and _safe_available(self._uia):
            uia_snapshot = self._read_uia(before, aligned)
        uia_text = str(getattr(uia_snapshot, "text", "") or "") if uia_snapshot is not None else ""
        if not aligned:
            uia_text = ""
        ocr_result = None
        # 本帧未跑 OCR 的中文原因（契约 §1.3）：文本已够用 / 8 秒限流；
        # OCR 源关闭、引擎关闭、同帧配对失败、识别失败都保持空串。
        ocr_skip = ""
        if sources.get("ocr") and config.get("ocr_engine") != "off":
            if aligned:
                if self._should_ocr(process, uia_text, uia_snapshot, config):
                    ocr_result, ocr_limited = self._recognize(
                        image, config, uia_snapshot
                    )
                    if ocr_limited:
                        ocr_skip = _ocr_rate_limit_skip_reason()
                else:
                    ocr_skip = self._ocr_skip_reason(uia_text, config)
        text, text_source = self._merge_text(uia_text, ocr_result)
        text_hash = _text_hash(text)
        last_frame = self._store.last_frame()
        if (
            trigger not in HARD_TRIGGERS
            and text_hash
            and isinstance(last_frame, dict)
            and str(last_frame.get("text_hash") or "") == text_hash
        ):
            self._store.note_dedup_hit()
            self._store.note_trigger(trigger)
            self._finish_capture(image, text_hash)
            logger.info("文本内容未变化，触发已挂到上一帧: %s", trigger)
            return self._capture_failed("文本内容未变化，触发已挂到上一帧")
        try:
            thumb = capturer.to_data_url(
                capturer.encode_jpeg(image, THUMB_MAX_WIDTH, THUMB_QUALITY)
            )
            full_jpeg = capturer.encode_jpeg(image, FULL_MAX_WIDTH, FULL_QUALITY)
        except Exception as e:  # noqa: BLE001 - 编码失败不保存该帧
            return self._capture_failed(f"编码屏幕图像失败: {e}", log=True)
        width, height = image.size
        frame = {
            "ts": _iso(_now()),
            "thumb": thumb,
            "width": int(width),
            "height": int(height),
            "change_ratio": round(float(ratio), 4),
            "process": process,
            "title": title,
            "trigger": str(trigger),
            "trigger_detail": str(detail or ""),
            "text_source": text_source,
            "text": text,
            "text_chars": len(text),
            "text_hash": text_hash,
            "aligned": bool(aligned),
            "deduped_hits": 0,
            "uia": self._uia_frame_info(uia_snapshot, aligned),
            "elements_preview": self._elements_preview(uia_snapshot),
            "ocr": self._ocr_frame_info(ocr_result),
            "ocr_skip": ocr_skip,
        }
        frame_id = self._store.add_frame(frame, jpeg=full_jpeg)
        frame["id"] = frame_id
        # store 在 add_frame 里生成全局唯一 uid，这里取回来供摘要与上传载荷使用
        frame["uid"] = self._store.frame_uid(frame_id)
        self._store.note_trigger(trigger)
        self._finish_capture(image, text_hash)
        self._last_screen_error = ""
        self._last_capture_error = ""
        # 只在新帧真的存入后推送事件；去重命中已在上面提前返回
        self._notify_frame(frame_summary(frame))
        # 可选上传也只在成功存帧后投递（去重命中不产生新帧，不投递）；
        # full 质量直接复用采集时编码的整图 JPEG，thumb 质量用帧上的缩略图
        self._publish_frame(frame, jpeg=full_jpeg, checkpoint=require_change)
        return frame_id

    # ---- 帧事件 ----

    def set_frame_listener(
        self,
        listener: Callable[[dict[str, Any]], None] | None,
    ) -> None:
        """注册新帧回调（线程安全）；传 None 取消注册。"""
        with self._lock:
            self._frame_listener = listener

    def _notify_frame(self, summary: dict[str, Any]) -> None:
        """把新帧摘要推给监听器；异常只记日志，不影响采集。"""
        with self._lock:
            listener = self._frame_listener
        if listener is None:
            return
        try:
            listener(summary)
        except Exception as e:  # noqa: BLE001 - 事件推送失败绝不影响采集
            logger.warning("推送预览帧事件失败: %s", e)

    # ---- 可选上传 ----

    def set_upload_sink(
        self,
        sink: Callable[[dict[str, Any]], Any] | None,
    ) -> None:
        """注册可选上传的投递回调（线程安全）；传 None 取消注册。

        回调只接收上传事件 dict（``{"type": "pc_preview", "t", "t_iso",
        "payload"}``），不接收图像；返回 ``False`` 表示入队失败。
        """
        with self._lock:
            self._upload_sink = sink

    def set_upload_status_provider(
        self,
        provider: Callable[[], dict[str, Any]] | None,
    ) -> None:
        """注册 ``status.upload`` 的拼装回调（组合根注入）。

        预览包不直接依赖上报链路，队列待发条数与最近发送时间由组合根
        （``pc_sensor_app.py``）从采集管理器取得后拼成本函数的返回值。
        """
        with self._lock:
            self._upload_status_provider = provider

    def upload_stats(self) -> dict[str, Any]:
        """可选上传的投递统计（字段名中性，契约字段由组合根拼装）。

        Returns:
            ``{"enabled", "delivered", "last_delivered_at", "images_delivered",
            "last_image_delivered_at", "last_error"}``；``images_delivered`` 是其中
            **附带截图且投递成功**的帧数（契约 §2.3 的截图计数，字段名由组合根
            拼装为界面字段），``last_image_delivered_at`` 是最近一次带图投递时间。
            关闭开关后不清零，仍返回累计值。
        """
        with self._lock:
            return {
                "enabled": bool(self._config.get("upload_enabled")),
                "delivered": int(self._upload_delivered),
                "last_delivered_at": str(self._upload_last_delivered_at or ""),
                "images_delivered": int(self._upload_images_delivered),
                "last_image_delivered_at": str(
                    self._upload_last_image_delivered_at or ""
                ),
                "last_error": str(self._upload_error or ""),
            }

    def _upload_pending(self) -> int:
        """上报队列待发条数（组合根注入的状态回调提供；没有回调按 0 处理）。

        预览包不认识上报队列：``pending`` 只从 ``status.upload`` 的拼装回调里取，
        回调缺失、抛异常或返回非法值时一律按 0 处理（不因统计失败丢帧）。
        """
        with self._lock:
            provider = self._upload_status_provider
        if not callable(provider):
            return 0
        try:
            produced = provider()
        except Exception as e:  # noqa: BLE001 - 统计失败按 0 处理，不影响投递
            logger.warning("读取上报队列待发条数失败: %s", e)
            return 0
        if not isinstance(produced, dict):
            return 0
        return _clamp_int(produced.get("pending"), 0, 2**31 - 1, 0)

    def _publish_frame(
        self,
        frame: dict[str, Any],
        jpeg: Any = None,
        *,
        checkpoint: bool = False,
    ) -> None:
        """把新帧投递给上传回调（关闭时什么都不做）。

        只在成功存入新帧后调用（去重命中不产生新帧）。``jpeg`` 是采集时编码的
        整图 JPEG，供 ``upload_image_quality=full`` 直接复用（不再二次编码）；
        ``thumb`` 改用帧上的缩略图 data URL。是否附图由
        ``upload_enabled && upload_images_enabled`` 决定，跳过规则见
        :func:`_attach_upload_image`。

        ``checkpoint`` 表示本帧是**事件模式的空闲兜底检查点帧**（``_tick_once``
        把 ``require_change`` 透传过来）：这类帧即使两个开关都开着也不附图，只在
        载荷写 ``image_skip`` 原因；固定间隔模式（``capture_mode=interval``）的
        定时帧不是 checkpoint，照常附图。投递失败只记原因与日志，绝不写盘、
        绝不发起任何网络请求、也不影响存帧与帧事件。
        """
        with self._lock:
            enabled = bool(self._config.get("upload_enabled"))
            images_on = enabled and bool(self._config.get("upload_images_enabled"))
            excluded = images_on and checkpoint
            images_enabled = images_on and not excluded
            quality = _image_quality(self._config.get("upload_image_quality"))
            sink = self._upload_sink
        if not enabled or not callable(sink):
            return
        event = build_upload_event(
            frame,
            at=_now(),
            full_jpeg=jpeg,
            images_enabled=images_enabled,
            image_quality=quality,
            pending=self._upload_pending() if images_enabled else 0,
        )
        if excluded and isinstance(event.get("payload"), dict):
            event["payload"]["image_skip"] = IMAGE_SKIP_IDLE_FRAME
        payload = event.get("payload")
        has_image = isinstance(payload, dict) and bool(payload.get("image_base64"))
        try:
            accepted = sink(event)
        except Exception as e:  # noqa: BLE001 - 投递异常绝不影响采集
            logger.warning("推送预览上传事件失败（不影响采集）: %s", e)
            return
        if accepted is False:
            with self._lock:
                self._upload_error = "预览数据投递失败：上报通道未就绪"
            return
        with self._lock:
            self._upload_delivered += 1
            self._upload_last_delivered_at = _iso(_now())
            if has_image:
                self._upload_images_delivered += 1
                self._upload_last_image_delivered_at = self._upload_last_delivered_at
            self._upload_error = ""

    def _finish_capture(self, image: Any, text_hash: str) -> None:
        """一次采集尝试结束后的公共收尾（基线、时间戳、待处理触发）。"""
        self._last_image = image
        self._last_text_hash = text_hash
        self._last_capture_at = time.monotonic()
        self._pending.clear()

    def _foreground_info(self) -> dict[str, Any]:
        """取当前焦点窗口信息（优先 UIA 的 hwnd，失败回退应用时间线）。"""
        if _safe_available(self._uia):
            try:
                probe = self._uia.probe() or {}
            except Exception as e:  # noqa: BLE001 - 前台探测失败回退
                logger.debug("读取 UIA 前台窗口失败: %s", e)
                probe = {}
            if isinstance(probe, dict) and (probe.get("hwnd") or probe.get("process")):
                return {
                    "hwnd": _clamp_int(probe.get("hwnd"), 0, 2**63 - 1, 0),
                    "process": str(probe.get("process") or ""),
                    "title": str(probe.get("title") or ""),
                }
        process, title = self._foreground()
        return {"hwnd": 0, "process": process, "title": title}

    def _foreground(self) -> tuple[str, str]:
        """取当前前台进程名与窗口标题；不可用时返回空串。"""
        if not _safe_available(self._apps):
            return "", ""
        try:
            current = self._apps.current()
        except Exception as e:  # noqa: BLE001 - 元信息失败不影响帧
            logger.debug("读取当前前台窗口失败: %s", e)
            return "", ""
        if not isinstance(current, dict):
            return "", ""
        return str(current.get("process") or ""), str(current.get("title") or "")

    def _is_private(self, process: str, config: dict[str, Any]) -> bool:
        """判断前台进程是否命中隐私跳过名单（不区分大小写）。"""
        name = os.path.basename(str(process or "")).strip().lower()
        if not name:
            return False
        privacy = config.get("privacy")
        if not isinstance(privacy, dict):
            return False
        skip = privacy.get("skip_processes")
        if not isinstance(skip, list):
            return False
        for item in skip:
            if str(item or "").strip().lower() == name:
                return True
        return False

    def _read_uia(self, before: dict[str, Any], aligned: bool) -> Any:
        """读一次可访问性树；失败只记摘要，不影响帧保存。"""
        if not aligned:
            return None
        try:
            snapshot = self._uia.read(
                hwnd=int(before.get("hwnd") or 0),
                app=str(before.get("process") or ""),
                title=str(before.get("title") or ""),
            )
        except Exception as e:  # noqa: BLE001 - UIA 异常只降级为 OCR
            logger.warning("读取可访问性树失败: %s", e)
            self._last_uia = {
                "app": str(before.get("process") or ""),
                "title": str(before.get("title") or ""),
                "url": "",
                "elements": 0,
                "chars": 0,
                "elapsed_ms": 0,
                "error": f"读取失败: {e}",
            }
            return None
        self._last_uia = self._uia_frame_info(snapshot, aligned)
        return snapshot

    def _should_ocr(
        self,
        process: str,
        uia_text: str,
        snapshot: Any,
        config: dict[str, Any] | None = None,
    ) -> bool:
        """判断是否需要用 OCR 兜底（契约 §1.2 的七步顺序）。

        1. ``ocr_trigger_mode == "always"`` → 跑 OCR；
        2. 进程名（basename、小写）在内置终端名单或 ``ocr_force_processes`` 里 → 跑；
        3. 树文本为空 → 跑；4. 读不到树（``snapshot is None``）→ 跑；
        5. ``ocr_min_chars > 0`` 且字符数低于门槛 → 跑；
        6. ``ocr_min_lines > 0`` 且非空行数低于门槛 → 跑；7. 否则跳过。

        Args:
            process: 前台进程名（可能是完整路径）。
            uia_text: 可访问性树文本（未压平的原始文本）。
            snapshot: UIA 快照；``None`` 表示这次读不到树。
            config: 配置快照；缺省读当前配置（测试可直接传）。
        """
        cfg = config if isinstance(config, dict) else self.config
        if self._ocr_trigger_mode(cfg) == "always":
            return True
        name = _process_name(process)
        if name in TERMINAL_PROCESSES or name in self._force_ocr_processes(cfg):
            return True
        if not uia_text:
            return True
        if snapshot is None:
            return True
        min_chars = self._ocr_min_chars(cfg)
        if min_chars > 0 and len(uia_text) < min_chars:
            return True
        min_lines = self._ocr_min_lines(cfg)
        if min_lines > 0 and self._ocr_line_count(uia_text) < min_lines:
            return True
        return False

    @staticmethod
    def _ocr_trigger_mode(config: dict[str, Any]) -> str:
        """配置里的 OCR 触发策略（非法值按 auto 处理）。"""
        mode = str(config.get("ocr_trigger_mode") or "").strip().lower()
        return mode if mode in OCR_TRIGGER_MODES else DEFAULT_PREVIEW_CONFIG["ocr_trigger_mode"]

    @staticmethod
    def _ocr_min_chars(config: dict[str, Any]) -> int:
        """配置里的字符数门槛（夹紧 0..4000，非法值回退默认）。"""
        return _clamp_int(
            config.get("ocr_min_chars"),
            OCR_MIN_CHARS_MIN,
            OCR_MIN_CHARS_MAX,
            DEFAULT_PREVIEW_CONFIG["ocr_min_chars"],
        )

    @staticmethod
    def _ocr_min_lines(config: dict[str, Any]) -> int:
        """配置里的非空行数门槛（夹紧 0..400，非法值回退默认）。"""
        return _clamp_int(
            config.get("ocr_min_lines"),
            OCR_MIN_LINES_MIN,
            OCR_MIN_LINES_MAX,
            DEFAULT_PREVIEW_CONFIG["ocr_min_lines"],
        )

    @staticmethod
    def _force_ocr_processes(config: dict[str, Any]) -> set[str]:
        """配置里的强制 OCR 进程名集合（basename、小写）。"""
        raw = config.get("ocr_force_processes")
        if not isinstance(raw, (list, tuple)):
            return set()
        return {
            _process_name(item) for item in raw if str(item or "").strip()
        }

    @staticmethod
    def _ocr_line_count(uia_text: str) -> int:
        """压平后的非空行数（``normalize_text`` 后按 ``\\n`` 切分并过滤空行）。"""
        normalized = normalize_text(uia_text or "")
        if not normalized:
            return 0
        return len([line for line in normalized.split("\n") if line.strip()])

    def _ocr_skip_reason(self, uia_text: str, config: dict[str, Any]) -> str:
        """文本足够而跳过 OCR 的中文原因（契约 §1.3）。"""
        chars = len(uia_text)
        min_chars = self._ocr_min_chars(config)
        min_lines = self._ocr_min_lines(config)
        if min_lines > 0:
            lines = self._ocr_line_count(uia_text)
            return (
                f"文本已够用：{chars} 字 / {lines} 行"
                f"（门槛 {min_chars} 字 / {min_lines} 行）"
            )
        return f"文本已够用：{chars} 字（门槛 {min_chars} 字）"

    def _recognize(self, image: Any, config: dict[str, Any], snapshot: Any) -> tuple[Any, bool]:
        """对焦点窗口区域做 OCR；带像素指纹缓存与最小间隔限流。

        Returns:
            ``(识别结果或 None, 是否因 8 秒限流跳过)``；缓存复用不算限流。
        """
        target = self._ocr_target(image, snapshot)
        key = self._image_key(target)
        if key and key == self._ocr_cache_key and self._ocr_cache_result is not None:
            return self._ocr_cache_result, False
        now = time.monotonic()
        if self._last_ocr_at and (now - self._last_ocr_at) < OCR_MIN_INTERVAL_SECONDS:
            return None, True
        self._last_ocr_at = now
        try:
            result = self._ocr.recognize(
                target,
                lang=str(config.get("ocr_lang") or ""),
                scale=float(config.get("ocr_scale") or 0.0),
            )
        except Exception as e:  # noqa: BLE001 - OCR 失败不影响帧保存
            logger.warning("本地 OCR 调用异常: %s", e)
            self._last_ocr_error = f"OCR 调用异常: {e}"
            return None, False
        if result is None:
            return None, False
        if getattr(result, "error", ""):
            self._last_ocr_error = str(result.error)
            return None, False
        self._last_ocr_error = ""
        self._ocr_cache_key = key
        self._ocr_cache_result = result
        return result, False

    def _ocr_target(self, image: Any, snapshot: Any) -> Any:
        """把 OCR 输入裁剪到焦点窗口区域（拿不到合理矩形时用全屏图）。"""
        rect = getattr(snapshot, "window_rect", None) if snapshot is not None else None
        if not rect or not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return image
        try:
            left, top, right, bottom = (int(value) for value in rect)
        except (TypeError, ValueError):
            return image
        width = getattr(image, "width", 0)
        height = getattr(image, "height", 0)
        left = max(0, left)
        top = max(0, top)
        right = min(int(width or right), right)
        bottom = min(int(height or bottom), bottom)
        if right - left < 200 or bottom - top < 120:
            return image
        try:
            return image.crop((left, top, right, bottom))
        except Exception as e:  # noqa: BLE001 - 裁剪失败退回全屏
            logger.debug("裁剪 OCR 区域失败: %s", e)
            return image

    @staticmethod
    def _image_key(image: Any) -> str:
        """计算图像像素指纹（64x36 灰度），用于复用上一次 OCR 结果。"""
        try:
            sample = image.convert("L").resize((64, 36))
            return hashlib.sha1(sample.tobytes()).hexdigest()[:16]
        except Exception:  # noqa: BLE001 - 指纹失败时不用缓存
            return ""

    @staticmethod
    def _merge_text(uia_text: str, ocr_result: Any) -> tuple[str, str]:
        """合并树文本与 OCR 文本，返回（最终文本，文本来源）。"""
        uia_clean = normalize_text(uia_text or "")
        ocr_clean = normalize_text(str(getattr(ocr_result, "text", "") or ""))
        if uia_clean and ocr_clean:
            if ocr_clean in uia_clean:
                merged, source = uia_clean, "uia"
            elif uia_clean in ocr_clean:
                merged, source = ocr_clean, "ocr"
            else:
                merged, source = f"{uia_clean}\n{ocr_clean}", "hybrid"
        elif uia_clean:
            merged, source = uia_clean, "uia"
        elif ocr_clean:
            merged, source = ocr_clean, "ocr"
        else:
            merged, source = "", "none"
        if len(merged) > TEXT_MAX_CHARS:
            merged = merged[:TEXT_MAX_CHARS]
        return merged, source

    @staticmethod
    def _uia_frame_info(snapshot: Any, aligned: bool) -> dict[str, Any] | None:
        """把 UIA 快照压成帧上的摘要字段；无快照时返回 None。"""
        if snapshot is None:
            return None
        nodes = getattr(snapshot, "nodes", None) or []
        text = str(getattr(snapshot, "text", "") or "")
        info = {
            "app": str(getattr(snapshot, "app", "") or ""),
            "title": str(getattr(snapshot, "title", "") or ""),
            "url": str(getattr(snapshot, "url", "") or ""),
            "elements": len(nodes),
            "chars": len(text),
            "truncated": bool(getattr(snapshot, "truncated", False)),
            "elapsed_ms": int(getattr(snapshot, "elapsed_ms", 0) or 0),
            "detail": str(getattr(snapshot, "error", "") or ""),
        }
        if not aligned:
            info["detail"] = "采集过程中焦点变化，文本已丢弃"
        return info

    @staticmethod
    def _elements_preview(snapshot: Any) -> list[dict[str, Any]]:
        """取快照前若干节点，压成界面展示用的元素表。"""
        nodes = list(getattr(snapshot, "nodes", None) or []) if snapshot is not None else []
        preview: list[dict[str, Any]] = []
        for node in nodes[:ELEMENTS_PREVIEW_LIMIT]:
            rect = getattr(node, "rect", None)
            preview.append(
                {
                    "role": str(getattr(node, "role", "") or ""),
                    "name": str(getattr(node, "name", "") or ""),
                    "value": str(getattr(node, "value", "") or ""),
                    "rect": list(rect) if isinstance(rect, (list, tuple)) else None,
                    "depth": int(getattr(node, "depth", 0) or 0),
                }
            )
        return preview

    @staticmethod
    def _ocr_frame_info(result: Any) -> dict[str, Any] | None:
        """把 OCR 结果压成帧上的字段；无结果时返回 None。"""
        if result is None:
            return None
        text = str(getattr(result, "text", "") or "")
        return {
            "engine": str(getattr(result, "engine", "") or ""),
            "ms": int(getattr(result, "ms", 0) or 0),
            "lang": str(getattr(result, "lang", "") or ""),
            "chars": len(text),
            "truncated": bool(getattr(result, "truncated", False)),
            "text": text,
            "detail": str(getattr(result, "error", "") or ""),
        }

    @classmethod
    def _ocr_trigger_status(cls, config: dict[str, Any]) -> dict[str, Any]:
        """OCR 触发配置（``preview.status.ocr.trigger``，契约 §1.4）。"""
        return {
            "mode": cls._ocr_trigger_mode(config),
            "min_chars": cls._ocr_min_chars(config),
            "min_lines": cls._ocr_min_lines(config),
            "force_processes": _normalize_force_processes(
                config.get("ocr_force_processes")
            ),
        }

    def _note_screen_failure(self, message: str) -> None:
        """记录截屏失败原因；同一原因只告警一次，避免日志刷屏。"""
        if message != self._last_screen_error:
            self._last_screen_error = message
            logger.warning("本地预览截屏失败: %s", message)

    # ---- 快照 ----

    def status(self) -> dict[str, Any]:
        """状态快照（字段名与预览契约一致）。"""
        with self._lock:
            config = copy.deepcopy(self._config)
        sources = self._sources(config)
        try:
            ocr_status = self._ocr.status()
        except Exception as e:  # noqa: BLE001 - OCR 状态失败不影响整体状态
            logger.warning("读取 OCR 状态失败: %s", e)
            ocr_status = {
                "available": False,
                "engine": "",
                "selected": str(config.get("ocr_engine") or "auto"),
                "detail": f"OCR 状态读取失败: {e}",
                "engines": [],
            }
        uia_available = _safe_available(self._uia)
        return {
            "ok": True,
            "enabled": bool(config.get("enabled")),
            "capture_mode": str(config.get("capture_mode") or "event"),
            "interval_seconds": int(config.get("interval_seconds") or 0),
            "min_interval_seconds": int(config.get("min_interval_seconds") or 0),
            "max_frames": _clamp_int(
                config.get("max_frames"),
                MAX_FRAMES_MIN,
                MAX_FRAMES_MAX,
                DEFAULT_PREVIEW_CONFIG["max_frames"],
            ),
            "platform": sys.platform,
            "privacy": PRIVACY_NOTICE,
            "sources": {
                "screen": _source_entry(
                    sources.get("screen"),
                    _safe_available(self._capturer),
                    getattr(self._capturer, "engine", ""),
                    _safe_detail(self._capturer),
                ),
                "ocr": _source_entry(
                    sources.get("ocr"),
                    bool(ocr_status.get("available")),
                    str(ocr_status.get("engine") or ""),
                    str(ocr_status.get("detail") or ""),
                ),
                "uia": _source_entry(
                    sources.get("uia"),
                    uia_available,
                    getattr(self._uia, "engine", ""),
                    _safe_detail(self._uia),
                ),
                "apps": _source_entry(
                    sources.get("apps"),
                    _safe_available(self._apps),
                    detail=_safe_detail(self._apps),
                ),
                "clipboard": _source_entry(
                    sources.get("clipboard"),
                    _safe_available(self._clipboard),
                    detail=_safe_detail(self._clipboard),
                ),
                "activity": _source_entry(
                    sources.get("activity"),
                    _safe_available(self._activity),
                    detail=_safe_detail(self._activity),
                ),
            },
            "ocr": {
                "selected": str(ocr_status.get("selected") or config.get("ocr_engine") or "auto"),
                "engine": str(ocr_status.get("engine") or ""),
                "available": bool(ocr_status.get("available")),
                "detail": str(ocr_status.get("detail") or ""),
                "engines": list(ocr_status.get("engines") or []),
                "trigger": self._ocr_trigger_status(config),
            },
            "uia": {
                "selected": str(getattr(self._uia, "engine", "") or "") if uia_available else "",
                "available": uia_available,
                "detail": _safe_detail(self._uia),
                "last": copy.deepcopy(self._last_uia),
            },
            "counters": self._store.counters(),
            "triggers": self._store.triggers(),
            "last_frame_at": self._store.last_frame_at(),
            "upload": self._upload_status(),
        }

    def _upload_status(self) -> dict[str, Any]:
        """可选上传的状态块（契约 §2.3）；字段名由组合根拼装。

        预览包内不出现上报链路的名字：本方法只取配置里的开关与投递统计，
        把统计字段的拼装交给组合根注入的回调，另外自己回显两条**配置**字段
        （``images_enabled`` / ``image_quality``，供界面回填开关与质量下拉）；
        没有注入回调时只有这三条配置/开关字段，桌面端按缺字段给安全默认。
        """
        stats = self.upload_stats()
        with self._lock:
            provider = self._upload_status_provider
            images_enabled = bool(self._config.get("upload_images_enabled"))
            image_quality = _image_quality(self._config.get("upload_image_quality"))
        block: dict[str, Any] = {}
        if callable(provider):
            try:
                produced = provider()
            except Exception as e:  # noqa: BLE001 - 状态拼装失败只记日志
                logger.warning("读取预览上传状态失败: %s", e)
                produced = None
            if isinstance(produced, dict):
                block = dict(produced)
        return {
            "enabled": bool(stats["enabled"]),
            "images_enabled": images_enabled,
            "image_quality": image_quality,
            **block,
        }

    def frames(self, limit: int = 12) -> dict[str, Any]:
        """最近若干帧（含缩略图、文本与元素表，不含全图）。"""
        count = _clamp_int(limit, 1, FRAMES_LIMIT_MAX, 12)
        return {
            "ok": True,
            "frames": self._store.frames(count),
            "total": self._store.frame_count(),
        }

    def history(self, limit: int = HISTORY_LIMIT_DEFAULT) -> dict[str, Any]:
        """采集历史的轻量摘要（新 -> 旧，契约 §1.1）。

        Returns:
            ``{"total": 当前保存帧数, "capacity": 环形缓冲容量, "frames": [摘要]}``；
            摘要不含缩略图、正文、OCR 正文与元素表。
        """
        count = _clamp_int(limit, 1, HISTORY_LIMIT_MAX, HISTORY_LIMIT_DEFAULT)
        return {
            "total": self._store.frame_count(),
            "capacity": self._store.frames_capacity,
            "frames": [
                frame_summary(record) for record in self._store.frames(count)
            ],
        }

    def frame(self, frame_id: str) -> dict[str, Any] | None:
        """按 id 取单帧完整记录（契约 §1.2）；不存在或已淘汰返回 None。"""
        return self._store.frame(frame_id)

    def windows(self, limit: int = WINDOWS_LIMIT_DEFAULT) -> dict[str, Any]:
        """可见且有标题的顶层窗口（契约 §1.4）。

        非 Windows / 枚举失败时返回 ``available=False`` + 中文 ``detail`` +
        空数组，绝不抛出异常。
        """
        count = _clamp_int(limit, 1, WINDOWS_LIMIT_MAX, WINDOWS_LIMIT_DEFAULT)
        lister = getattr(self._windows, "list", None)
        if not callable(lister):
            return {"available": False, "detail": "窗口枚举不可用", "windows": []}
        try:
            result = lister(count)
        except Exception as e:  # noqa: BLE001 - 枚举失败只降级为不可用
            logger.warning("枚举顶层窗口失败: %s", e)
            return {"available": False, "detail": f"窗口枚举失败: {e}", "windows": []}
        if not isinstance(result, dict):
            return {"available": False, "detail": "窗口枚举结果无效", "windows": []}
        raw_windows = result.get("windows")
        entries: list[dict[str, Any]] = []
        if isinstance(raw_windows, list):
            for item in raw_windows:
                if isinstance(item, dict):
                    entries.append(dict(item))
        return {
            "available": bool(result.get("available")),
            "detail": str(result.get("detail") or ""),
            "windows": entries[:count],
        }

    def frame_image(self, frame_id: str) -> bytes | None:
        """按帧 id 取全图 JPEG；不存在或已淘汰返回 None。"""
        return self._store.frame_bytes(frame_id)

    def apps(self, limit: int = 50) -> dict[str, Any]:
        """前台应用时间线快照。"""
        count = _clamp_int(limit, 1, APP_EVENT_LIMIT, 50)
        available = _safe_available(self._apps)
        current = None
        if available:
            try:
                current = self._apps.current()
            except Exception as e:  # noqa: BLE001 - 当前窗口读取失败返回空
                logger.debug("读取当前前台窗口失败: %s", e)
        return {
            "ok": True,
            "available": available,
            "current": current,
            "events": self._store.app_events(count) if available else [],
            "today": self._store.apps_today() if available else [],
            "total_seconds": self._store.apps_total_seconds() if available else 0,
        }

    def clipboard(self, limit: int = 20) -> dict[str, Any]:
        """剪贴板记录快照（关闭时 items 为空，enabled=false）。"""
        count = _clamp_int(limit, 1, CLIPBOARD_LIMIT_MAX, 20)
        with self._lock:
            config = copy.deepcopy(self._config)
        sources = self._sources(config)
        return {
            "ok": True,
            "available": _safe_available(self._clipboard),
            "enabled": bool(sources.get("clipboard")),
            "items": self._store.clipboard(count),
        }

    def activity(self, minutes: int = 30) -> dict[str, Any]:
        """活跃度分钟桶快照（只保留最近 60 分钟）。"""
        count = _clamp_int(minutes, 1, ACTIVITY_RETAIN_MINUTES, 30)
        return {
            "ok": True,
            "available": _safe_available(self._activity),
            "idle_seconds": int(round(self._store.idle_seconds())),
            "minutes": self._store.activity(count),
        }

    def uia_test(self, hwnd: int = 0, max_elements: int = 0) -> dict[str, Any]:
        """手动读一次可访问性树（界面「测试读取」按钮用），不改动存储。"""
        reader = self._uia
        if not _safe_available(reader):
            detail = _safe_detail(reader) or "UI Automation 不可用"
            return {"ok": False, "error": detail, "snapshot": None}
        try:
            snapshot = reader.read(hwnd=int(hwnd or 0))
        except Exception as e:  # noqa: BLE001 - 手动测试失败只返回原因
            logger.warning("手动读取可访问性树失败: %s", e)
            return {"ok": False, "error": f"读取失败: {e}", "snapshot": None}
        if snapshot is None:
            return {"ok": False, "error": "未获取到可访问性树", "snapshot": None}
        error = str(getattr(snapshot, "error", "") or "")
        text = str(getattr(snapshot, "text", "") or "")
        if error and not text:
            return {"ok": False, "error": error, "snapshot": None}
        limit = _clamp_int(max_elements, 1, UIA_TEST_NODE_LIMIT_MAX, UIA_TEST_NODE_LIMIT)
        try:
            payload = reader.snapshot_dict(snapshot, nodes_limit=limit)
        except Exception as e:  # noqa: BLE001 - 序列化失败返回原始摘要
            logger.warning("序列化可访问性树失败: %s", e)
            payload = self._uia_frame_info(snapshot, True) or {}
        self._last_uia = self._uia_frame_info(snapshot, True)
        return {"ok": True, "error": error, "snapshot": payload}

    def export(self, agent_id: str = "default-agent", version: str = "") -> dict[str, Any]:
        """导出预览快照（手动触发；只含缩略图与文本，不含全图）。"""
        config = self.config
        frames_limit = _clamp_int(config.get("max_frames"), 1, FRAMES_LIMIT_MAX, 12)
        return {
            "ok": True,
            "generated_at": _iso(_now()),
            "agent_id": str(agent_id or "default-agent"),
            "version": str(version or ""),
            "config": config,
            "status": self.status(),
            "frames": self.frames(frames_limit)["frames"],
            "apps": self.apps(50),
            "clipboard": self.clipboard(20),
            "activity": self.activity(30),
        }
