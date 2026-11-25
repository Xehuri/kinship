# -*- coding: utf-8 -*-
"""PC 采集预览数据存储服务

「数据预览」的可选上传（契约 §2.2 / §3）只含文本与元数据、不含任何图片，
由 PC 采集端以 `pc_preview` 事件投递到 `POST /api/pc/sync`；本模块按事件日期
追加写入：

    daily/{YYYY-MM-DD}/pc_preview.jsonl

与 perception_store 的关系：
  - 每日根、日期目录与日期校验**复用** perception_store 的内部函数
    （`_paths_snapshot` / `_date_dir` / `_validate_date_str` / `_today_str`），
    保证两个文件落在同一个每日桶、同一套配置根与同一套日期语义下；
  - 文件独立：预览数据**绝不写进** `perception.jsonl`（契约 §7）。

数据策略：增量型逐行 JSONL（一行一个事件），供下游按日期读取。
"""

import os
import json
import logging
from typing import Any, Dict, Optional

from core.redaction import redact_text
from services import perception_store

logger = logging.getLogger(__name__)

# 与 perception.jsonl 同目录、不同文件（契约 §3.1 / §7）
_PREVIEW_FILENAME = "pc_preview.jsonl"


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
