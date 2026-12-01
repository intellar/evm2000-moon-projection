"""DLPC2607 I2C control for the TI DLPDLCR2000EVM projector (DLP2000 controller).

Reached on a Raspberry Pi + EVM2000 adapter over bit-banged I2C
(GPIO 23/24 -> Linux bus 1) at 7-bit address 0x1b (datasheet 8-bit:
0x36 write / 0x37 read).

Protocol (TI DLPC2607 Programmer's Guide DLPU013A):
  Write: [opcode][4-byte big-endian value]   (raw I2C block write, no count byte)
  Read:  write opcode 0x15 with the target register, then a *separate* read.

Every transfer is retried (``retries``): right after boot or without an active
DPI signal, the DLPC2607 stays in standby and answers with ``Errno 110``
(ETIMEDOUT). See ``docs/hardware-setup.md``.
"""
from __future__ import annotations

import struct
import time

try:
    import smbus2
except ImportError:  # pragma: no cover - smbus2 is only installed on the Raspberry Pi
    smbus2 = None

DEFAULT_BUS = 1
DEFAULT_ADDRESS = 0x1B  # 7-bit

# Opcodes (DLPC2607 register quick reference)
OP_STATUS = 0x03
OP_INPUT_SOURCE = 0x0B        # 0=parallel, 1=test pattern, 2=splash
OP_INPUT_RESOLUTION = 0x0C    # 0x1B = nHD landscape 640x360
OP_PIXEL_FORMAT = 0x0D        # 2 = RGB888
OP_TEST_PATTERN = 0x11
OP_LED_RED = 0x12
OP_LED_GREEN = 0x13
OP_LED_BLUE = 0x14
OP_I2C_READ = 0x15            # write target register here, then read it back
OP_LED_ENABLE = 0x16          # bit0=R bit1=G bit2=B
OP_FRAME_RATE = 0x19
OP_FW_REVISION = 0x30
OP_ICP_COMMAND = 0x38
OP_ICP_DATA = 0x39
OP_ICP_HANDSHAKE = 0x3A
OP_AGC = 0x50                 # 6 = disabled
OP_CCA = 0x5E                 # 0 = disabled
OP_DITHER = 0x7E              # 2 = disabled
OP_FREEZE = 0xA3              # 1 = freeze, 0 = unfreeze
OP_CURTAIN = 0xA6
OP_WPC = 0xB5                 # 0 = disabled

INPUT_PARALLEL = 0
INPUT_TEST_PATTERN = 1
INPUT_SPLASH = 2
RES_NHD_LANDSCAPE = 0x1B      # 640x360


class DLPC2607:
    """DLPC2607 controller driver over raw I2C."""

    def __init__(self, bus: int = DEFAULT_BUS, address: int = DEFAULT_ADDRESS,
                 led_current: int = 205, delay: float = 0.05,
                 retries: int = 3, retry_delay: float = 0.03):
        if smbus2 is None:
            raise RuntimeError("smbus2 is required on the Raspberry Pi (pip install smbus2)")
        self._bus = smbus2.SMBus(bus)
        self.address = address
        self.led_current = led_current
        self.delay = delay
        self.retries = max(1, int(retries))
        self.retry_delay = float(retry_delay)

    # -- low level -----------------------------------------------------------
    def _retry(self, what: str, transfer) -> None:
        """Run ``transfer()``, retrying transient I2C errors."""
        last: OSError | None = None
        for attempt in range(1, self.retries + 1):
            try:
                transfer()
                return
            except OSError as exc:
                last = exc
                if attempt < self.retries:
                    print(f"warning: I2C {what} to 0x{self.address:02x} failed "
                          f"({exc}); retry {attempt}/{self.retries - 1}")
                    time.sleep(self.retry_delay * attempt)
        assert last is not None
        raise last

    def write_raw(self, payload: list[int]) -> None:
        message = smbus2.i2c_msg.write(self.address, list(payload))
        self._retry("write", lambda: self._bus.i2c_rdwr(message))

    def write(self, opcode: int, value: int = 0) -> None:
        self.write_raw([opcode] + list(struct.pack(">I", value & 0xFFFFFFFF)))

    def read(self, opcode: int, length: int = 4) -> list[int]:
        rd = smbus2.i2c_msg.read(self.address, length)

        def transfer() -> None:
            self._bus.i2c_rdwr(
                smbus2.i2c_msg.write(self.address, [OP_I2C_READ, opcode]))
            self._bus.i2c_rdwr(rd)

        self._retry("read", transfer)
        return list(rd)

    # -- configuration -------------------------------------------------------
    def init(self) -> None:
        self.set_resolution_nhd()
        self.select_parallel_input()
        self.disable_image_processing()

    def select_parallel_input(self) -> None:
        self.write(OP_INPUT_SOURCE, INPUT_PARALLEL)

    def select_test_pattern_input(self) -> None:
        self.write(OP_INPUT_SOURCE, INPUT_TEST_PATTERN)

    def set_resolution_nhd(self) -> None:
        self.write(OP_INPUT_RESOLUTION, RES_NHD_LANDSCAPE)

    def set_pixel_format_rgb888(self) -> None:
        self.write(OP_PIXEL_FORMAT, 0x02)

    def set_test_pattern(self, pattern_id: int) -> None:
        self.write(OP_TEST_PATTERN, pattern_id)

    def disable_image_processing(self) -> None:
        self.write(OP_DITHER, 0x02)   # dither disabled
        self.write(OP_AGC, 0x06)      # AGC disabled
        self.write(OP_CCA, 0x00)      # CCA disabled
        self.write(OP_WPC, 0x00)      # WPC disabled

    # -- LED / brightness ----------------------------------------------------
    def set_led_current(self, r: int | None = None, g: int | None = None,
                        b: int | None = None) -> None:
        if r is not None:
            self.write(OP_LED_RED, int(r) & 0x7FF)
        if g is not None:
            self.write(OP_LED_GREEN, int(g) & 0x7FF)
        if b is not None:
            self.write(OP_LED_BLUE, int(b) & 0x7FF)

    def set_led_enable(self, r: int = 1, g: int = 1, b: int = 1) -> None:
        value = (1 if r else 0) | (2 if g else 0) | (4 if b else 0)
        self.write(OP_LED_ENABLE, value)

    def propagate_led_current(self, value: int = 1) -> None:
        self.write(OP_ICP_DATA, value)
        self.write(OP_ICP_HANDSHAKE, 0x01)
        self.write(OP_ICP_COMMAND, 0xD3)

    def drive_current_on(self, current: int | None = None) -> None:
        current = current if current is not None else self.led_current
        self.set_led_enable(0, 0, 0)
        self.propagate_led_current(1)
        self.set_led_current(current, current, current)
        self.propagate_led_current(1)
        self.set_led_enable(1, 1, 1)

    def drive_current_off(self) -> None:
        self.set_led_enable(0, 0, 0)

    # -- freeze --------------------------------------------------------------
    def freeze(self) -> None:
        self.write(OP_FREEZE, 0x01)

    def unfreeze(self) -> None:
        self.write(OP_FREEZE, 0x00)

    # -- reads ---------------------------------------------------------------
    def read_status(self) -> int:
        return int.from_bytes(bytes(self.read(OP_STATUS, 4)), "big")

    def read_firmware_revision(self) -> int:
        return int.from_bytes(bytes(self.read(OP_FW_REVISION, 4)), "big")

    def close(self) -> None:
        self._bus.close()

    def __enter__(self) -> "DLPC2607":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
