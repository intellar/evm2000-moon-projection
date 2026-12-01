"""High-level Projector facade: DLPC2607 + framebuffer + wake/init sequence."""
from __future__ import annotations

import time

import numpy as np

from .display import Framebuffer
from .dlpc2607 import DEFAULT_ADDRESS, DEFAULT_BUS, DLPC2607


class Projector:
    """Combines the DLPC2607 controller and the framebuffer into one object."""

    def __init__(self, *,
                 fb_path: str = "/dev/fb0",
                 width: int = 640,
                 height: int = 360,
                 i2c_bus: int = DEFAULT_BUS,
                 i2c_address: int = DEFAULT_ADDRESS,
                 led_current: int = 205,
                 wake_delay: float = 3.0,
                 settle: float = 0.05):
        self.fb = Framebuffer(path=fb_path, width=width, height=height)
        self.dlp = DLPC2607(bus=i2c_bus, address=i2c_address,
                            led_current=led_current)
        self.wake_delay = wake_delay
        self.settle = settle

    def wake_and_init(self) -> None:
        """Wake the DPI video path, then init the DLPC2607.

        In headless mode the DPI emits no pixels until the framebuffer is
        written; until then the DLPC2607 stays in standby and ignores I2C.
        """
        self.fb.show_gray(
            np.full((self.fb.height, self.fb.width), 255, dtype=np.uint8))
        time.sleep(self.wake_delay)

        last: Exception | None = None
        for _ in range(5):
            try:
                self.dlp.init()
                self.dlp.drive_current_on()
                self.dlp.unfreeze()
                return
            except Exception as exc:  # noqa: BLE001
                last = exc
                time.sleep(1.0)
        raise RuntimeError(f"DLPC2607 init failed after retries: {last}")

    def _push_frame(self, show) -> dict[str, float]:
        """Freeze -> write framebuffer -> unfreeze, recovering once on standby."""
        try:
            return self._freeze_write_unfreeze(show)
        except OSError as exc:
            print(f"warning: projector did not acknowledge ({exc}); "
                  f"re-running the wake sequence")
            self.wake_and_init()
            return self._freeze_write_unfreeze(show)

    def _freeze_write_unfreeze(self, show) -> dict[str, float]:
        started = time.perf_counter()
        self.dlp.freeze()
        frozen = time.perf_counter()
        show()
        written = time.perf_counter()
        self.dlp.unfreeze()
        finished = time.perf_counter()
        return {
            "freeze_ms": round((frozen - started) * 1e3, 2),
            "write_ms": round((written - frozen) * 1e3, 2),
            "unfreeze_ms": round((finished - written) * 1e3, 2),
            "push_ms": round((finished - started) * 1e3, 2),
        }

    def project_rgb(self, img: np.ndarray) -> None:
        self._push_frame(lambda: self.fb.show_rgb(img))
        time.sleep(self.settle)

    def display_rgb(self, img: np.ndarray) -> dict[str, float]:
        """Show an RGB frame immediately (fast path for live rendering & animations)."""
        return self._push_frame(lambda: self.fb.show_rgb(img))

    def clear(self) -> None:
        self._push_frame(self.fb.clear)

    def close(self) -> None:
        """Switch the LEDs off and release I2C + framebuffer (never raises)."""
        try:
            self.dlp.drive_current_off()
        except OSError as exc:
            print(f"warning: could not switch the projector LEDs off ({exc})")
        finally:
            self.dlp.close()
            if hasattr(self.fb, "close"):
                self.fb.close()
