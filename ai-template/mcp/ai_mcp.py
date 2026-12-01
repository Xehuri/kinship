#!/usr/bin/env python3
"""
MCP Server for {项目名称}.

This server provides tools to interact with the backend AI system:
phone notifications, reminders, TTS voice synthesis, and data source status.

API Base: https://localhost:8768  (后端 HTTPS，端口从 config.yaml 读取)
WebSocket: wss://localhost:8768/ws

认证：优先读取 backend/config/auth.json 中的长期 service token（kind="service"），
若不存在则回退到 config.yaml 的 auth 用户名/密码登录（兼容旧配置）。
"""

from typing import Optional
from enum import Enum
import json
import threading
import time
import ssl
import httpx
from pydantic import BaseModel, Field, ConfigDict
from mcp.server.fastmcp import FastMCP

# Initialize MCP server
mcp = FastMCP("ai_mcp")

# Constants
# 从 config.yaml 读取端口
# ai_mcp.py 在 ai/mcp/ 下，需要上3层到项目根
import os
import yaml
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# 后端实际加载的是项目根 config.yaml（backend/config/config.yaml 不存在）
_CONFIG_PATH = os.path.join(_PROJECT_ROOT, "config.yaml")
try:
    with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
        _cfg = yaml.safe_load(f)
    _PORT = _cfg.get("server", {}).get("https_port", 8768)
except Exception:
    _PORT = 8768  # 默认（与后端 config.yaml https_port 一致）

AGENT_API_BASE_URL = f"https://localhost:{_PORT}"

# 自定义 SSL context：信任自签名证书（httpx verify=False 在部分 Python 版本上 SSL 握手失败）
_INSECURE_SSL_CTX = ssl.create_default_context()
_INSECURE_SSL_CTX.check_hostname = False
_INSECURE_SSL_CTX.verify_mode = ssl.CERT_NONE

# 认证头缓存 + 过期时间（token 有效期 24h，提前 1h 刷新）
_AUTH_HEADERS_CACHE = None      # None=未尝试, {}=失败不缓存, 正常={"Authorization":..."}
_AUTH_HEADERS_LOCK = threading.Lock()
_AUTH_TOKEN_EXPIRY = 0.0        # token 过期时间戳

def _load_service_token() -> str:
    """按候选路径读取长期 service token（存在且可解析才用）。

    候选顺序：
    a) <_PROJECT_ROOT>/backend/config/auth.json（仓库根布局，保持原优先级）
    b) $AXEUH_AUTH_STATE_DIR/auth.json，其次 $AEUH_AUTH_STATE_DIR/auth.json
    c) <_PROJECT_ROOT>/auth/auth.json（生产布局，Loom 以 kinship-data/ai 为 cwd 时命中）

    优先选择 kind=="service" 的 token；若存在多个则取 expires_at 最晚的一个。
    没有 service token 时回退到 expires_at 最晚的任意 token；都没有或全部读取
    失败则返回 ""。不抛异常、不回显 token。
    """
    _auth_paths = [os.path.join(_PROJECT_ROOT, "backend", "config", "auth.json")]
    for _env_name in ("AXEUH_AUTH_STATE_DIR", "AEUH_AUTH_STATE_DIR"):
        _state_dir = os.environ.get(_env_name)
        if _state_dir:
            _auth_paths.append(os.path.join(_state_dir, "auth.json"))
    _auth_paths.append(os.path.join(_PROJECT_ROOT, "auth", "auth.json"))
    for _auth_path in _auth_paths:
        try:
            with open(_auth_path, "r", encoding="utf-8") as f:
                _auth = json.load(f)
            _tokens = _auth.get("tokens", {})
            if not isinstance(_tokens, dict) or not _tokens:
                continue
            _entries = [
                (tid, t) for tid, t in _tokens.items() if isinstance(t, dict)
            ]
            if not _entries:
                continue
            _service = [(tid, t) for tid, t in _entries if t.get("kind") == "service"]
            _pool = _service if _service else _entries
            # 取 expires_at 最晚的一条；非法/缺失值按空串排序，不抛异常
            _best_id, _ = max(
                _pool, key=lambda kv: str(kv[1].get("expires_at", "") or "")
            )
            if _best_id:
                return _best_id
        except (
            FileNotFoundError,
            json.JSONDecodeError,
            OSError,
            AttributeError,
            TypeError,
            ValueError,
        ):
            continue
    return ""


def _get_auth_headers(force_refresh: bool = False) -> dict:
    """获取认证头，自动登录 + 过期刷新，失败不缓存永久"""
    global _AUTH_HEADERS_CACHE, _AUTH_TOKEN_EXPIRY
    # 有未过期 token 则直接返回
    if not force_refresh and _AUTH_HEADERS_CACHE and time.time() < _AUTH_TOKEN_EXPIRY:
        return _AUTH_HEADERS_CACHE
    with _AUTH_HEADERS_LOCK:
        if not force_refresh and _AUTH_HEADERS_CACHE and time.time() < _AUTH_TOKEN_EXPIRY:
            return _AUTH_HEADERS_CACHE
        # 优先使用 backend/config/auth.json 中的长期 service token
        _service_token = _load_service_token()
        if _service_token:
            _AUTH_HEADERS_CACHE = {"Authorization": f"Bearer {_service_token}"}
            _AUTH_TOKEN_EXPIRY = time.time() + 82800  # 23h
            return _AUTH_HEADERS_CACHE
        # 回退：config.yaml 用户名/密码登录（兼容旧配置）
        try:
            _username = _cfg.get("auth", {}).get("username", "")
            _password = _cfg.get("auth", {}).get("password", "")
            if _username and _password:
                with httpx.Client(transport=httpx.HTTPTransport(verify=_INSECURE_SSL_CTX), timeout=10) as _cli:
                    _resp = _cli.post(f"{AGENT_API_BASE_URL}/login",
                        json={"username": _username, "password": _password})
                if _resp.status_code == 200:
                    _token = _resp.json().get("token", "")
                    if _token:
                        _AUTH_HEADERS_CACHE = {"Authorization": f"Bearer {_token}"}
                        _AUTH_TOKEN_EXPIRY = time.time() + 82800  # 23h（token实际24h）
                        return _AUTH_HEADERS_CACHE
        except Exception:
            pass
    # 返回空但不缓存失败，下次调用重新尝试
    return {}

def _clear_auth_cache():
    """强制清除认证缓存（401时调用）"""
    global _AUTH_HEADERS_CACHE, _AUTH_TOKEN_EXPIRY
    _AUTH_HEADERS_CACHE = None
    _AUTH_TOKEN_EXPIRY = 0.0


# ============ Enums ============

class ResponseFormat(str, Enum):
    """Output format for tool responses."""
    MARKDOWN = "markdown"
    JSON = "json"


# ============ Shared Utilities ============

async def _make_api_request(
    endpoint: str,
    method: str = "GET",
    json_data: Optional[dict] = None,
    params: Optional[dict] = None,
    base_url: str = AGENT_API_BASE_URL
) -> dict:
    """Reusable function for all API calls. 自动处理401→重登录→重试。"""
    response = None
    for attempt in range(2):  # 最多重试1次
        transport = httpx.AsyncHTTPTransport(verify=_INSECURE_SSL_CTX)
        async with httpx.AsyncClient(transport=transport, timeout=30.0, headers=_get_auth_headers(force_refresh=(attempt > 0))) as client:
            url = f"{base_url}{endpoint}"
            response = await client.request(
                method,
                url,
                json=json_data,
                params=params
            )
            if response.status_code == 401 and attempt == 0:
                _clear_auth_cache()
                continue  # 清除缓存后重试
            response.raise_for_status()
            return response.json()
    # 重试后仍然401
    assert response is not None
    raise httpx.HTTPStatusError("401 after retry", request=response.request, response=response)


def _handle_api_error(e: Exception) -> str:
    """Consistent error formatting across all tools."""
    if isinstance(e, httpx.HTTPStatusError):
        if e.response.status_code == 401:
            return "Error: Authentication failed. Token may be expired."
        elif e.response.status_code == 404:
            return "Error: Resource not found. Please check the ID is correct."
        elif e.response.status_code == 403:
            return "Error: Permission denied. You don't have access to this resource."
        elif e.response.status_code == 429:
            return "Error: Rate limit exceeded. Please wait before making more requests."
        elif e.response.status_code == 500:
            return f"Error: Server error. The backend may not be running on localhost:{_PORT}."
        return f"Error: API request failed with status {e.response.status_code}"
    elif isinstance(e, httpx.ConnectError):
        return f"Error: Cannot connect to backend. Make sure the backend is running on https://localhost:{_PORT}"
    elif isinstance(e, httpx.TimeoutException):
        return "Error: Request timed out. Please try again."
    return f"Error: Unexpected error occurred: {type(e).__name__}"


# ── 手机 App 通知工具 ────────────────────────────

class NotificationInput(BaseModel):
    """发送手机通知的输入参数"""
    model_config = ConfigDict(extra="forbid")
    
    title: str = Field(..., description="通知标题，如'系统提醒'、'任务完成'")
    content: str = Field(..., description="通知正文，简要说明通知内容")
    
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="输出格式 (markdown/json)"
    )


@mcp.tool(
    name="send_notification",
    annotations={
        "title": "Send Phone Notification",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def send_notification(params: NotificationInput) -> str:
    """给用户的手机发送一条系统通知。
    
    当你想提醒用户重要事项、系统状态、任务完成、倒计时等场景时使用。
    通知会推送至用户的 Android 手机并在通知栏显示。
    
    Args:
        params (NotificationInput): Validated input containing:
            - title: 通知标题 (required)
            - content: 通知正文 (required)
    
    Returns:
        str: 通知发送结果。
    """
    try:
        data = await _make_api_request(
            "/api/notification/send",
            method="POST",
            json_data={"title": params.title, "content": params.content},
            base_url=AGENT_API_BASE_URL
        )
        
        if params.response_format == ResponseFormat.JSON:
            return json.dumps(data, indent=2, ensure_ascii=False)
        
        status = data.get("status", "error")
        if status in ("ok", "sent"):
            return f"通知已发送: {params.title}"
        else:
            return f"通知发送失败: {data.get('message', '未知错误')}"
    
    except Exception as e:
        return _handle_api_error(e)


# ── AI 提醒板工具（v2 单文本板）─────────────────────
# 后端持久化存储（users/{user}/reminders.json，重启不丢），
# Android 桌面小部件轮询 GET /api/reminders 滚动渲染全文。
# 领域模型 = 每用户一块常驻文本板：无条目 id、无完成/删除生命周期，
# 标准工作流 = list_reminders 读全文 → 编辑 → send_reminder 整块覆盖（空串=清空）。
# 用户身份由服务端按认证 token 推导，此处不传 user_id。

# 全文上限（字符）：去首尾空白后校验，与后端 reminders_store.MAX_TEXT_LEN 保持一致
# （ai_mcp 为独立进程脚本，不 import 后端模块，数值在此单点重复并注明来源）
MAX_BOARD_TEXT_LEN = 2000


def _fmt_board_ts(ts) -> str:
    """unix 秒 → 可读时刻字符串（非法值回退原始字符串，绝不让渲染崩溃）。"""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ts)))
    except (TypeError, ValueError, OSError):
        return str(ts)


class ReminderSendInput(BaseModel):
    """整块覆盖提醒板的输入参数"""
    model_config = ConfigDict(extra="forbid")

    text: str = Field(
        ...,
        description=(
            f"提醒板全文（整块覆盖；去首尾空白后上限 {MAX_BOARD_TEXT_LEN} 字符；"
            "空串 = 清空整块提醒板）"
        ),
    )

    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="输出格式 (markdown/json)"
    )


@mcp.tool(
    name="send_reminder",
    annotations={
        "title": "Overwrite Reminder Board",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True
    }
)
async def send_reminder(params: ReminderSendInput) -> str:
    """整块覆盖写入桌面"AI 提醒"板（单一文本板模型）。

    标准工作流：先用 list_reminders 读当前全文 → 在其基础上编辑（增改删）→
    send_reminder 写回整段（传空串 "" = 清空提醒板）。
    本工具是全量覆盖：没包含进 text 的旧内容会直接消失，务必先读后写。
    提醒板没有逐条完成/删除操作——"读-改-写回"循环就是它的整个生命周期。

    当用户让你记住某件事、交代待办、或要求增改删提醒内容时使用。
    与 send_notification 的区别：通知是一次性推送，提醒板是长期可见的当前待办全文。

    Args:
        params (ReminderSendInput): Validated input containing:
            - text: 提醒板全文 (required，整块覆盖)

    Returns:
        str: 写入结果（"提醒板已更新（时刻）"或"已清空"）或 JSON。
    """
    try:
        data = await _make_api_request(
            "/api/reminders",
            method="POST",
            json_data={"text": params.text},
            base_url=AGENT_API_BASE_URL
        )

        if params.response_format == ResponseFormat.JSON:
            return json.dumps(data, indent=2, ensure_ascii=False)

        if "text" not in data:
            return f"提醒板写入失败: {data.get('detail', data.get('message', '未知错误'))}"
        if data["text"] == "":
            return "提醒板已清空"
        return f"提醒板已更新（{_fmt_board_ts(data.get('updated_at', 0))}）"

    except Exception as e:
        return _handle_api_error(e)


class ReminderListInput(BaseModel):
    """读取提醒板的输入参数（v2：板只有一块，无任何过滤参数）"""
    model_config = ConfigDict(extra="forbid")

    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="输出格式 (markdown/json)"
    )


@mcp.tool(
    name="list_reminders",
    annotations={
        "title": "Read Reminder Board",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def list_reminders(params: ReminderListInput) -> str:
    """读取当前用户"AI 提醒"板的全文（单一文本板，v1 清单/状态过滤已废除）。

    标准工作流第一步：send_reminder 整块覆盖之前必须先经本工具读回当前全文，
    在其基础上编辑后整段写回——否则没写回的旧内容会丢失。
    用户问"我现在的提醒/待办有哪些"时也用它。

    Args:
        params (ReminderListInput): Validated input containing:
            - response_format: markdown/json (optional)

    Returns:
        str: markdown 模式 = 围栏代码块原样包裹板内全文 + updated_at 行；
        JSON 模式 = 后端原始信封 {"text","updated_at"}。
    """
    try:
        data = await _make_api_request(
            "/api/reminders",
            method="GET",
            base_url=AGENT_API_BASE_URL
        )

        if params.response_format == ResponseFormat.JSON:
            return json.dumps(data, indent=2, ensure_ascii=False)

        text = data.get("text", "")
        ts = data.get("updated_at", 0)
        if not text:
            return f"提醒板当前为空（updated_at={ts}）"
        return (
            f"提醒板全文（updated_at={ts}，{_fmt_board_ts(ts)}）:\n"
            f"```\n{text}\n```"
        )

    except Exception as e:
        return _handle_api_error(e)


# ── TTS 语音合成工具 ─────────────────────────────

class TtsSpeakInput(BaseModel):
    """TTS语音合成输入参数"""
    model_config = ConfigDict(extra="forbid")
    
    text: str = Field(..., description="要朗读的文本内容")
    voice: str = Field(default="mimo_default", description="音色，默认mimo_default")
    style: Optional[str] = Field(default=None, description="风格，如开心、悲伤、东北话等")
    user_id: Optional[str] = Field(default=None, description="目标用户ID，不传则广播给所有用户")
    
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="输出格式 (markdown/json)"
    )


@mcp.tool(
    name="tts_speak",
    annotations={
        "title": "TTS Speak - Voice Synthesis",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def tts_speak(params: TtsSpeakInput) -> str:
    """使用TTS语音合成并播放文本。
    
    当需要语音回复用户时使用此工具。
    工具在成功发送请求后立即返回，不等待播放完成。
    说话人会听到这段语音。
    
    Args:
        params (TtsSpeakInput): Validated input containing:
            - text: 要朗读的文本内容 (required)
            - voice: 音色，默认mimo_default (optional)
            - style: 风格，如开心、悲伤、东北话等 (optional)
            - user_id: 目标用户ID，不传则广播给所有用户 (optional)
    
    Returns:
        str: TTS语音发送结果。
    """
    try:
        payload = {
            "text": params.text,
            "voice": params.voice or "mimo_default",
            "send_audio": True
        }
        if params.style:
            payload["style"] = params.style
        if params.user_id:
            payload["user_id"] = params.user_id
        
        data = await _make_api_request(
            "/api/screen/tts/speak",
            method="POST",
            json_data=payload,
            base_url=AGENT_API_BASE_URL
        )
        
        if params.response_format == ResponseFormat.JSON:
            return json.dumps(data, indent=2, ensure_ascii=False)
        
        if data.get("status") in ("ok", "sent"):
            preview = params.text[:50] + ("..." if len(params.text) > 50 else "")
            return f"TTS语音已成功发送: \"{preview}\""
        else:
            return f"TTS发送失败: {data.get('message', '未知错误')}"
    
    except Exception as e:
        return _handle_api_error(e)


# ── 数据源状态工具（GET /api/sources/status）──────────
# 契约真源：docs/dev/api-sources-status.md「工具面 / Loom MCP 工具」。
# 渲染拆成模块级纯函数（不读网络、不依赖 MCP），便于直接导入做无网测试；
# 所有字段读取都带兜底：缺失/类型不符一律降级为「未知」，绝不抛异常。

_SOURCES_UNKNOWN = "未知"
# 与 dsh 工具（harness-plugins/packages/kinship-tools）保持同一 markdown 口径：
# 单条配置/规则摘要最多 240 字符，客户端 state 枚举固定中文映射。
_SOURCES_SUMMARY_MAX_CHARS = 240
_SOURCES_STATE_LABELS = {
    "online": "在线",
    "stale": "已过期",
    "offline": "离线",
    "unknown": "未知",
}


def _sources_display_str(value):
    """只认非空字符串；其他类型/空白串视为缺失（None）。"""
    if isinstance(value, str) and value.strip() != "":
        return value
    return None


def _sources_display_num(value):
    """只认有限数值（bool 不算）；其他类型视为缺失（None）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def _sources_num_text(value) -> str:
    """数值 → 文本；非数值给「未知」；整数值的 float 按整数显示。"""
    number = _sources_display_num(value)
    if number is None:
        return _SOURCES_UNKNOWN
    if isinstance(number, float) and number.is_integer():
        return str(int(number))
    return str(number)


def _sources_mapping(value) -> dict:
    """值 → dict；不是对象时给空 dict（缺字段按无处理）。"""
    return value if isinstance(value, dict) else {}


def _sources_list(value) -> list:
    """值 → list；不是数组时给空 list。"""
    return value if isinstance(value, list) else []


def _sources_choice(value, default: str = "all") -> str:
    """枚举/字符串 → 小写取值；非法值回退 default。"""
    raw = getattr(value, "value", value)
    if not isinstance(raw, str):
        return default
    text = raw.strip().lower()
    return text if text else default


def _sources_clip(text: str) -> str:
    """单条摘要超过上限就截断，避免嵌套配置把回答撑爆。"""
    if len(text) > _SOURCES_SUMMARY_MAX_CHARS:
        return text[:_SOURCES_SUMMARY_MAX_CHARS] + "..."
    return text


def _sources_config_value(value) -> str:
    """配置值 → 稳定单行文本（与 dsh 的 configValueText 同口径）。"""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _sources_num_text(value)
    if value is None:
        return "null"
    try:
        return _sources_clip(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    except (TypeError, ValueError):
        return _SOURCES_UNKNOWN


def _sources_summary_config(value):
    """配置对象 → "k=v，k2=v2"；不是对象给 None，空对象给「无」。"""
    if not isinstance(value, dict):
        return None
    parts = [f"{key}={_sources_config_value(item)}" for key, item in value.items()]
    return _sources_clip("，".join(parts)) if parts else "无"


def _sources_summary_rules(value):
    """规则数组 → "标签=值，…"；不是数组给 None，空数组给「无」。"""
    if not isinstance(value, list):
        return None
    parts = []
    for rule in value:
        if not isinstance(rule, dict):
            continue
        label = (
            _sources_display_str(rule.get("label"))
            or _sources_display_str(rule.get("key"))
            or _SOURCES_UNKNOWN
        )
        if "value" in rule:
            value_text = _sources_config_value(rule.get("value"))
        else:
            value_text = _SOURCES_UNKNOWN
        parts.append(f"{label}={value_text}")
    return _sources_clip("，".join(parts)) if parts else "无"


def _sources_switch(enabled) -> str:
    """采集开关 → [开]/[关]/[未上报]（null/缺失 = 未上报）。"""
    if enabled is True:
        return "[开]"
    if enabled is False:
        return "[关]"
    return "[未上报]"


def _sources_client_matches(client, scope: str) -> bool:
    """该客户端是否属于过滤范围 all/phone/pc（与 dsh 的 clientMatches 同口径）。"""
    if scope == "all":
        return True
    return isinstance(client, dict) and client.get("client_type") == scope


def _sources_norm_filter(client) -> str:
    """client 过滤参数 → all/phone/pc（非法值按 all）。"""
    text = _sources_choice(client, "all")
    return text if text in ("all", "phone", "pc") else "all"


def _sources_counts(sources):
    """单个客户端的开关计数 → (开, 关, 未上报)；sources 不是数组时给 None。"""
    if not isinstance(sources, list):
        return None
    enabled = disabled = unknown = 0
    for item in sources:
        flag = item.get("enabled") if isinstance(item, dict) else None
        if flag is True:
            enabled += 1
        elif flag is False:
            disabled += 1
        else:
            unknown += 1
    return enabled, disabled, unknown


def _sources_counts_text(counts) -> str:
    """计数元组 → "开 N / 关 N / 未上报 N"；None 给「未知」。"""
    if counts is None:
        return _SOURCES_UNKNOWN
    return f"开 {counts[0]} / 关 {counts[1]} / 未上报 {counts[2]}"


def _sources_client_heading(client: dict) -> str:
    """`## 名称（类型，id=...）`；id 与名称相同则不重复。"""
    cid = _sources_display_str(client.get("client_id"))
    name = _sources_display_str(client.get("name")) or cid or "未知客户端"
    ctype = _sources_display_str(client.get("client_type")) or "未知类型"
    id_part = f"，id={cid}" if cid is not None and cid != name else ""
    return f"## {name}（{ctype}{id_part}）"


def _sources_state_line(client: dict) -> str:
    """`- 在线态：online（在线）`；缺失给未知。"""
    state = _sources_display_str(client.get("state"))
    if state is None:
        return f"- 在线态：{_SOURCES_UNKNOWN}"
    label = _SOURCES_STATE_LABELS.get(state)
    return f"- 在线态：{state}" if label is None else f"- 在线态：{state}（{label}）"


def _sources_last_seen_line(client: dict) -> str:
    """`- 最后在线：<ISO>（N 秒前）`；缺字段按未知/省略。"""
    last_seen = _sources_display_str(client.get("last_seen")) or _SOURCES_UNKNOWN
    age = _sources_display_num(client.get("last_seen_age_s"))
    suffix = "" if age is None else f"（{_sources_num_text(age)} 秒前）"
    return f"- 最后在线：{last_seen}{suffix}"


def _sources_presence_line(client: dict) -> str:
    """presence 摘要：手机电量/前台/锁屏，PC agent 名与最后事件。"""
    presence = client.get("presence")
    if not isinstance(presence, dict):
        return f"- presence：{_SOURCES_UNKNOWN}"
    parts = []
    battery = _sources_display_num(presence.get("battery"))
    if battery is not None:
        parts.append(f"电量 {_sources_num_text(battery)}%")
    foreground = _sources_display_str(presence.get("foreground_app"))
    if foreground is not None:
        parts.append(f"前台应用 {foreground}")
    locked = presence.get("locked")
    if isinstance(locked, bool):
        parts.append("已锁屏" if locked else "未锁屏")
    agent = _sources_display_str(presence.get("agent_name"))
    if agent is not None:
        parts.append(f"agent_name={agent}")
    last_event = _sources_display_str(presence.get("last_event_at"))
    if last_event is not None:
        parts.append(f"last_event_at={last_event}")
    return f"- presence：{'，'.join(parts) if parts else '无'}"


def _sources_report_line(client: dict) -> str:
    """上报新鲜度行；从未上报时明确写「未上报」。"""
    report = client.get("report")
    if not isinstance(report, dict):
        return "- 上报：未上报"
    parts = []
    received = _sources_display_str(report.get("received_at"))
    if received is not None:
        parts.append(f"收到于 {received}")
    age = _sources_display_num(report.get("age_s"))
    if age is not None:
        parts.append(f"{_sources_num_text(age)} 秒前")
    fresh = report.get("fresh")
    if isinstance(fresh, bool):
        parts.append("新鲜" if fresh else "已过期")
    return f"- 上报：{'，'.join(parts) if parts else '已上报'}"


def _render_sources_source(source) -> str:
    """一个数据源 → 一行（[开]/[关]/[未上报] + 详情/配置/规则摘要），非对象降级。"""
    if not isinstance(source, dict):
        return f"  - [未上报] {_SOURCES_UNKNOWN}"
    sid = _sources_display_str(source.get("id"))
    name = _sources_display_str(source.get("name")) or sid or _SOURCES_UNKNOWN
    parts = []
    if source.get("known") is False:
        parts.append("客户端自报")
    detail = _sources_display_str(source.get("detail"))
    if detail is not None:
        parts.append(f"详情 {detail}")
    config = _sources_summary_config(source.get("config"))
    if config is not None:
        parts.append(f"配置 {config}")
    rules = _sources_summary_rules(source.get("rules"))
    if rules is not None:
        parts.append(f"规则 {rules}")
    id_part = f"（{sid}）" if sid is not None and sid != name else ""
    suffix = "" if not parts else "：" + "；".join(parts)
    return f"  - {_sources_switch(source.get('enabled'))} {name}{id_part}{suffix}"


def _render_sources_client(client) -> str:
    """一个客户端 → full 模式 markdown 块（与 dsh 的 fullClientBlock 同口径）。"""
    if not isinstance(client, dict):
        return f"## {_SOURCES_UNKNOWN}\n- 在线态：{_SOURCES_UNKNOWN}"
    sources = client.get("sources")
    lines = [
        _sources_client_heading(client),
        _sources_state_line(client),
        _sources_last_seen_line(client),
        _sources_presence_line(client),
        _sources_report_line(client),
        f"- 开关计数：{_sources_counts_text(_sources_counts(sources))}",
    ]
    if not isinstance(sources, list):
        lines.append(f"- 数据源：{_SOURCES_UNKNOWN}")
    elif not sources:
        lines.append("- 数据源：无")
    else:
        lines.append("- 数据源：")
        for source in sources:
            lines.append(_render_sources_source(source))
    lines.append(f"- 客户端配置：{_sources_summary_config(client.get('settings')) or '未上报'}")
    lines.append(f"- 客户端规则：{_sources_summary_rules(client.get('rules')) or '未上报'}")
    return "\n".join(lines)


def _sources_health_row(row) -> str:
    """服务端健康一行：status + 名称/id + last_sync/records/detail。"""
    if not isinstance(row, dict):
        return f"- {_SOURCES_UNKNOWN}：状态{_SOURCES_UNKNOWN}"
    status = _sources_display_str(row.get("status")) or _SOURCES_UNKNOWN
    sid = _sources_display_str(row.get("id"))
    name = _sources_display_str(row.get("name")) or sid or _SOURCES_UNKNOWN
    id_part = f"（{sid}）" if sid is not None and sid != name else ""
    detail = _sources_display_str(row.get("detail")) or "无"
    last_sync = _sources_display_str(row.get("last_sync")) or _SOURCES_UNKNOWN
    records = _sources_num_text(row.get("records"))
    return f"- {status} {name}{id_part}：last_sync={last_sync}，records={records}，detail={detail}"


def _sources_services_line(services) -> str:
    """编排服务一行：id=state（reason_code，detail）；非数组/空数组降级。"""
    if not isinstance(services, list):
        return f"- 编排服务：{_SOURCES_UNKNOWN}"
    if not services:
        return "- 编排服务：无"
    parts = []
    for service in services:
        if not isinstance(service, dict):
            continue
        sid = _sources_display_str(service.get("id")) or _SOURCES_UNKNOWN
        state = _sources_display_str(service.get("state")) or _SOURCES_UNKNOWN
        extra = [
            item for item in (
                _sources_display_str(service.get("reason_code")),
                _sources_display_str(service.get("detail")),
            ) if item is not None
        ]
        parts.append(f"{sid}={state}" if not extra else f"{sid}={state}（{'，'.join(extra)}）")
    return f"- 编排服务：{'；'.join(parts) if parts else _SOURCES_UNKNOWN}"


def _sources_runtime_line(runtime) -> str:
    """AI 运行时一行：backend + dsh/loom 各自 status/version/age。"""
    if not isinstance(runtime, dict):
        return f"- AI 运行时：{_SOURCES_UNKNOWN}"
    parts = [f"backend={_sources_display_str(runtime.get('backend')) or _SOURCES_UNKNOWN}"]
    for key in ("dsh", "loom"):
        entry = runtime.get(key)
        if not isinstance(entry, dict):
            parts.append(f"{key}={_SOURCES_UNKNOWN}")
            continue
        status = _sources_display_str(entry.get("status")) or _SOURCES_UNKNOWN
        extra = []
        version = _sources_display_str(entry.get("version"))
        if version is not None:
            extra.append(f"version={version}")
        age = _sources_display_num(entry.get("age_s"))
        if age is not None:
            extra.append(f"{_sources_num_text(age)} 秒前")
        parts.append(f"{key}={status}" if not extra else f"{key}={status}（{'，'.join(extra)}）")
    return "- AI 运行时：" + "；".join(parts)


def _sources_health_summary_line(server) -> str:
    """summary 模式的服务端一行：健康正常/需关注计数 + 逐来源状态。"""
    health = server.get("health") if isinstance(server, dict) else None
    if not isinstance(health, list):
        return f"- 数据源健康：{_SOURCES_UNKNOWN}"
    normal = 0
    parts = []
    for row in health:
        if not isinstance(row, dict):
            parts.append(f"{_SOURCES_UNKNOWN}={_SOURCES_UNKNOWN}")
            continue
        status = _sources_display_str(row.get("status")) or _SOURCES_UNKNOWN
        if status == "ok":
            normal += 1
        name = (
            _sources_display_str(row.get("name"))
            or _sources_display_str(row.get("id"))
            or _SOURCES_UNKNOWN
        )
        parts.append(f"{name}={status}")
    suffix = "" if not parts else f"（{'，'.join(parts)}）"
    return f"- 数据源健康：正常 {normal} / 需关注 {len(health) - normal}{suffix}"


def _render_sources_server(server) -> str:
    """服务端 full 块：数据源健康 + 编排服务 + AI 运行时（与 dsh 同口径）。"""
    server = server if isinstance(server, dict) else None
    health = server.get("health") if server is not None else None
    lines = ["## 服务端", "", "### 数据源健康"]
    if not isinstance(health, list):
        lines.append(f"- 数据源健康：{_SOURCES_UNKNOWN}")
    elif not health:
        lines.append("- 数据源健康：无")
    else:
        for row in health:
            lines.append(_sources_health_row(row))
    services = server.get("services") if server is not None else None
    lines.extend(["", "### 编排服务", _sources_services_line(services)])
    runtime = server.get("ai_runtime") if server is not None else None
    lines.extend(["", "### AI 运行时", _sources_runtime_line(runtime)])
    return "\n".join(lines)


def _render_sources_status_full(payload, client="all") -> str:
    """full 模式：客户端逐开关 + 服务端健康/服务/AI 运行时（与 dsh 同口径）。"""
    data = _sources_mapping(payload)
    scope = _sources_norm_filter(client)
    clients = _sources_list(data.get("clients"))
    selected = [item for item in clients if _sources_client_matches(item, scope)]
    blocks = [
        "# 数据源状态\n\n生成时间："
        f"{_sources_display_str(data.get('generated_at')) or _SOURCES_UNKNOWN}"
        f"（schema {_sources_num_text(data.get('schema'))}）"
    ]
    if not selected:
        blocks.append("（没有符合条件的客户端状态）")
    else:
        for item in selected:
            blocks.append(_render_sources_client(item))
    blocks.append(_render_sources_server(data.get("server")))
    return "\n\n".join(blocks)


def _render_sources_summary_client(client) -> str:
    """一个客户端 → summary 模式块：身份、在线态与开关计数（与 dsh 同口径）。"""
    if not isinstance(client, dict):
        return (
            f"## {_SOURCES_UNKNOWN}\n- 在线态：{_SOURCES_UNKNOWN}"
            f"\n- 开关计数：{_SOURCES_UNKNOWN}"
        )
    return "\n".join([
        _sources_client_heading(client),
        _sources_state_line(client),
        f"- 开关计数：{_sources_counts_text(_sources_counts(client.get('sources')))}",
    ])


def _render_sources_server_summary(server) -> str:
    """服务端 summary 块：只有一行健康摘要（与 dsh 同口径）。"""
    return "\n".join(["## 服务端", _sources_health_summary_line(server)])


def _render_sources_status_summary(payload, client="all") -> str:
    """summary 模式：只给客户端在线/计数 + 服务端一行健康摘要（与 dsh 同口径）。"""
    data = _sources_mapping(payload)
    scope = _sources_norm_filter(client)
    clients = _sources_list(data.get("clients"))
    selected = [item for item in clients if _sources_client_matches(item, scope)]
    blocks = [
        "# 数据源状态\n\n生成时间："
        f"{_sources_display_str(data.get('generated_at')) or _SOURCES_UNKNOWN}"
        f"（schema {_sources_num_text(data.get('schema'))}）"
    ]
    if not selected:
        blocks.append("（没有符合条件的客户端状态）")
    else:
        for item in selected:
            blocks.append(_render_sources_summary_client(item))
    blocks.append(_render_sources_server_summary(data.get("server")))
    return "\n\n".join(blocks)


def _render_sources_status(payload, client="all", detail="full") -> str:
    """数据源状态渲染入口：detail=summary 走摘要，其余走 full。"""
    if _sources_choice(detail, "full") == "summary":
        return _render_sources_status_summary(payload, client)
    return _render_sources_status_full(payload, client)


class SourcesClientScope(str, Enum):
    """数据源状态查询范围。"""
    ALL = "all"
    PHONE = "phone"
    PC = "pc"


class SourcesDetailLevel(str, Enum):
    """数据源状态输出详细程度。"""
    SUMMARY = "summary"
    FULL = "full"


class DataSourcesStatusInput(BaseModel):
    """数据源状态查询的输入参数"""
    model_config = ConfigDict(extra="forbid")

    client: SourcesClientScope = Field(
        default=SourcesClientScope.ALL,
        description="查询范围：all 全部（默认）/ phone 只看手机 / pc 只看 PC"
    )
    detail: SourcesDetailLevel = Field(
        default=SourcesDetailLevel.FULL,
        description="详细程度：full 逐项给开关态、规则与配置（默认）/ summary 只给在线与开关计数"
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="输出格式 (markdown/json)"
    )


@mcp.tool(
    name="get_data_sources_status",
    annotations={
        "title": "Get Data Sources Status",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def get_data_sources_status(params: DataSourcesStatusInput) -> str:
    """查看手机与 PC 的采集开关、规则、配置，以及服务端数据源健康状态。

    数据来源：GET /api/sources/status（后端聚合视图）。当需要判断"某个数据源有没有开、
    采集规则是什么、客户端在不在线、服务端六类数据源是否健康"时使用。
    在线判定口径以 docs/dev/api-sources-status.md 为准（手机心跳 ≤180 秒在线，
    PC 状态上报 ≤600 秒在线），不根据客户端自报时间猜测。

    Args:
        params (DataSourcesStatusInput): Validated input containing:
            - client: all/phone/pc（默认 all）
            - detail: summary/full（默认 full）
            - response_format: markdown/json（默认 markdown）

    Returns:
        str: markdown 模式给出客户端在线态/最后在线/上报新鲜度、逐开关
        [开]/[关]/[未上报] 与规则/配置摘要、服务端健康六行、编排服务与 AI 运行时摘要；
        json 模式返回后端原始信封。
    """
    try:
        data = await _make_api_request(
            "/api/sources/status",
            method="GET",
            base_url=AGENT_API_BASE_URL
        )
    except Exception as e:
        return _handle_api_error(e)

    if params.response_format == ResponseFormat.JSON:
        try:
            return json.dumps(data, indent=2, ensure_ascii=False)
        except (TypeError, ValueError):
            return json.dumps({"error": "后端返回内容无法序列化"}, ensure_ascii=False)

    if not isinstance(data, dict):
        return "数据源状态读取失败: 后端返回的不是对象"

    try:
        return _render_sources_status(data, params.client, params.detail)
    except Exception:
        return "数据源状态渲染失败：后端返回格式无法识别。"


# ============ Main Entry ============

if __name__ == "__main__":
    mcp.run()
