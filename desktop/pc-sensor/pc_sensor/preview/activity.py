# -*- coding: utf-8 -*-
"""输入活跃度采样（本地数据预览，仅内存）。

采样间隔 2 秒；Windows 用 GetLastInputInfo 的空闲秒数，空闲 <= 60 秒记为
活跃，由预览服务累加到本地 HH:MM 分钟桶（保留最近 60 分钟）。非 Windows
平台没有等价 API，如实标记不可用。
"""

import logging
import sys
from datetime import datetime
from typing import Any, Callable

logger = logging.getLogger("pc_sensor.preview.activity")

# 采样间隔（秒）
ACTIVITY_SAMPLE_INTERVAL = 2.0
# 空闲秒数不超过该值视为活跃
ACTIVITY_IDLE_THRESHOLD = 60.0
# 分钟桶保留数量
ACTIVITY_RETAIN_MINUTES = 60


class ActivitySampler:
    """输入活跃度采样器；空闲秒数来源可注入（测试用）。"""

    def __init__(
        self,
        idle_provider: Callable[[], float] | None = None,
        interval_seconds: float = ACTIVITY_SAMPLE_INTERVAL,
        active_threshold: float = ACTIVITY_IDLE_THRESHOLD,
    ) -> None:
        if idle_provider is None and sys.platform == "win32":
            try:
                from pc_sensor.idle_tracker import get_idle_seconds

                idle_provider = get_idle_seconds
            except Exception as e:  # noqa: BLE001 - 导入失败降级为不可用
                logger.warning("导入空闲秒数检测失败: %s", e)
        self._idle_provider = idle_provider
        self.interval_seconds = float(interval_seconds)
        self.active_threshold = float(active_threshold)
        self._detail = (
            ""
            if idle_provider is not None
            else "仅 Windows 支持输入活跃度采集（GetLastInputInfo）"
        )

    @property
    def available(self) -> bool:
        """是否有可用的空闲秒数来源。"""
        return self._idle_provider is not None

    @property
    def detail(self) -> str:
        """不可用或最近一次失败的中文原因；正常时为空串。"""
        return self._detail

    def sample(self, now: datetime | None = None) -> dict[str, Any]:
        """采样一次空闲秒数与活跃判定。

        返回 ``{"available", "idle_seconds", "active", "minute"}``，
        ``minute`` 为本地 HH:MM 分钟桶键。
        """
        at = now or datetime.now()
        minute = at.strftime("%H:%M")
        provider = self._idle_provider
        if provider is None:
            return {
                "available": False,
                "idle_seconds": 0.0,
                "active": False,
                "minute": minute,
            }
        try:
            idle_seconds = float(provider())
        except Exception as e:  # noqa: BLE001 - 采样失败只记录原因
            self._detail = f"读取空闲秒数失败: {e}"
            logger.warning("%s", self._detail)
            return {
                "available": False,
                "idle_seconds": 0.0,
                "active": False,
                "minute": minute,
            }
        if idle_seconds < 0:
            idle_seconds = 0.0
        self._detail = ""
        return {
            "available": True,
            "idle_seconds": idle_seconds,
            "active": idle_seconds <= self.active_threshold,
            "minute": minute,
        }
