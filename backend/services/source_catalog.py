# -*- coding: utf-8 -*-
"""数据源目录：后端已知的手机 / PC 采集项 id、展示名与分组。

契约真源 ``docs/dev/api-sources-status.md``「数据源目录」节。目录**只定义**
``id`` / ``name`` / ``group`` 三项；``enabled``、``running``、``config``、
``rules`` 全部来自客户端上报（见 ``services/source_status.py`` 的合并逻辑）。

顺序固定（契约要求）：手机 13 项、PC 9 项。新增/改名必须同步契约文档。
本模块零 IO、零外部依赖，只提供只读目录与拷贝，防止调用方误改模块级常量。
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

PHONE: Tuple[Dict[str, str], ...] = (
    {"id": "foreground", "name": "前台应用", "group": "系统状态"},
    {"id": "notification", "name": "通知", "group": "采集与上传"},
    {"id": "health", "name": "健康与手环", "group": "采集与上传"},
    {"id": "audio", "name": "环境音频", "group": "采集与上传"},
    {"id": "wake_word", "name": "语音唤醒", "group": "采集与上传"},
    {"id": "gps", "name": "位置", "group": "采集与上传"},
    {"id": "wifi", "name": "WiFi/网络", "group": "系统状态"},
    {"id": "bluetooth", "name": "蓝牙", "group": "系统状态"},
    {"id": "screen_state", "name": "屏幕状态", "group": "系统状态"},
    {"id": "input_content", "name": "输入内容", "group": "采集与上传"},
    {"id": "battery", "name": "电量与充电", "group": "采集与上传"},
    {"id": "upload", "name": "感知数据上传", "group": "采集与上传"},
    {"id": "cache", "name": "离线缓存", "group": "采集与上传"},
)

PC: Tuple[Dict[str, str], ...] = (
    {"id": "window", "name": "前台窗口", "group": "基础感知"},
    {"id": "idle", "name": "空闲检测", "group": "基础感知"},
    {"id": "screen_lock", "name": "锁屏状态", "group": "基础感知"},
    {"id": "screen", "name": "屏幕帧", "group": "数据预览"},
    {"id": "uia", "name": "界面结构", "group": "数据预览"},
    {"id": "ocr", "name": "OCR 文本", "group": "数据预览"},
    {"id": "apps", "name": "应用时长", "group": "数据预览"},
    {"id": "clipboard", "name": "剪贴板", "group": "数据预览"},
    {"id": "activity", "name": "输入活跃度", "group": "数据预览"},
)

CLIENT_TYPES: Tuple[str, ...] = ("phone", "pc")

CATALOG: Dict[str, Tuple[Dict[str, str], ...]] = {"phone": PHONE, "pc": PC}


def catalog_for(client_type: str) -> List[Dict[str, str]]:
    """返回指定客户端类型的数据源目录深拷贝；未知类型返回空列表。"""
    return [dict(item) for item in CATALOG.get(client_type, ())]


def catalog_ids(client_type: str) -> List[str]:
    """返回指定客户端类型的目录 id 顺序；未知类型返回空列表。"""
    return [item["id"] for item in CATALOG.get(client_type, ())]


def known_source(client_type: str, source_id: Any) -> bool:
    """``source_id`` 是否属于该客户端类型的目录。"""
    if not isinstance(source_id, str):
        return False
    return source_id in catalog_ids(client_type)
