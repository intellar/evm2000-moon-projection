"""Project configuration loader."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"

DEFAULTS: dict[str, Any] = {
    "projector": {
        "width": 640,
        "height": 360,
        "framebuffer": "/dev/fb0",
        "i2c_bus": 1,
        "i2c_address": 0x1B,
        "led_pwm": 205,
        "throw_ratio": 1.6,
        "vertical_offset_pct": 100.0,
    },
    "pi": {
        "url": "http://raspberrypi.local:8080",
    },
    "paths": {
        "moon_assets": "assets/moon",
        "data": "data",
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_settings(path: str | Path | None = None) -> dict[str, Any]:
    """Load YAML settings merged over built-in defaults."""
    cfg_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not cfg_path.is_file():
        return _deep_merge(DEFAULTS, {})
    loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        return _deep_merge(DEFAULTS, {})
    return _deep_merge(DEFAULTS, loaded)


def resolve_project_path(rel_or_abs: str | Path) -> Path:
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (PROJECT_ROOT / p)
