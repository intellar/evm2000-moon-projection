"""Projector framebuffer (/dev/fb0) for the DPI-connected TI DLPDLCR2000EVM.

On Raspberry Pi 5 with ``vc4-kms-dpi-generic``, the DLP2000 projector appears as
``/dev/fb0`` (drm-rp1-dpidrmf) at 640x360, 32 bpp. We memory-map it and write
frames directly.

Pixel layout: 32-bit little-endian XRGB8888 -> the 4 bytes per pixel are
``[B, G, R, X]``. Writes go through a ``uint32`` view of the mapping for fast
single-pass updates; when OpenCV is installed on the Pi, ``cv2.cvtColor`` is
used for an additional ~3x speedup.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - optional accelerator on the Pi
    cv2 = None

ACTIVE_TTY_PATH = Path("/sys/class/tty/tty0/active")
CURSOR_BLINK_PATH = Path("/sys/class/graphics/fbcon/cursor_blink")
# DECTCEM hide cursor (\x1b[?25l) + Linux VC software cursor none (\x1b[?1c).
HIDE_CURSOR_SEQ = b"\x1b[?25l\x1b[?1c"


def _is_linux_framebuffer_device(path: str | Path) -> bool:
    if sys.platform != "linux":
        return False
    p = Path(path)
    return p.parent == Path("/dev") and p.name.startswith("fb")


def _active_tty_candidates(
    tty_path: str | Path | None = None,
    active_tty_path: str | Path = ACTIVE_TTY_PATH,
    dev_dir: str | Path = "/dev",
) -> list[Path]:
    if tty_path is not None:
        return [Path(tty_path)]
    dev_root = Path(dev_dir)
    candidates: list[Path] = []
    try:
        active = Path(active_tty_path).read_text(encoding="ascii").strip()
    except OSError:
        active = ""
    for name in active.split():
        if name.startswith("tty") and name[3:].isdigit():
            candidate = dev_root / name
            if candidate not in candidates:
                candidates.append(candidate)
    fallback = dev_root / "tty1"
    if fallback not in candidates:
        candidates.append(fallback)
    return candidates


def _write_nonblocking(path: Path, data: bytes) -> bool:
    flags = (os.O_WRONLY
             | getattr(os, "O_NOCTTY", 0)
             | getattr(os, "O_NONBLOCK", 0))
    try:
        fd = os.open(os.fspath(path), flags)
    except OSError:
        return False
    try:
        os.write(fd, data)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def hide_console_cursor(
    tty_path: str | Path | None = None,
    *,
    active_tty_path: str | Path = ACTIVE_TTY_PATH,
    blink_path: str | Path = CURSOR_BLINK_PATH,
    dev_dir: str | Path = "/dev",
) -> bool:
    """Prevent the Linux framebuffer console cursor from blinking onto /dev/fb0."""
    hidden = False
    for candidate in _active_tty_candidates(
        tty_path=tty_path, active_tty_path=active_tty_path, dev_dir=dev_dir
    ):
        if _write_nonblocking(candidate, HIDE_CURSOR_SEQ):
            hidden = True
            break
    if _write_nonblocking(Path(blink_path), b"0\n"):
        hidden = True
    return hidden


class Framebuffer:
    """Memory-mapped view of the projector framebuffer."""

    def __init__(self, path: str = "/dev/fb0",
                 width: int = 640, height: int = 360, bpp: int = 32,
                 hide_cursor: bool = True):
        self.path = path
        self.width = width
        self.height = height
        self.channels = bpp // 8
        if hide_cursor and _is_linux_framebuffer_device(path):
            hide_console_cursor()
        self._file = open(path, "r+b")  # noqa: SIM115
        self._fb = np.memmap(path, dtype="uint8", mode="w+",
                             shape=(height, width, self.channels))
        # XRGB8888 little-endian: one uint32 per pixel = B | G << 8 | R << 16.
        self._px = self._fb.view(np.uint32)[:, :, 0]

    def show_gray(self, img: np.ndarray) -> None:
        """Show a grayscale (H,W) uint8 image."""
        g = np.ascontiguousarray(img, dtype=np.uint8)
        np.multiply(g, 0x00010101, out=self._px, dtype=np.uint32)

    def show_rgb(self, img: np.ndarray) -> None:
        """Show an RGB (H,W,3) uint8 image."""
        img = np.asarray(img, dtype=np.uint8)
        if cv2 is not None and img.shape == (self.height, self.width, 3):
            bgra = cv2.cvtColor(img, cv2.COLOR_RGB2BGRA).view(np.uint32)[:, :, 0]
            np.copyto(self._px, bgra)
            return
        packed = img[:, :, 0].astype(np.uint32) << 16   # R
        green = img[:, :, 1].astype(np.uint32) << 8     # G
        np.bitwise_or(packed, green, out=packed)
        np.bitwise_or(packed, img[:, :, 2], out=self._px)  # B

    def clear(self) -> None:
        self._px[:] = 0

    def close(self) -> None:
        """Release the mmap and file handle (idempotent)."""
        fb = getattr(self, "_fb", None)
        if fb is not None:
            mmap_obj = getattr(fb, "_mmap", None)
            if mmap_obj is not None:
                try:
                    mmap_obj.close()
                except Exception:  # noqa: BLE001
                    pass
            self._fb = None
            self._px = None
        fh = getattr(self, "_file", None)
        if fh is not None:
            try:
                fh.close()
            except Exception:  # noqa: BLE001
                pass
            self._file = None
