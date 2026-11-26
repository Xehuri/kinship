# -*- coding: utf-8 -*-
"""
PC 感知数据接收路由

接收 Windows Agent 采集的 PC 感知数据（聚焦窗口、无人状态、屏幕锁屏等），
写入 perception.jsonl，与手机感知数据统一存储。

另接收「数据预览」可选上传的 `pc_preview` 事件（契约 §2.2 / §3）：文本与
元数据落 daily/{date}/pc_preview.jsonl，绝不混入 perception.jsonl；随事件
附带的截图（`image_base64`）解码后落 daily/{date}/screenshots/，JSONL 行内
只留 `image_file` / `image_bytes` / `image_quality` / `image_sha256`。
**JSONL 中绝不出现 base64**（契约 §3.2 / §7）。

契约 2026-11-26 §2.1（frame_id 全局唯一 + 幂等去重）：`frame_id` 由引擎改为
全局唯一 uid，后端按 (`_agent_id`, 事件日期, `frame_id`) 做进程内存幂等去重，
重复帧不再重复写 JSONL/截图（响应计数 `deduped_count`）；截图文件名也用该 uid。

认证方式：使用后端 AuthMiddleware，Agent 需先登录获取 Bearer token。
"""

import base64
import binascii
import hashlib
import logging
import threading
from collections import OrderedDict
from typing import List, Optional, Any
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Request
from pydantic import BaseModel

from services import perception_store
from services.perception_store import append_perception
from services.preview_store import append_preview, save_image

logger = logging.getLogger(__name__)
CST = timezone(timedelta(hours=8))

router = APIRouter(prefix="/api/pc", tags=["PC感知"])

# 预览数据事件类型（契约 §3.2：走 append_preview，其它类型仍走 append_perception）
_PREVIEW_EVENT_TYPE = "pc_preview"

# ---- pc_preview 截图字段与校验规则（契约 §1 / §3.2）----
# image_base64 只在本路由内存里过一遍，落 JSONL 前必删。
_IMAGE_MIME_JPEG = "image/jpeg"
_IMAGE_QUALITIES = ("full", "thumb")
_IMAGE_QUALITY_DEFAULT = "full"
_IMAGE_MAX_BYTES = 2 * 1024 * 1024      # 契约 §3.2：≤ 2 MiB
_JPEG_MAGIC = b"\xff\xd8\xff"
_FRAME_ID_MAX_LEN = 32                  # 契约 §1：frame_id 超长截 32 字符

# ---- pc_preview 幂等去重（契约 2026-11-26 §2.1）----
# 引擎重启后 frame_id 会从 f1 重新计数，上报队列失败还会整批重发，同一帧可能被
# 写两次。这里按 (`_agent_id`, 事件日期, `payload.frame_id`) 做进程内存级去重：
#   - 外层桶 = 事件日期（与 JSONL/截图的日期桶同源；date_str 缺失时用今天桶），
#     内层 OrderedDict 键 = (agent_id, frame_id)；
#   - 每个日期桶上限 PREVIEW_DEDUPE_MAX_PER_DAY（默认 20000），超限淘汰最旧；
#   - 只在本进程内存，不落盘、不读历史 JSONL（跨重启重复由引擎侧全局唯一 uid
#     从源头消除）；进程内加锁，避免并发上报同一帧时检查与登记之间被插队。
PREVIEW_DEDUPE_MAX_PER_DAY = 20000
_preview_dedupe_lock = threading.Lock()
# {日期桶: OrderedDict[(agent_id, frame_id), None]}，插入序即时间序，从头部淘汰。
_preview_dedupe: dict[str, OrderedDict] = {}


# ============ Pydantic 模型 ============


class PcEventPayload(BaseModel):
    """单条 PC 感知事件的数据体

    前半为旧事件字段（pc_window / pc_idle / pc_screen，保持兼容）；
    后半为契约 §2.2 的 `pc_preview` 预览字段（文本与元数据），末尾为契约
    §3.2 的可选截图字段（`image_base64` 只在内存里解码一次，绝不落 JSONL）。
    全部 Optional，旧事件不传这些键照旧可用。
    """
    process: Optional[str] = None
    title: Optional[str] = None
    pid: Optional[int] = None
    state: Optional[str] = None
    idle_seconds: Optional[int] = None
    # ---- pc_preview（契约 §2.2 / §3.2）----
    # 契约 2026-11-26 §1.2：frame_id 改为全局唯一 uid（后端按它去重、截图也用它
    # 命名），frame_local_id 保留引擎侧短号（如 f12）用于与桌面历史对照。
    frame_id: Optional[str] = None
    frame_local_id: Optional[str] = None
    ts: Optional[str] = None
    url: Optional[str] = None
    trigger: Optional[str] = None
    trigger_detail: Optional[str] = None
    text_source: Optional[str] = None
    text: Optional[str] = None
    text_chars: Optional[int] = None
    ocr_engine: Optional[str] = None
    ocr_text: Optional[str] = None
    ocr_ms: Optional[int] = None
    ocr_skip: Optional[str] = None
    elements: Optional[int] = None
    change_ratio: Optional[float] = None
    aligned: Optional[bool] = None
    deduped_hits: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    truncated: Optional[bool] = None
    # ---- pc_preview 可选截图（契约 §3.2；仅 upload 且截图开关开启时才有）----
    image_base64: Optional[str] = None
    image_mime: Optional[str] = None
    image_quality: Optional[str] = None
    image_bytes: Optional[int] = None
    image_sha256: Optional[str] = None
    image_file: Optional[str] = None
    image_error: Optional[str] = None
    image_skip: Optional[str] = None


class PcEvent(BaseModel):
    """单条 PC 感知事件"""
    type: str
    t: Optional[str] = None
    t_iso: Optional[str] = None
    payload: PcEventPayload = PcEventPayload()


class PcSyncRequest(BaseModel):
    """PC 感知数据同步请求"""
    agent_id: str
    agent_name: Optional[str] = None
    events: List[PcEvent]


# ============ 事件处理 ============


_PAYLOAD_FIELDS: dict[str, list[str]] = {
    "pc_window": ["process", "title", "pid"],
    "pc_idle": ["state", "idle_seconds"],
    "pc_screen": ["state"],
    # 契约 §3.1：预览 payload 原样保留文本与元数据；白名单同契约 §2.2 列出的
    # 字段。截图字段（契约 §2.2 / §3.2）只有 image_base64 例外——它在落盘前被
    # 摘掉，其余元数据字段与引擎的 image_skip 原因原样保留。
    "pc_preview": [
        "frame_id", "frame_local_id", "ts", "process", "title", "url", "trigger",
        "trigger_detail", "text_source", "text", "text_chars",
        "ocr_engine", "ocr_text", "ocr_ms", "ocr_skip", "elements",
        "change_ratio", "aligned", "deduped_hits", "width", "height",
        "truncated",
        "image_base64", "image_mime", "image_quality", "image_bytes",
        "image_sha256", "image_file", "image_error", "image_skip",
    ],
}


def _raw_payload(event: PcEvent) -> dict[str, Any]:
    """模型全字段快照（未过白名单），供白名单外的旁路判断使用。"""
    payload = event.payload
    return payload.model_dump() if hasattr(payload, 'model_dump') else payload.dict()


def _make_payload(event: PcEvent) -> dict[str, Any]:
    """根据事件类型提取有效 payload 字段"""
    fields = _PAYLOAD_FIELDS.get(event.type, [])
    raw = _raw_payload(event)
    return {k: raw[k] for k in fields if k in raw and raw[k] is not None}


def _now_str() -> str:
    return datetime.now(CST).strftime("%H:%M:%S")


def _now_iso() -> str:
    return datetime.now(CST).isoformat()


def _event_date(t_iso: Optional[str]) -> Optional[str]:
    """从原始 t_iso 提取事件日期（YYYY-MM-DD），供 perception / preview 按事件日期分桶。

    单一规则，无推断阶梯（t_iso 是设备记录的事件时间，日期部分即事件日期）：
      - None -> None（保持旧的今天分桶语义）
      - 可解析 ISO（含 tz-aware，datetime.fromisoformat 后取 date 部分）-> "YYYY-MM-DD"
      - 不可解析 -> None + 一条 warning，fail-soft 落今天桶
    """
    if t_iso is None:
        return None
    try:
        return datetime.fromisoformat(t_iso).date().isoformat()
    except ValueError:
        logger.warning("PC 事件 t_iso 无法解析，本次按今天分桶: %r", t_iso)
        return None


# ============ 预览幂等去重（契约 2026-11-26 §2.1）============


def _preview_dedupe_date(date_str: Optional[str]) -> str:
    """去重桶日期：与写盘日期桶同源（None 时同 append_preview 走「今天」）。"""
    return date_str if date_str is not None else perception_store._today_str()


def _claim_preview_frame(agent_id: str, frame_id: str,
                         date_str: Optional[str]) -> bool:
    """登记一帧；返回 True=首次见（调用方继续写盘），False=重复帧。

    契约 §2.1：键为 (`_agent_id`, 事件日期, `payload.frame_id`)。日期是外层桶，
    桶内键为 (agent_id, frame_id)；登记与淘汰在锁内完成，超限从最旧开始淘汰。
    调用方必须先拿到 True 才写 JSONL 与截图（去重判定在两类写盘之前）。
    """
    bucket_key = _preview_dedupe_date(date_str)
    key = (agent_id, frame_id)
    with _preview_dedupe_lock:
        bucket = _preview_dedupe.get(bucket_key)
        if bucket is None:
            bucket = OrderedDict()
            _preview_dedupe[bucket_key] = bucket
        if key in bucket:
            return False
        bucket[key] = None
        while len(bucket) > PREVIEW_DEDUPE_MAX_PER_DAY:
            bucket.popitem(last=False)
        return True


def _release_preview_frame(agent_id: str, frame_id: str,
                           date_str: Optional[str]) -> None:
    """撤销登记：仅在拿到 True 后写盘失败（或抛异常）时调用。

    否则一次临时写盘失败会让该帧被永久当成「已写过」，重试反而被静默丢弃。
    """
    bucket_key = _preview_dedupe_date(date_str)
    with _preview_dedupe_lock:
        bucket = _preview_dedupe.get(bucket_key)
        if bucket is not None:
            bucket.pop((agent_id, frame_id), None)


def _reset_preview_dedupe() -> None:
    """清空进程内存去重表（仅供测试做用例隔离，生产无调用方）。"""
    with _preview_dedupe_lock:
        _preview_dedupe.clear()


# ============ 预览截图处理（契约 §1 / §3.2）============


def _image_time_token(t_iso: Optional[str], payload_ts: Optional[str]) -> str:
    """截图文件名的时间前缀 `<HHMMSS>`（契约 §1）。

    优先用事件 `t_iso`（与分桶日期同源），缺失或不可解析时退到 payload.ts，
    再退到服务器当前时间——文件名只是去重线索，不参与分桶。
    """
    for raw in (t_iso, payload_ts):
        if not raw:
            continue
        try:
            return datetime.fromisoformat(raw).strftime("%H%M%S")
        except (TypeError, ValueError):
            continue
    return datetime.now(CST).strftime("%H%M%S")


def _frame_id_token(frame_id: Optional[str]) -> str:
    """`payload.frame_id`（契约 2026-11-26 起为全局唯一 uid）→ 文件名片段。

    路由侧先只留 `[A-Za-z0-9_-]` 并截 32 字符（`_FRAME_ID_MAX_LEN`，防路径穿越
    与超长名）；随后 `save_image` 仍按现有规则清洗兜底（`[A-Za-z0-9._-]`、≤64
    字符、重名追加 `-1`/`-2`）。uid 实际字符集为 `[a-z0-9-]`，故真实文件名
    就是契约形状 `<HHMMSS>_<uid>.jpg`。
    """
    cleaned = "".join(
        ch for ch in (frame_id or "")
        if ch.isascii() and (ch.isalnum() or ch in ("_", "-"))
    )[:_FRAME_ID_MAX_LEN]
    return cleaned or "noframe"


def _decode_image(raw_b64: str, mime: Optional[str]) -> tuple[Optional[bytes], str]:
    """校验并解码截图；返回 (data, error)，二者有且仅有一个非空。"""
    normalized_mime = (mime or "").strip().lower()
    if normalized_mime != _IMAGE_MIME_JPEG:
        return None, (f"截图类型不支持（image_mime={normalized_mime or '空'}），"
                      "仅接受 image/jpeg")
    compact = "".join(str(raw_b64).split())
    if not compact:
        return None, "截图为空"
    try:
        data = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        return None, "截图 base64 解码失败"
    if not data:
        return None, "截图为空"
    if len(data) > _IMAGE_MAX_BYTES:
        return None, f"截图超过 2 MiB（实际 {len(data)} 字节）"
    if not data.startswith(_JPEG_MAGIC):
        return None, "截图不是 JPEG 格式（魔数校验失败）"
    return data, ""


def _persist_preview_image(payload: dict[str, Any], t_iso: Optional[str],
                           date_str: Optional[str]) -> bool:
    """处理单条预览 payload 的截图：落盘成功后替换为路径与摘要。

    无论成功、失败还是根本没有图片，`image_base64` 都会先从 payload 移除
    （契约 §3.2 / §7：JSONL 行内绝不出现 base64）。客户端自报的
    `image_sha256` 一律丢弃，摘要由写入字节服务端重算。

    Returns:
        是否成功写盘（失败时 payload 多了 `image_error`，事件仍照常写 JSONL）。
    """
    raw_b64 = payload.pop("image_base64", None)
    payload.pop("image_sha256", None)  # 不信任客户端摘要，成功路径重算
    if not raw_b64:
        return False

    data, error = _decode_image(raw_b64, payload.get("image_mime"))
    if error:
        payload.pop("image_file", None)
        payload["image_error"] = error
        # 只记原因，不打印任何图片内容
        logger.warning("PC 预览截图未落盘: %s", error)
        return False

    # 契约 2026-11-26 §2.1：文件名用 payload.frame_id（已是全局唯一 uid），
    # 不用 frame_local_id（短号跨重启会撞号）。清洗与重名 -1/-2 仍归 save_image。
    filename = (f"{_image_time_token(t_iso, payload.get('ts'))}"
                f"_{_frame_id_token(payload.get('frame_id'))}.jpg")
    rel_path = save_image(date_str, filename, data)
    if rel_path is None:
        payload.pop("image_file", None)
        payload["image_error"] = "截图写入磁盘失败"
        logger.warning("PC 预览截图写入磁盘失败: filename=%s bytes=%d",
                       filename, len(data))
        return False

    quality = str(payload.get("image_quality") or "").strip().lower()
    payload.pop("image_mime", None)      # 成功行只留契约 §1 的四个字段
    payload.pop("image_error", None)
    payload["image_file"] = rel_path
    payload["image_bytes"] = len(data)
    payload["image_quality"] = (quality if quality in _IMAGE_QUALITIES
                                else _IMAGE_QUALITY_DEFAULT)
    payload["image_sha256"] = hashlib.sha256(data).hexdigest()
    logger.debug("PC 预览截图已落盘: file=%s bytes=%d", rel_path, len(data))
    return True


# ============ API 端点 ============


@router.post("/sync")
async def sync_pc_data(data: PcSyncRequest, request: Request):
    """接收 PC 感知数据（含可选的预览上传）并落盘

    认证由 AuthMiddleware 处理（需 Bearer token）。
      - `event.type == "pc_preview"`：预览事件，写
        daily/{date}/pc_preview.jsonl（契约 §3.1，绝不混入 perception.jsonl）；
        带 `image_base64` 时先解码校验再写 daily/{date}/screenshots/，行内换成
        `image_file`/`image_bytes`/`image_quality`/`image_sha256`，失败改留
        `image_error`（契约 §3.2，事件照常写入；行内绝不出现 base64）；
        契约 2026-11-26 §2.1：按 (`_agent_id`, 事件日期, `payload.frame_id`)
        做进程内存幂等去重，重复帧不写 JSONL/截图，只计 `deduped_count`；
      - 其它类型：维持旧行为，写 daily/{date}/perception.jsonl。

    响应恒含 `success` / `count` / `total` / `preview_count` / `image_count` /
    `deduped_count`：`count` 为实际写入总条数（不含被去重跳过的帧），
    `preview_count` 为其中的预览条数，`image_count` 为写入成功的截图数，
    `deduped_count` 为命中重复而被跳过（未落盘）的预览帧数；空批次全 0。
    """
    if not data.events:
        return {"success": True, "count": 0, "total": 0,
                "preview_count": 0, "image_count": 0, "deduped_count": 0}

    success_count = 0
    preview_count = 0
    image_count = 0
    deduped_count = 0
    for event in data.events:
        date_str: Optional[str] = None
        claimed_frame: Optional[str] = None
        try:
            # date_str 必须由原始 event.t_iso 推导，绝不能用 entry["t_iso"]
            # （后者缺失时已兜底为 now，会把迟到事件错标成今天）。
            date_str = _event_date(event.t_iso)
            if event.type == _PREVIEW_EVENT_TYPE:
                # 契约 §3.1 条目形状：type/t_iso/_source/_agent_id/_agent_name/
                # payload（预览条目不含 t 字段，payload 原样保留文本与元数据）。
                payload = _make_payload(event)
                # 契约 2026-11-26 §2.1：幂等去重判定必须发生在写 JSONL 与写截图
                # 之前；payload.frame_id 缺失（旧引擎）时不参与去重，照常写。
                frame_id = payload.get("frame_id")
                if not (isinstance(frame_id, str) and frame_id.strip()):
                    frame_id = None
                if frame_id is not None:
                    if not _claim_preview_frame(data.agent_id, frame_id, date_str):
                        deduped_count += 1
                        logger.debug("PC 预览重复帧已跳过: agent=%s frame_id=%s",
                                     data.agent_id, frame_id)
                        continue
                    claimed_frame = frame_id
                # 截图（契约 §3.2）先落盘再写行：成功后 payload 换成路径与摘要，
                # 失败留 image_error，image_base64 无论如何都不进 JSONL。
                if _persist_preview_image(payload, event.t_iso, date_str):
                    image_count += 1
                entry = {
                    "type": event.type,
                    "t_iso": event.t_iso or _now_iso(),
                    "payload": payload,
                    "_source": "pc_sensor",
                    "_agent_id": data.agent_id,
                    "_agent_name": data.agent_name,
                }
                if append_preview(entry, date_str=date_str):
                    success_count += 1
                    preview_count += 1
                elif claimed_frame is not None:
                    # 行没有落盘：撤销登记，让上报队列的重试还能写成功
                    _release_preview_frame(data.agent_id, claimed_frame, date_str)
                    claimed_frame = None
            else:
                entry = {
                    "type": event.type,
                    "t": event.t or _now_str(),
                    "t_iso": event.t_iso or _now_iso(),
                    "payload": _make_payload(event),
                    "_source": "pc_sensor",
                    "_agent_id": data.agent_id,
                    "_agent_name": data.agent_name,
                }
                if append_perception(entry, auto_type=False, date_str=date_str):
                    success_count += 1
        except Exception as e:
            # 已登记但没写成功的帧要撤销登记，否则重试会被误判成重复而丢弃
            if claimed_frame is not None:
                _release_preview_frame(data.agent_id, claimed_frame, date_str)
                claimed_frame = None
            logger.warning("写入 PC 感知事件失败: %s", e)

    # 预览条数、截图数、去重数与总条数分开记录；不打印任何 payload 正文
    # （预览文本可能含用户内容）。
    logger.info("PC 数据已接收: agent=%s(%s), 总数=%d, 成功=%d, 其中预览=%d, "
                "截图=%d, 去重=%d",
                data.agent_id, data.agent_name or "", len(data.events),
                success_count, preview_count, image_count, deduped_count)

    return {"success": True, "count": success_count,
            "total": len(data.events), "preview_count": preview_count,
            "image_count": image_count, "deduped_count": deduped_count}
