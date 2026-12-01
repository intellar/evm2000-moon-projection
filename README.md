# EVM2000 Moon Projection

Interactive 3D Moon projection renderer built for a **Raspberry Pi + TI DLPDLCR2000EVM** projector adapter.

Project a real-time NASA LRO/LOLA 3D Moon (with dynamic sunlight, relief normal mapping, eclipse, topography, and 9 animated scenes) onto any physical white sphere — **no camera or calibration required**.

<p align="center">
  <a href="https://youtube.com/shorts/vpU2nXBhBhI">
    <img src="docs/screenshot.png" alt="3D Moon Projection Mapping with Raspberry Pi and TI DLPDLCR2000EVM" width="360" />
  </a>
</p>

<p align="center">
  <a href="https://youtube.com/shorts/vpU2nXBhBhI"><strong>▶ Watch Demo Video (YouTube Shorts)</strong></a>
  &nbsp;·&nbsp;
  <a href="https://intellar.square.site/"><strong>🛒 EVM2000 Adapter &amp; Hardware Store (Intellar)</strong></a>
</p>

## Features

- **Zero-calibration manual alignment** (collapsed by default for a clean UI):
  - 3D view positioned **behind the projector** with live beam frustum visualization.
  - Real-time sliders for sphere **radius**, **distance (Z)**, **left/right (X)**, **up/down (Y)**, **throw ratio**, and **vertical lens offset**.
  - High-contrast **alignment sphere mire** (bright rim + meridian/equator crosshair) projected live onto the physical sphere.
  - One-click **640×360 focus chart** to dial in the EVM2000 focus wheel.
- **TI DLPDLCR2000EVM hardware stack on Raspberry Pi**:
  - Direct `/dev/fb0` (XRGB8888) framebuffer output at native nHD `640×360`.
  - DLPC2607 I2C controller driver (`0x1b` over GPIO 23/24 bit-banged bus 1) with automatic standby wake/retry and inverted-PWM **LED power control**.
  - Two playback modes: **interactive live streaming** (drag the Moon or hot-switch animations on the fly) and **Pi RAM sequence loop** (smooth 20–30+ fps infinite loop directly from Pi memory).
- **Rich WebGL / Three.js Moon renderer**:
  - 5 visual modes: *Realistic (NASA LRO)*, *High Visibility*, *Blood Moon Eclipse*, *LOLA Topography*, *Neon Wireframe*.
  - 9 animated presets: *Giant Lunar Car*, *Crimson Singularity*, *Showcase Reveal*, *UFO & Tractor Beam*, *Meteor Bombardment*, *Apollo Landing Beacons*, *360° Spin*, *Lunar Phases*, *Total Eclipse*.

## Quick Start

### 1. Raspberry Pi (connected to TI DLPDLCR2000EVM)

Configure DPI output and bit-banged I2C as described in [docs/hardware-setup.md](docs/hardware-setup.md), then install and start the Pi projector server:

```bash
pip install -e ".[pi]"
python -m moon_projector.pi_server --host 0.0.0.0 --port 8080
```

### 2. PC (WebGL Studio UI)

```bash
pip install -e .
python -m moon_projector.pc_server --pi-url http://raspberrypi.local:8080
```

Open `http://127.0.0.1:5000` in your browser:

1. Click **Connecter** (and **Mire focus** to focus the EVM2000 lens).
2. Expand **Alignement manuel (sphère)**, enable **Projection live (Pi)** and **Mire sphère (alignement)**, and adjust **Rayon**, **Distance Z**, and **Gauche / Droite / Haut / Bas** until the projected circle hugs your physical sphere.
3. Uncheck **Mire sphère**, click **Sauvegarder**, and enjoy live interactive control or **Lecture RAM Pi + Boucle**.

## Documentation

- [Hardware setup (Raspberry Pi 5 + TI DLPDLCR2000EVM)](docs/hardware-setup.md)
- [DLPC2607 I2C register reference](docs/dlpc2607.md)

## Credits & License

- **Moon 3D model & textures**: Derived from the public-domain [NASA CGI Moon Kit (SVS 4720)](https://svs.gsfc.nasa.gov/4720) by Ernie Wright (NASA's Goddard Space Flight Center Scientific Visualization Studio), using Lunar Reconnaissance Orbiter (LRO) camera (LROC) and laser altimeter (LOLA) data. NASA-derived assets are subject to NASA Media Usage Guidelines (no endorsement by NASA is implied). You can rebuild the `.glb` and textures anytime with `python scripts/build_moon_blender.py` (requires Blender + OpenCV).
- **TI DLPC2607 documentation**: Refer to Texas Instruments *DLPC2607 Programmer's Guide* (`DLPU013A`) on [ti.com](https://www.ti.com/tool/DLPDLCR2000EVM).
- **Code License**: [MIT](LICENSE) (applies to the source code in this repository).
