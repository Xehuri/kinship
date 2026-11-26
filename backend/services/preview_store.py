# -*- coding: utf-8 -*-
"""PC 采集预览数据存储服务

「数据预览」的可选上传（契约 §2.2 / §3）由 PC 采集端以 `pc_preview` 事件投递到
`POST /api/pc/sync`；本模块按事件日期写两类产物：

    daily/{YYYY-MM-DD}/pc_preview.jsonl                        # 文本与元数据
    daily/{YYYY-MM-DD}/screenshots/<HHMMSS>_<frame_id>.jpg      # 可选截图

截图文件名里的 `frame_id` 自契约 2026-11-26 §2.1 起是引擎生成的全局唯一 uid；
同一帧的重复上报由路由层（`routers/pc.py`）按 (agent, 日期, frame_id) 做进程
内存幂等去重，重复帧根本不会走到本模块（不写 JSONL、不写截图）。

与 perception_store 的关系：
  - 每日根、日期目录与日期校验**复用** perception_store 的内部函数
    （`_paths_snapshot` / `_date_dir` / `_validate_date_str` / `_today_str`），
    保证两个文件落在同一个每日桶、同一套配置根与同一套日期语义下；
  - 文件独立：预览数据**绝不写进** `perception.jsonl`。

数据策略：
  - 增量型逐行 JSONL（一行一个事件），供下游按日期读取；
  - 截图只落 `screenshots/`，JSONL 行内只留相对路径与摘要（契约 §1 / §7：
    行内绝不出现 base64）。
"""

import os
import re
import json
import logging
from typing import Any, Dict, Optional

from core.redaction import redact_text
from services import perception_store

logger = logging.getLogger(__name__)

# 与 perception.jsonl 同目录、不同文件（契约 §3.1 / §7）
_PREVIEW_FILENAME = "pc_preview.jsonl"

# ---- 截图落盘规则（契约 §1 / §3.1）----
_SCREENSHOTS_DIRNAME = "screenshots"
_MAX_IMAGE_BYTES = 2 * 1024 * 1024          # 单张截图上限 2 MiB
_JPEG_MAGIC = b"\xff\xd8\xff"               # JPEG SOI + 首个段标记
_FILENAME_MAX_LEN = 64                      # 清洗后文件名长度上限
_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]")
_MAX_DEDUPE_ATTEMPTS = 1000                 # 重名追加 -1/-2… 的防御上限


def _strip_image_base64(entry: Dict[str, Any]) -> Dict[str, Any]:
    """兜底护栏：把 payload 里的 `image_base64` 摘掉（契约 §3.2 / §7）。

    路由层已在落盘前删除该字段；此处再兜一层，保证「JSONL 中绝不出现
    base64」不依赖任何单个调用点的正确性。改走副本，不改调用方的 dict。
    """
    payload = entry.get("payload")
    if not isinstance(payload, dict) or "image_base64" not in payload:
        return entry
    logger.warning("[PreviewStore] payload 含 image_base64，已按契约丢弃（不落 JSONL）")
    cleaned = {k: v for k, v in payload.items() if k != "image_base64"}
    return {**entry, "payload": cleaned}


def append_preview(entry: Dict[str, Any], date_str: Optional[str] = None) -> bool:
    """追加一条 PC 预览数据到指定日期桶的 pc_preview.jsonl。

    Args:
        entry: 预览事件字典（调用方已组装 type/t_iso/_source/_agent_id/
            _agent_name/payload；payload 原样保留文本与元数据）
        date_str: 事件日期（YYYY-MM-DD），由路由按原始事件 t_iso 推导。
            为 None 时保持与 append_perception 一致的「今天分桶」语义。

    Returns:
        是否成功（写盘失败返回 False 并记 warning）；非法 date_str 直接抛
        ValueError 到调用方（fail-loud，不吞成 False——日期契约错误若被吞，
        路由只会把它计成普通写失败，错误日期从此无人察觉）。
    """
    # fail-loud：日期校验故意放在宽 try/except 之外，与 append_perception 同款。
    if date_str is not None:
        perception_store._validate_date_str(date_str)
    data_base, _ = perception_store._paths_snapshot()
    try:
        entry = _strip_image_base64(entry)
        bucket = date_str if date_str is not None else perception_store._today_str()
        filepath = os.path.join(
            perception_store._date_dir(bucket, data_base), _PREVIEW_FILENAME
        )
        with open(filepath, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()
        logger.debug("[PreviewStore] pc_preview 已追加: date=%s", bucket)
        return True
    except Exception as e:
        # 只记异常摘要，不打印正文（预览文本可能含用户内容）
        logger.warning("[PreviewStore] pc_preview 保存失败: %s", redact_text(str(e)))
        return False


# ============ 截图落盘（契约 §1 / §3.1）============


def _sanitize_filename(filename: str) -> Optional[str]:
    """清洗截图文件名：只留 `[A-Za-z0-9._-]`，长度 ≤ 64。

    其余字符一律替换为 `_`（含 `/` 与 `\\`，因此不可能借文件名穿越目录）；
    长度超限时优先保留扩展名。清洗后为空或只由点组成（`.` / `..` / `...`）
    返回 None——这些名字在路径语义里是目录自身/上级目录，绝不能当文件名。
    """
    name = _FILENAME_SAFE_RE.sub("_", str(filename or ""))
    if not name or name.strip(".") == "":
        return None
    if len(name) > _FILENAME_MAX_LEN:
        stem, ext = os.path.splitext(name)
        if ext and len(ext) < _FILENAME_MAX_LEN:
            name = stem[: _FILENAME_MAX_LEN - len(ext)] + ext
        else:
            name = name[:_FILENAME_MAX_LEN]
    return name


def _write_unique(directory: str, name: str, data: bytes) -> str:
    """在 directory 下以 O_EXCL 原子创建文件，重名依次追加 `-1` / `-2`…

    用排他创建而不是「先 exists 再写」，既满足契约 §3.1 的重名规则，也不会
    在多设备并发上报同一秒同一帧时互相覆盖。
    """
    stem, ext = os.path.splitext(name)
    for counter in range(_MAX_DEDUPE_ATTEMPTS):
        if counter == 0:
            candidate = name
        else:
            suffix = f"-{counter}"
            # 追加后缀后仍守住 ≤64 的长度上限（截 stem，不截生效的扩展名）
            keep = _FILENAME_MAX_LEN - len(suffix) - len(ext)
            candidate = (stem[:keep] if keep > 0 else stem) + suffix + ext
        path = os.path.join(directory, candidate)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            continue
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        except Exception:
            # 半截文件不留在盘上（写失败由调用方记 warning 并留 image_error）
            try:
                os.unlink(path)
            except OSError:
                pass
            raise
        return candidate
    raise OSError(f"同名截图过多（>{_MAX_DEDUPE_ATTEMPTS}），已放弃写入: {name}")


def save_image(date_str: Optional[str], filename: str, data: bytes) -> Optional[str]:
    """把一张 JPEG 截图写入当日 `screenshots/` 目录（契约 §3.1）。

    Args:
        date_str: 事件日期 YYYY-MM-DD；为 None 时与 append_preview 一致走
            「今天分桶」（perception_store._today_str）。非法日期直接抛
            ValueError（fail-loud，不做任何 IO）。
        filename: 期望文件名（路由按 `<HHMMSS>_<frame_id>.jpg` 生成，`frame_id`
            为全局唯一 uid；重复帧已在路由层被去重，不会来这里）；本函数再做
            一次清洗，重名追加 `-1` / `-2`。
        data: 截图字节，必须是 JPEG（`FF D8 FF` 开头）且 ≤ 2 MiB。

    Returns:
        写入成功返回相对路径 `screenshots/<实际文件名>`；数据不是 JPEG、超过
        2 MiB、文件名清洗后为空、或写盘异常时返回 None（异常记 warning，不
        打印任何内容正文）。
    """
    # fail-loud：日期校验放在 try 之外、任何 IO 之前（与 append_preview 同款）
    if date_str is not None:
        perception_store._validate_date_str(date_str)
    if not isinstance(data, (bytes, bytearray)):
        return None
    data = bytes(data)
    if len(data) > _MAX_IMAGE_BYTES or not data.startswith(_JPEG_MAGIC):
        return None
    safe_name = _sanitize_filename(filename)
    if safe_name is None:
        return None
    data_base, _ = perception_store._paths_snapshot()
    try:
        bucket = date_str if date_str is not None else perception_store._today_str()
        directory = os.path.join(
            perception_store._date_dir(bucket, data_base), _SCREENSHOTS_DIRNAME
        )
        os.makedirs(directory, exist_ok=True)
        written = _write_unique(directory, safe_name, data)
    except Exception as e:
        # 只记异常摘要，不打印正文（截图为用户屏幕内容）
        logger.warning("[PreviewStore] 截图保存失败: %s", redact_text(str(e)))
        return None
    logger.debug("[PreviewStore] 截图已保存: date=%s file=%s bytes=%d",
                 bucket, written, len(data))
    return f"{_SCREENSHOTS_DIRNAME}/{written}"
