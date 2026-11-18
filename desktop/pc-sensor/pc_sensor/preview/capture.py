# -*- coding: utf-8 -*-
"""屏幕截图、画面变化检测与 JPEG 编码（本地数据预览，仅内存）。

截屏后端顺序：mss -> Pillow ImageGrab -> 不可用。抓到的图像只在内存中
流转，绝不写入文件、绝不上传。
"""

import base64
import io
import logging
import os
import sys

from PIL import Image, ImageChops, ImageStat

logger = logging.getLogger("pc_sensor.preview.capture")

# 变化检测采样分辨率（64x36 灰度缩略图）
CHANGE_SAMPLE_SIZE = (64, 36)
# 缩略图编码参数（列表与导出用，体积小）
THUMB_MAX_WIDTH = 800
THUMB_QUALITY = 55
# 全图编码参数（预览大图与 OCR 用）
FULL_MAX_WIDTH = 1280
FULL_QUALITY = 65
# 画面变化阈值（平均灰度差 / 255）默认值
DEFAULT_MIN_CHANGE_RATIO = 0.02


class ScreenCapturer:
    """截屏器：自动选择 mss / Pillow ImageGrab。

    非 Windows 平台或无图形会话时可能不可用，此时 ``available`` 为 False
    并给出中文原因；调用方应如实展示降级状态，不得伪造数据。
    """

    def __init__(self) -> None:
        self._engine = ""
        self._backend = ""
        self._available = False
        self._detail = ""
        self._sct = None
        self._last_error = ""
        self._detect_backend()

    def _detect_backend(self) -> None:
        """检测可用截屏后端；都不可用时保持 available=False 并写明原因。"""
        try:
            import mss  # noqa: F401

            # mss 10.2 起推荐直接用 MSS 类，旧版本仍只有 mss() 工厂
            factory = getattr(mss, "MSS", None) or mss.mss
            probe = factory()
            try:
                probe.close()
            except Exception:  # noqa: BLE001 - 关闭探测实例失败不影响能力判断
                pass
            self._engine = "mss"
            self._backend = "mss"
            self._available = True
            return
        except Exception as e:  # noqa: BLE001 - 未安装/无图形会话均降级
            logger.info("mss 截屏后端不可用，尝试 Pillow ImageGrab: %s", e)

        try:
            from PIL import ImageGrab  # noqa: F401
        except Exception as e:  # noqa: BLE001 - Pillow 缺失时彻底不可用
            logger.warning("Pillow ImageGrab 截屏后端不可用: %s", e)
            self._engine = ""
            self._backend = ""
            self._available = False
            self._detail = "未检测到可用的截屏后端（mss 或 Pillow ImageGrab）"
            return

        # Linux 上没有图形会话时 ImageGrab 必然失败，提前如实标记不可用
        if sys.platform.startswith("linux") and not (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        ):
            self._engine = "pillow"
            self._backend = ""
            self._available = False
            self._detail = "当前会话没有图形显示（DISPLAY / WAYLAND_DISPLAY 未设置）"
            return

        self._engine = "pillow"
        self._backend = "pillow"
        self._available = True

    @property
    def available(self) -> bool:
        """是否有可用的截屏后端。"""
        return self._available

    @property
    def engine(self) -> str:
        """当前截屏后端名（mss / pillow / 空串）。"""
        return self._engine

    @property
    def detail(self) -> str:
        """不可用或最近一次失败的中文原因；正常时为空串。"""
        return self._detail

    def grab(self) -> Image.Image | None:
        """抓取一帧屏幕图像；失败返回 None 并记录原因（不抛异常）。"""
        if not self._available:
            return None
        try:
            image = self._grab_mss() if self._backend == "mss" else self._grab_pillow()
        except Exception as e:  # noqa: BLE001 - 采集失败不得中断预览循环
            self._note_failure(e)
            return None
        if image is not None:
            self._last_error = ""
            self._detail = ""
        return image

    def _grab_mss(self) -> Image.Image | None:
        """用 mss 抓取主显示器画面。"""
        import mss

        if self._sct is None:
            factory = getattr(mss, "MSS", None) or mss.mss
            self._sct = factory()
        monitors = getattr(self._sct, "monitors", None) or []
        if len(monitors) > 1:
            monitor = monitors[1]
        elif monitors:
            monitor = monitors[0]
        else:
            raise RuntimeError("未获取到显示器信息")
        shot = self._sct.grab(monitor)
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    def _grab_pillow(self) -> Image.Image:
        """用 Pillow ImageGrab 抓取主显示器画面。"""
        from PIL import ImageGrab

        return ImageGrab.grab()

    def _note_failure(self, error: Exception) -> None:
        """记录截屏失败原因；同一原因只告警一次，避免日志刷屏。"""
        message = f"截屏失败: {error}"
        self._detail = message
        if message != self._last_error:
            self._last_error = message
            logger.warning("%s", message)

    def close(self) -> None:
        """释放截屏后端资源（幂等）。"""
        sct = self._sct
        self._sct = None
        if sct is not None:
            try:
                sct.close()
            except Exception as e:  # noqa: BLE001 - 关闭失败不影响退出
                logger.info("关闭 mss 实例失败: %s", e)

    @staticmethod
    def change_ratio(prev: Image.Image | None, cur: Image.Image | None) -> float:
        """计算两帧画面变化比例（0..1）。

        缩到 64x36 灰度图后取平均绝对差再除以 255；任一帧缺失时视为
        完全变化（1.0），异常时同样按变化处理，避免漏采。
        """
        if prev is None or cur is None:
            return 1.0
        try:
            before = prev.convert("L").resize(
                CHANGE_SAMPLE_SIZE, Image.Resampling.BILINEAR
            )
            after = cur.convert("L").resize(
                CHANGE_SAMPLE_SIZE, Image.Resampling.BILINEAR
            )
            diff = ImageChops.difference(before, after)
            mean = float(ImageStat.Stat(diff).mean[0])
            return round(mean / 255.0, 4)
        except Exception as e:  # noqa: BLE001 - 计算失败按变化处理
            logger.warning("计算画面变化失败: %s", e)
            return 1.0

    @staticmethod
    def encode_jpeg(
        image: Image.Image,
        max_width: int = FULL_MAX_WIDTH,
        quality: int = FULL_QUALITY,
    ) -> bytes:
        """把图像按最大宽度缩放后编码为 JPEG 字节。"""
        if image.mode != "RGB":
            image = image.convert("RGB")
        if image.width > max_width > 0:
            height = max(1, int(round(image.height * max_width / image.width)))
            image = image.resize((int(max_width), height), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=int(quality))
        return buffer.getvalue()

    @staticmethod
    def to_data_url(jpeg: bytes) -> str:
        """把 JPEG 字节转成 data URL（页面 <img> 可直接显示）。"""
        encoded = base64.b64encode(jpeg).decode("ascii")
        return f"data:image/jpeg;base64,{encoded}"
