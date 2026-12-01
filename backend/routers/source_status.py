# -*- coding: utf-8 -*-
"""数据源状态路由：``POST /api/clients/state`` + ``GET /api/sources/status``。

契约真源 ``docs/dev/api-sources-status.md``（唯一实现口径）：

- 鉴权沿用全局 Bearer 中间件（两个路径都不在 PUBLIC_PATHS）。
- 错误响应固定 ``{"detail": ...}`` 形状，不套项目的 success/error 信封。
  因此所有错误都返回 :class:`JSONResponse`，**不走** ``raise HTTPException``
  —— ``core/errors.py`` 的全局处理器会把 HTTPException 改写成
  ``{"success": false, "error": {...}}``，与契约冲突。
- 校验失败 400（字段名开头）、请求体超过 64 KiB 返回 413、未授权 401。
- 客户端状态写盘失败契约未定义，本实现返回 503（临时不可用、可重试），
  见 ``services/client_state_store.py`` 模块说明。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from services import client_state_store, source_status

logger = logging.getLogger(__name__)

router = APIRouter(tags=["sources"])

MAX_BODY_BYTES = 64 * 1024
MAX_SOURCE_CONFIG_BYTES = 8 * 1024
MAX_SETTINGS_BYTES = 16 * 1024
MAX_SOURCES = 64
MAX_RULES = 32
MAX_RULE_TEXT = 128


def _error(status_code: int, detail: str) -> JSONResponse:
    """契约错误形状：固定 ``{"detail": ...}``（绕过全局 success/error 信封）。"""
    return JSONResponse(status_code=status_code, content={"detail": detail})


def _json_bytes(value: Any) -> int:
    """紧凑 UTF-8 JSON 序列化字节数；不可序列化抛 ValueError。"""
    try:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("必须是 JSON 可表示的值") from exc
    return len(raw.encode("utf-8"))


def _validation_detail(exc: ValidationError) -> str:
    """把首个 pydantic 校验错误压成 ``"<字段> <原因>"``。"""
    errors = exc.errors()
    if not errors:
        return "请求体校验失败"
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc", ()))
    message = str(first.get("msg") or "校验失败")
    return f"{location} {message}" if location else message


class RuleItem(BaseModel):
    """客户端级/来源级规则条目（契约：key/label/value 均 1..128 字符）。"""

    model_config = ConfigDict(extra="ignore")

    key: str = Field(..., min_length=1, max_length=MAX_RULE_TEXT)
    label: str = Field(..., min_length=1, max_length=MAX_RULE_TEXT)
    value: str = Field(..., min_length=1, max_length=MAX_RULE_TEXT)


class SourceItem(BaseModel):
    """单个数据源的开关/运行态/配置快照。"""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=64)
    group: str = Field(default="", max_length=64)
    enabled: Optional[bool] = None
    running: Optional[bool] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    rules: List[RuleItem] = Field(default_factory=list, max_length=MAX_RULES)
    detail: str = Field(default="", max_length=500)

    @field_validator("config")
    @classmethod
    def _config_size(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        if _json_bytes(value) > MAX_SOURCE_CONFIG_BYTES:
            raise ValueError("config 超过 8 KiB")
        return value


class ClientStateReport(BaseModel):
    """``POST /api/clients/state`` 请求体（未知字段忽略，向后兼容）。"""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    schema_version: int = Field(..., alias="schema")
    client_type: Literal["phone", "pc"]
    client_id: str = Field(..., min_length=1, max_length=64)
    client_name: str = Field(default="", max_length=128)
    app_version: str = Field(default="", max_length=64)
    platform: str = Field(default="", max_length=64)
    reported_at: Optional[str] = None
    sources: List[SourceItem] = Field(default_factory=list, max_length=MAX_SOURCES)
    settings: Dict[str, Any] = Field(default_factory=dict)
    rules: List[RuleItem] = Field(default_factory=list, max_length=MAX_RULES)

    @field_validator("settings")
    @classmethod
    def _settings_size(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        if _json_bytes(value) > MAX_SETTINGS_BYTES:
            raise ValueError("settings 超过 16 KiB")
        return value


def _resolve_user(request: Request) -> Optional[str]:
    return getattr(request.state, "user_id", None) or None


@router.post("/clients/state")
async def post_client_state(request: Request):
    """接收手机/PC 的客户端状态快照（开关 + 规则 + 配置），覆盖式存储。"""
    user_id = _resolve_user(request)
    if not user_id:
        return _error(401, "未授权访问，请先登录")

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_BODY_BYTES:
                return _error(413, "上报内容超过 64 KiB")
        except ValueError:
            pass
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return _error(413, "上报内容超过 64 KiB")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "请求体不是合法 JSON")
    if not isinstance(payload, dict):
        return _error(400, "请求体必须是 JSON 对象")

    # 先用干净的中文消息覆盖契约点名的两个枚举字段，再走完整 pydantic 校验。
    schema_value = payload.get("schema")
    if isinstance(schema_value, bool) or schema_value != 1:
        return _error(400, "schema 必须为 1")
    if payload.get("client_type") not in ("phone", "pc"):
        return _error(400, "client_type 必须为 phone 或 pc")

    try:
        report = ClientStateReport.model_validate(payload)
    except ValidationError as exc:
        return _error(400, _validation_detail(exc))

    # 规整后的紧凑序列化仍可能比原始请求大（默认值补齐），同样按契约上限拦截。
    normalized = report.model_dump(by_alias=False)
    if _json_bytes(report.model_dump(by_alias=True)) > MAX_BODY_BYTES:
        return _error(413, "上报内容超过 64 KiB")

    try:
        received_at = client_state_store.save_client_state(user_id, normalized)
    except client_state_store.ClientStateStoreError:
        return _error(503, "客户端状态存储失败")

    logger.info(
        "[ClientState] 已接收上报: user=%s type=%s client=%s sources=%d",
        user_id,
        normalized["client_type"],
        normalized["client_id"],
        len(normalized["sources"]),
    )
    return {
        "status": "ok",
        "client_type": normalized["client_type"],
        "client_id": normalized["client_id"],
        "received_at": received_at,
    }


@router.get("/sources/status")
def get_sources_status(request: Request):
    """聚合返回客户端状态 + 服务端数据源状态；仅组装异常返回 500。"""
    user_id = _resolve_user(request)
    if not user_id:
        return _error(401, "未授权访问，请先登录")
    try:
        return source_status.collect_status(user_id)
    except Exception as exc:  # noqa: BLE001 - 契约固定 500 + detail
        logger.exception("[SourceStatus] 数据源状态聚合失败: %s", exc)
        return _error(500, "数据源状态检查失败")
