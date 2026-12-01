"""Integration tests for pi_server and pc_server (hardware mocked)."""
from __future__ import annotations

import zlib

import numpy as np

from moon_projector.pc_server import create_app as create_pc_app
from moon_projector.pi_server import create_app as create_pi_app


class _FakeDLP:
    def __init__(self):
        self.led_current = 205
        self.history = []

    def drive_current_on(self, pwm=None):
        self.led_current = pwm
        self.history.append(("led", pwm))


class _FakeProjector:
    def __init__(self):
        self.dlp = _FakeDLP()
        self.woken = False
        self.frames = []
        self.closed = False

    def wake_and_init(self):
        self.woken = True

    def display_rgb(self, img: np.ndarray) -> dict:
        self.frames.append(img.copy())
        return {"push_ms": 1.2}

    def close(self):
        self.closed = True


def test_pi_server_display_led_focus_and_sequence():
    fake = _FakeProjector()
    app = create_pi_app({
        "PROJECTOR_FACTORY": lambda: fake,
        "PROJECTOR_WIDTH": 16,
        "PROJECTOR_HEIGHT": 8,
    })
    client = app.test_client()

    # Health
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.get_json()["ok"] is True

    # Deflate-compressed RGB frame display
    raw = bytes(range(256)) * ((16 * 8 * 3) // 256) + bytes(range((16 * 8 * 3) % 256))
    compressed = zlib.compress(raw)
    r = client.post(
        "/api/projector/display",
        data=compressed,
        content_type="application/octet-stream",
        headers={"X-Frame-Encoding": "deflate"},
    )
    assert r.status_code == 200
    assert r.get_json()["displayed"] is True
    assert fake.woken is True
    assert len(fake.frames) == 1

    # LED power
    r = client.post("/api/projector/led", json={"percent": 75})
    assert r.status_code == 200
    assert r.get_json()["percent"] == 75.0
    assert fake.dlp.led_current == 256

    # Focus chart & clear
    r = client.post("/api/projector/focus")
    assert r.status_code == 200
    assert r.get_json()["pattern"] == "focus"

    r = client.post("/api/projector/clear")
    assert r.status_code == 200
    assert np.all(fake.frames[-1] == 0)

    # RAM sequence lifecycle
    r = client.post("/api/projector/sequence", json={"frames": 2, "fps": 60, "loop": False})
    assert r.status_code == 201
    seq_id = r.get_json()["sequence_id"]
    for idx in range(2):
        up = client.post(
            f"/api/projector/sequence/{seq_id}/frame/{idx}",
            data=raw,
            content_type="application/octet-stream",
        )
        assert up.status_code == 200
    r = client.post(f"/api/projector/sequence/{seq_id}/play")
    assert r.status_code == 200
    r = client.post(f"/api/projector/sequence/{seq_id}/stop")
    assert r.status_code == 200
    r = client.delete(f"/api/projector/sequence/{seq_id}")
    assert r.status_code == 200


def test_pc_server_index_assets_and_alignment(tmp_path):
    assets_dir = tmp_path / "moon"
    assets_dir.mkdir()
    (assets_dir / "moon.glb").write_bytes(b"glTF")
    (assets_dir / "moon_topography.jpg").write_bytes(b"\xff\xd8\xff")

    app = create_pc_app({
        "MOON_ASSETS_DIR": str(assets_dir),
        "DATA_DIR": str(tmp_path / "data"),
        "PI_URL": "http://raspberrypi.local:8080",
    })
    client = app.test_client()

    # Main page renders cleanly with manual alignment minimized by default
    r = client.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'id="manualSection"' in html
    assert '<details id="manualSection" class="fold">' in html

    # Config endpoint
    r = client.get("/api/config")
    assert r.status_code == 200
    assert r.get_json()["projector"]["width"] == 640

    # Assets listing
    r = client.get("/api/moon/assets")
    assert r.status_code == 200
    assert r.get_json()["default_model"] == "moon.glb"

    # Save & restore manual alignment
    r = client.post("/api/moon/alignment", json={
        "mode": "manual",
        "manual": {"radius_mm": 88.9, "distance_mm": 450, "x_mm": 12, "y_mm": -4},
        "center_mm": [12.0, -4.0, 450.0],
        "diameter_mm": 177.8,
    })
    assert r.status_code == 200
    r = client.get("/api/moon/alignment")
    assert r.status_code == 200
    assert r.get_json()["available"] is True
    assert r.get_json()["alignment"]["manual"]["distance_mm"] == 450
