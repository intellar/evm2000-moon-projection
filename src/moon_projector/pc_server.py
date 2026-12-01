"""PC web server for interactive 3D Moon projection onto the TI EVM2000.

Serves the Three.js Moon rendering studio, saves/restores manual sphere
alignment settings, and proxies live frames, RAM sequences, LED power, and the
focus chart to the Raspberry Pi projector server.

Run on the PC:

    python -m moon_projector.pc_server --pi-url http://raspberrypi.local:8080
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import zlib

import numpy as np
import requests
from flask import Flask, jsonify, render_template, request, send_file

from .config import load_settings, resolve_project_path

DEFAULT_SPHERE_DIAMETER_MM = 177.8  # 7.0 inches


def _normalise_pi_url(raw: str) -> str:
    url = str(raw or "").strip().rstrip("/")
    if not url:
        raise ValueError("pi_url cannot be empty")
    if not (url.startswith("http://") or url.startswith("https://")):
        url = "http://" + url
    return url


def create_app(config: dict | None = None) -> Flask:
    settings = load_settings()
    proj_cfg = settings["projector"]
    paths_cfg = settings["paths"]
    config = config or {}

    app = Flask(__name__, template_folder=str(Path(__file__).resolve().parent / "templates"))
    app.config.update(config)

    projector_width = int(config.get("PROJECTOR_WIDTH", proj_cfg["width"]))
    projector_height = int(config.get("PROJECTOR_HEIGHT", proj_cfg["height"]))
    default_throw_ratio = float(config.get("THROW_RATIO", proj_cfg["throw_ratio"]))
    default_v_offset_pct = float(config.get("VERTICAL_OFFSET_PCT", proj_cfg["vertical_offset_pct"]))

    moon_assets_dir = Path(config.get("MOON_ASSETS_DIR")
                           or resolve_project_path(paths_cfg["moon_assets"]))
    data_dir = Path(config.get("DATA_DIR")
                    or resolve_project_path(paths_cfg["data"]))

    alignment_file = data_dir / "moon_alignment.json"
    pi_state = {
        "url": _normalise_pi_url(
            config.get("PI_URL") or os.environ.get("PI_URL") or settings["pi"]["url"]
        )
    }

    pi_session = requests.Session()

    def current_pi_url() -> str:
        return pi_state["url"]

    def _proxy_pi(path: str, method: str = "GET", **kwargs):
        url = current_pi_url().rstrip("/") + path
        try:
            resp = pi_session.request(method, url, **kwargs)
        except requests.RequestException as exc:
            return jsonify({"error": f"Pi unreachable ({current_pi_url()}): {exc}"}), 502
        try:
            body = resp.json()
        except ValueError:
            body = {"error": resp.text or resp.reason}
        return jsonify(body), resp.status_code

    # -- Pages ---------------------------------------------------------------
    @app.get("/")
    def index_page():
        return render_template("index.html")

    # -- Config & Pi connection ----------------------------------------------
    @app.get("/api/config")
    def get_config():
        return jsonify({
            "pi_url": current_pi_url(),
            "projector": {
                "width": projector_width,
                "height": projector_height,
                "throw_ratio": default_throw_ratio,
                "vertical_offset_pct": default_v_offset_pct,
            },
        })

    @app.post("/api/config/pi")
    def set_pi_url():
        data = request.get_json(force=True, silent=True) or {}
        if not isinstance(data, dict) or "pi_url" not in data:
            return jsonify({"error": "pi_url is required"}), 400
        try:
            pi_state["url"] = _normalise_pi_url(data["pi_url"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"pi_url": current_pi_url()})

    @app.get("/api/pi/health")
    def pi_health():
        return _proxy_pi("/api/health", method="GET", timeout=5)

    # -- Moon 3D assets ------------------------------------------------------
    @app.get("/api/moon/assets")
    def moon_assets_list():
        root = moon_assets_dir.resolve()
        models = []
        textures = []
        if root.is_dir():
            for entry in sorted(root.iterdir()):
                if not entry.is_file():
                    continue
                ext = entry.suffix.lower()
                info = {
                    "name": entry.name,
                    "size": entry.stat().st_size,
                    "url": f"/api/moon/asset/{entry.name}",
                }
                if ext in (".glb", ".gltf"):
                    models.append(info)
                elif ext in (".jpg", ".jpeg", ".png", ".webp"):
                    textures.append(info)
        return jsonify({
            "models": models,
            "textures": textures,
            "default_model": models[0]["name"] if models else None,
        })

    @app.get("/api/moon/asset/<path:filename>")
    def moon_asset_file(filename: str):
        root = moon_assets_dir.resolve()
        candidate = (root / filename).resolve()
        if candidate == root or root not in candidate.parents or not candidate.is_file():
            return jsonify({"error": "moon asset not found"}), 404
        mimetypes = {
            ".glb": "model/gltf-binary",
            ".gltf": "model/gltf+json",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }
        return send_file(
            candidate,
            mimetype=mimetypes.get(candidate.suffix.lower(), "application/octet-stream"),
        )

    # -- Alignment persistence -----------------------------------------------
    @app.get("/api/moon/alignment")
    def moon_alignment_get():
        if not alignment_file.is_file():
            return jsonify({"available": False})
        try:
            saved = json.loads(alignment_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return jsonify({"available": False, "error": str(exc)})
        if not isinstance(saved, dict):
            return jsonify({"available": False})
        return jsonify({"available": True, "alignment": saved})

    @app.post("/api/moon/alignment")
    def moon_alignment_save():
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "request body must be a JSON object"}), 400
        center = data.get("center_mm")
        if (not isinstance(center, list) or len(center) != 3
                or not all(isinstance(v, (int, float)) and np.isfinite(v) for v in center)):
            return jsonify({"error": "center_mm must be a finite 3-element array"}), 400
        try:
            diameter_mm = float(data.get("diameter_mm", DEFAULT_SPHERE_DIAMETER_MM))
        except (TypeError, ValueError):
            return jsonify({"error": "diameter_mm must be a number"}), 400
        if not np.isfinite(diameter_mm) or diameter_mm <= 0:
            return jsonify({"error": "diameter_mm must be positive"}), 400
        data_dir.mkdir(parents=True, exist_ok=True)
        payload = dict(data)
        payload["saved_at"] = datetime.now().isoformat(timespec="seconds")
        tmp = alignment_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, alignment_file)
        return jsonify({"saved": True, "alignment": payload})

    # -- Pi Projector Proxy (frames, LED, focus, clear, RAM sequences) -------
    @app.post("/api/projector/send")
    def projector_send():
        if request.mimetype != "application/octet-stream":
            return jsonify({"error": "content type must be application/octet-stream"}), 415
        expected_size = projector_width * projector_height * 3
        encoding = (request.headers.get("X-Frame-Encoding") or "").strip().lower()
        if encoding not in ("", "deflate", "zlib"):
            return jsonify({"error": f"unsupported frame encoding: {encoding}"}), 400
        if not encoding and request.content_length != expected_size:
            return jsonify({
                "error": f"expected {expected_size} RGB bytes for "
                         f"{projector_width}x{projector_height}"
            }), 400
        frame = request.get_data(cache=False)
        headers = {"Content-Type": "application/octet-stream"}
        if encoding:
            headers["X-Frame-Encoding"] = encoding
        try:
            resp = pi_session.post(
                current_pi_url().rstrip("/") + "/api/projector/display",
                data=frame,
                headers=headers,
                timeout=60,
            )
        except requests.RequestException as exc:
            return jsonify({"error": f"Pi unreachable: {exc}"}), 502
        if encoding and resp.status_code in (400, 415):
            try:
                raw = zlib.decompress(frame)
            except zlib.error:
                raw = b""
            if len(raw) == expected_size:
                try:
                    resp = pi_session.post(
                        current_pi_url().rstrip("/") + "/api/projector/display",
                        data=raw,
                        headers={"Content-Type": "application/octet-stream"},
                        timeout=60,
                    )
                except requests.RequestException as exc:
                    return jsonify({"error": f"Pi unreachable: {exc}"}), 502
        try:
            body = resp.json()
        except ValueError:
            body = {"error": resp.text or resp.reason}
        return jsonify(body), resp.status_code

    @app.route("/api/projector/led", methods=["GET", "POST"])
    def projector_led():
        if request.method == "POST":
            data = request.get_json(force=True, silent=True) or {}
            return _proxy_pi("/api/projector/led", method="POST", json=data, timeout=15)
        return _proxy_pi("/api/projector/led", method="GET", timeout=10)

    @app.post("/api/projector/focus")
    def projector_focus():
        return _proxy_pi("/api/projector/focus", method="POST", timeout=30)

    @app.post("/api/projector/clear")
    def projector_clear():
        return _proxy_pi("/api/projector/clear", method="POST", timeout=30)

    @app.post("/api/projector/sequence")
    def projector_sequence_create():
        data = request.get_json(force=True, silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"error": "request body must be a JSON object"}), 400
        body = {
            "frames": data.get("frames"),
            "fps": data.get("fps", 20),
            "loop": bool(data.get("loop", False)),
            "width": projector_width,
            "height": projector_height,
        }
        return _proxy_pi("/api/projector/sequence", method="POST", json=body, timeout=60)

    @app.post("/api/projector/sequence/<sequence_id>/frame/<int:index>")
    def projector_sequence_frame(sequence_id: str, index: int):
        if request.mimetype != "application/octet-stream":
            return jsonify({"error": "content type must be application/octet-stream"}), 415
        encoding = (request.headers.get("X-Frame-Encoding") or "").strip().lower()
        if encoding not in ("", "deflate", "zlib"):
            return jsonify({"error": f"unsupported frame encoding: {encoding}"}), 400
        headers = {"Content-Type": "application/octet-stream"}
        if encoding:
            headers["X-Frame-Encoding"] = encoding
        return _proxy_pi(
            f"/api/projector/sequence/{sequence_id}/frame/{index}",
            method="POST",
            data=request.get_data(cache=False),
            headers=headers,
            timeout=120,
        )

    @app.post("/api/projector/sequence/<sequence_id>/play")
    def projector_sequence_play(sequence_id: str):
        return _proxy_pi(f"/api/projector/sequence/{sequence_id}/play", method="POST", timeout=120)

    @app.get("/api/projector/sequence/<sequence_id>")
    def projector_sequence_status(sequence_id: str):
        return _proxy_pi(f"/api/projector/sequence/{sequence_id}", method="GET", timeout=30)

    @app.post("/api/projector/sequence/<sequence_id>/stop")
    def projector_sequence_stop(sequence_id: str):
        return _proxy_pi(f"/api/projector/sequence/{sequence_id}/stop", method="POST", timeout=30)

    @app.delete("/api/projector/sequence/<sequence_id>")
    def projector_sequence_delete(sequence_id: str):
        return _proxy_pi(f"/api/projector/sequence/{sequence_id}", method="DELETE", timeout=30)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="EVM2000 Moon Projection PC Studio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--pi-url", default=None, help="Raspberry Pi projector server URL")
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--height", type=int, default=None)
    args = parser.parse_args()

    cfg: dict = {}
    if args.pi_url:
        cfg["PI_URL"] = args.pi_url
    if args.width is not None:
        cfg["PROJECTOR_WIDTH"] = args.width
    if args.height is not None:
        cfg["PROJECTOR_HEIGHT"] = args.height

    app = create_app(cfg)
    print(f"Moon Projection Studio -> http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, threaded=True)


if __name__ == "__main__":
    main()
