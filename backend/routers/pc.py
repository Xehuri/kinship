# -*- coding: utf-8 -*-
"""
PC 感知数据接收路由

接收 Windows Agent 采集的 PC 感知数据（聚焦窗口、无人状态、屏幕锁屏等），
写入 perception.jsonl，与手机感知数据统一存储。

另接收「数据预览」可选上传的 `pc_preview` 事件（契约 §2.2 / §3）：纯文本与
元数据（不含任何图片），落 daily/{date}/pc_preview.jsonl，绝不混入
perception.jsonl。

认证方式：使用后端 AuthMiddleware，Agent 需先登录获取 Bearer token。
"""

import logging
from typing import List, Optional, Any
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Request
from pydantic import BaseModel

from services.perception_store import append_perception
from services.preview_store import append_preview

logger = logging.getLogger(__name__)
CST = timezone(timedelta(hours=8))

router = APIRouter(prefix="/api/pc", tags=["PC感知"])

# 预览数据事件类型（契约 §3.2：走 append_preview，其它类型仍走 append_perception）
_PREVIEW_EVENT_TYPE = "pc_preview"


# ============ Pydantic 模型 ============


class PcEventPayload(BaseModel):
    """单条 PC 感知事件的数据体

    前半为旧事件字段（pc_window / pc_idle / pc_screen，保持兼容）；
    后半为契约 §2.2 的 `pc_preview` 预览字段（纯文本与元数据，不含任何图片/
    base64）。全部 Optional，旧事件不传这些键照旧可用。
    """
    process: Optional[str] = None
    title: Optional[str] = None
    pid: Optional[int] = None
    state: Optional[str] = None
    idle_seconds: Optional[int] = None
    # ---- pc_preview（契约 §2.2 / §3.2）----
    frame_id: Optional[str] = None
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
    # 字段（缩略图/整图 JPEG/base64 等一律不在白名单内，即使误传也会被丢弃）。
    "pc_preview": [
        "frame_id", "ts", "process", "title", "url", "trigger",
        "trigger_detail", "text_source", "text", "text_chars",
        "ocr_engine", "ocr_text", "ocr_ms", "ocr_skip", "elements",
        "change_ratio", "aligned", "deduped_hits", "width", "height",
        "truncated",
    ],
}


def _make_payload(event: PcEvent) -> dict[str, Any]:
    """根据事件类型提取有效 payload 字段"""
    fields = _PAYLOAD_FIELDS.get(event.type, [])
    raw = event.payload.model_dump() if hasattr(event.payload, 'model_dump') else event.payload.dict()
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


# ============ API 端点 ============


@router.post("/sync")
async def sync_pc_data(data: PcSyncRequest, request: Request):
    """接收 PC 感知数据（含可选的预览上传）并落盘

    认证由 AuthMiddleware 处理（需 Bearer token）。
      - `event.type == "pc_preview"`：纯文本与元数据的预览事件，写
        daily/{date}/pc_preview.jsonl（契约 §3.1，绝不混入 perception.jsonl）；
      - 其它类型：维持旧行为，写 daily/{date}/perception.jsonl。

    响应：`count` 为总成功条数，`preview_count` 为其中预览条数。
    """
    if not data.events:
        return {"success": True, "count": 0, "total": 0, "preview_count": 0}

    success_count = 0
    preview_count = 0
    for event in data.events:
        try:
            # date_str 必须由原始 event.t_iso 推导，绝不能用 entry["t_iso"]
            # （后者缺失时已兜底为 now，会把迟到事件错标成今天）。
            date_str = _event_date(event.t_iso)
            if event.type == _PREVIEW_EVENT_TYPE:
                # 契约 §3.1 条目形状：type/t_iso/_source/_agent_id/_agent_name/
                # payload（预览条目不含 t 字段，payload 原样保留文本与元数据）。
                entry = {
                    "type": event.type,
                    "t_iso": event.t_iso or _now_iso(),
                    "payload": _make_payload(event),
                    "_source": "pc_sensor",
                    "_agent_id": data.agent_id,
                    "_agent_name": data.agent_name,
                }
                if append_preview(entry, date_str=date_str):
                    success_count += 1
                    preview_count += 1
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
            logger.warning("写入 PC 感知事件失败: %s", e)

    # 预览条数与总条数分开记录；不打印任何 payload 正文（预览文本可能含用户内容）。
    logger.info("PC 数据已接收: agent=%s(%s), 总数=%d, 成功=%d, 其中预览=%d",
                data.agent_id, data.agent_name or "", len(data.events),
                success_count, preview_count)

    return {"success": True, "count": success_count,
            "total": len(data.events), "preview_count": preview_count}
