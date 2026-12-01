"""Unit tests for TI EVM2000 projector helpers (framebuffer + focus chart)."""
from __future__ import annotations

import numpy as np

from moon_projector.projector.display import Framebuffer
from moon_projector.projector.focus_pattern import focus_chart


def test_focus_chart_shape_and_contrast():
    img = focus_chart(640, 360)
    assert img.shape == (360, 640, 3)
    assert img.dtype == np.uint8
    assert img.min() == 0
    assert img.max() == 255
    # Pure grayscale replicated across R, G, B
    assert np.array_equal(img[:, :, 0], img[:, :, 1])
    assert np.array_equal(img[:, :, 1], img[:, :, 2])


def test_framebuffer_rgb_and_clear(tmp_path):
    fb_file = tmp_path / "fb_mock"
    width, height = 16, 8
    fb_file.write_bytes(b"\x00" * (width * height * 4))

    fb = Framebuffer(path=str(fb_file), width=width, height=height, hide_cursor=False)
    try:
        rgb = np.zeros((height, width, 3), dtype=np.uint8)
        rgb[2, 5] = [0x11, 0x22, 0x33]  # R, G, B
        fb.show_rgb(rgb)
        raw = np.frombuffer(fb_file.read_bytes(), dtype=np.uint8).reshape(height, width, 4)
        # XRGB8888 little-endian bytes: [B, G, R, X]
        assert list(raw[2, 5, :3]) == [0x33, 0x22, 0x11]

        fb.clear()
        assert np.all(fb._fb == 0)
    finally:
        fb.close()
