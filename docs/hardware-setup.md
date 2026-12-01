# Hardware Setup — Raspberry Pi + TI DLPDLCR2000EVM

## Overview

The Raspberry Pi drives the **TI DLPDLCR2000EVM** over two interfaces through an EVM2000 adapter board:

- **DPI (parallel RGB888)** at native nHD resolution (`640×360`), exposed by Linux as `/dev/fb0` (`drm-rp1-dpidrmf`).
- **Bit-banged I2C** on GPIO 23 (SDA) / GPIO 24 (SCL) mapped to Linux I2C bus `1`, reaching the **DLPC2607** controller at 7-bit address `0x1b`.

## `/boot/firmware/config.txt` (Raspberry Pi 5)

```ini
dtparam=i2c_arm=off                # disable hardware I2C1 (frees GPIO 2/3 for DPI)
display_auto_detect=1
dtoverlay=vc4-kms-v3d
max_framebuffers=2
disable_fw_kms_setup=1
arm_64bit=1
disable_overscan=1
arm_boost=1

[all]
# DPI timing for the DLP2000 (nHD 640x360), 25 MHz pixel clock
dtoverlay=vc4-kms-dpi-generic,clock-frequency=25000000
dtparam=hactive=640,hfp=14,hsync=4,hbp=12
dtparam=vactive=360,vfp=2,vsync=3,vbp=9
# Bit-banged I2C for the DLPC2607 on GPIO 23/24 -> bus 1
dtoverlay=i2c-gpio,i2c_gpio_sda=23,i2c_gpio_scl=24,i2c_gpio_delay_us=2,bus=1
```

## Framebuffer (`/dev/fb0`)

```text
drm-rp1-dpidrmf, 640x360, 32 bpp, stride 2560
format: XRGB8888 (memory per pixel little-endian: [B, G, R, X])
```

### Hiding the console cursor (`fbcon`)

On a headless Pi, `fbcon` attaches `tty1` to `/dev/fb0` and its blinking cursor can overwrite pixels on the projected image. `Framebuffer` hides the active VT cursor automatically on open; to also disable it from boot, add `vt.global_cursor_default=0` to `/boot/firmware/cmdline.txt`.

## Headless Wake Sequence (Important)

In headless mode (no desktop compositor), the DPI interface emits no pixels until the framebuffer is written. Until the DLPC2607 sees an active DPI video signal, it remains in standby and NACKs I2C transfers (`Errno 110 / ETIMEDOUT`).

`Projector.wake_and_init()` handles this automatically:

1. Write a full frame to `/dev/fb0` to wake the DPI signal.
2. Wait ~3 s for the DLPC2607 to lock onto the parallel clock.
3. Initialize the DLPC2607 over I2C (`640×360` nHD, parallel RGB input, LED drive current on, unfreeze), retrying transient I2C errors automatically.

## Power

Use a stable 5 V supply with adequate current headroom (~18 W / 3.5–5 A recommended when powering both the Raspberry Pi 5 and the EVM2000 from the same rail).
