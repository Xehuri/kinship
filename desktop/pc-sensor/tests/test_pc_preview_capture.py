# -*- coding: utf-8 -*-
"""预览截屏：画面变化检测与 JPEG 缩略图编码。"""

import base64
import io

from PIL import Image

from pc_sensor.preview.capture import (
    DEFAULT_MIN_CHANGE_RATIO,
    FULL_MAX_WIDTH,
    ScreenCapturer,
    THUMB_MAX_WIDTH,
)


def _solid(color, size=(640, 360)) -> Image.Image:
    return Image.new("RGB", size, color)


def test_change_ratio_identical_frames_is_zero():
    image = _solid((200, 200, 200))
    assert ScreenCapturer.change_ratio(image, image.copy()) == 0.0


def test_change_ratio_black_white_is_full_change():
    white = _solid((255, 255, 255))
    black = _solid((0, 0, 0))
    ratio = ScreenCapturer.change_ratio(white, black)
    assert 0.99 <= ratio <= 1.0


def test_change_ratio_missing_frame_counts_as_change():
    assert ScreenCapturer.change_ratio(None, _solid((0, 0, 0))) == 1.0
    assert ScreenCapturer.change_ratio(_solid((0, 0, 0)), None) == 1.0


def test_change_ratio_small_change_below_default_threshold():
    base = _solid((255, 255, 255), (640, 360))
    changed = base.copy()
    # 1% 面积的小黑块：均值差约 2.5/255，低于默认阈值 0.02
    for x in range(60):
        for y in range(5):
            changed.putpixel((x, y), (0, 0, 0))
    ratio = ScreenCapturer.change_ratio(base, changed)
    assert 0.0 < ratio < DEFAULT_MIN_CHANGE_RATIO


def test_encode_jpeg_thumb_width_and_format():
    jpeg = ScreenCapturer.encode_jpeg(_solid((10, 20, 30), (1600, 900)), THUMB_MAX_WIDTH, 55)
    assert jpeg.startswith(b"\xff\xd8")
    decoded = Image.open(io.BytesIO(jpeg))
    assert decoded.format == "JPEG"
    assert decoded.width == THUMB_MAX_WIDTH
    assert decoded.height == 450


def test_encode_jpeg_full_default_width():
    jpeg = ScreenCapturer.encode_jpeg(_solid((10, 20, 30), (1920, 1080)))
    decoded = Image.open(io.BytesIO(jpeg))
    assert decoded.width == FULL_MAX_WIDTH
    assert decoded.height == 720


def test_encode_jpeg_does_not_upscale_small_image():
    jpeg = ScreenCapturer.encode_jpeg(_solid((10, 20, 30), (320, 200)), 800, 55)
    decoded = Image.open(io.BytesIO(jpeg))
    assert (decoded.width, decoded.height) == (320, 200)


def test_to_data_url_prefix_and_roundtrip():
    jpeg = ScreenCapturer.encode_jpeg(_solid((1, 2, 3), (100, 100)), 100, 55)
    url = ScreenCapturer.to_data_url(jpeg)
    assert url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == jpeg


def test_screen_capturer_grab_never_raises():
    capturer = ScreenCapturer()
    try:
        assert capturer.engine in {"", "mss", "pillow"}
        assert isinstance(capturer.available, bool)
        image = capturer.grab()
        assert image is None or isinstance(image, Image.Image)
    finally:
        capturer.close()
