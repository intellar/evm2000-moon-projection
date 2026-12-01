"""Black/white focus chart rendered at the projector's native resolution.

Draws a grid of high-contrast alternating pie-wedge targets so you can dial in
the EVM2000 focus wheel crisply across both center and corners. Pure NumPy.
"""
from __future__ import annotations

import numpy as np


def focus_chart(width: int = 640, height: int = 360, rows: int = 3, cols: int = 3,
                wedges: int = 12, ring: float = 0.08,
                supersample: int = 3) -> np.ndarray:
    """Render a black/white focus chart as an RGB ``(height, width, 3)`` uint8 image."""
    width = int(width)
    height = int(height)
    rows = int(rows)
    cols = int(cols)
    wedges = int(wedges)
    supersample = int(supersample)
    if width <= 0 or height <= 0:
        raise ValueError("width and height must be positive")
    if rows <= 0 or cols <= 0:
        raise ValueError("rows and cols must be positive")
    if supersample <= 0:
        raise ValueError("supersample must be positive")
    wedges -= wedges % 2
    if wedges < 4:
        raise ValueError("wedges must be an even number >= 4")
    if not 0.0 <= ring < 1.0:
        raise ValueError("ring must be in [0, 1)")

    ss = supersample
    hi_width, hi_height = width * ss, height * ss
    cell_width = width / cols
    cell_height = height / rows
    radius = 0.47 * min(cell_width, cell_height)
    sector = 2.0 * np.pi / wedges
    solid = radius * (1.0 - ring)

    gray = np.zeros((height, width), dtype=np.uint8)
    for row in range(rows):
        for col in range(cols):
            cx = (col + 0.5) * cell_width
            cy = (row + 0.5) * cell_height
            x0 = max(0, int(np.floor((cx - radius) * ss)))
            x1 = min(hi_width, int(np.ceil((cx + radius) * ss)))
            y0 = max(0, int(np.floor((cy - radius) * ss)))
            y1 = min(hi_height, int(np.ceil((cy + radius) * ss)))
            x0 -= x0 % ss
            x1 += -x1 % ss
            y0 -= y0 % ss
            y1 += -y1 % ss
            if x1 <= x0 or y1 <= y0:
                continue

            xs = (np.arange(x0, x1, dtype=np.float64) + 0.5) / ss
            ys = (np.arange(y0, y1, dtype=np.float64) + 0.5) / ss
            dx = xs[None, :] - cx
            dy = ys[:, None] - cy
            distance = np.hypot(dx, dy)
            angle = np.mod(np.arctan2(dy, dx), 2.0 * np.pi)
            sector_index = np.floor(angle / sector).astype(np.int32)
            white = (sector_index % 2) == 0
            outline = distance >= solid
            mask = (distance <= radius) & (white | outline)

            tile_h, tile_w = y1 - y0, x1 - x0
            samples = mask.astype(np.uint16).reshape(
                tile_h // ss, ss, tile_w // ss, ss)
            total = samples.sum(axis=(1, 3), dtype=np.uint16)
            level = (total * 255 + (ss * ss) // 2) // (ss * ss)
            gray[y0 // ss:y1 // ss, x0 // ss:x1 // ss] = level.astype(np.uint8)

    return np.repeat(gray[:, :, None], 3, axis=2)
