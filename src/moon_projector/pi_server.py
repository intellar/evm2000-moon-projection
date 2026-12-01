"""Lightweight Raspberry Pi projector server for the TI DLPDLCR2000EVM.

Exposes only the projector display, LED power PWM, focus chart, and RAM
sequence playback endpoints. Run on the Raspberry Pi connected to the EVM2000:

    python -m moon_projector.pi_server --host 0.0.0.0 --port 8080
"""
from __future__ import annotations

import argparse
import threading
import time
import uuid
import zlib

import numpy as np
from flask import Flask, jsonify, request

from .config import load_settings
from .projector.focus_pattern import focus_chart


def expected_frame_bytes(width: int, height: int) -> int:
    """Raw RGB size of one projector frame."""
    return width * height * 3


def create_app(config: dict | None = None) -> Flask:
    settings = load_settings()
    proj_cfg = settings["projector"]
    config = config or {}

    app = Flask(__name__)
    app.config.update(config)

    projector_factory = config.get("PROJECTOR_FACTORY")
    projector_width = int(config.get("PROJECTOR_WIDTH", proj_cfg["width"]))
    projector_height = int(config.get("PROJECTOR_HEIGHT", proj_cfg["height"]))
    fb_path = str(config.get("FRAMEBUFFER", proj_cfg["framebuffer"]))
    i2c_bus = int(config.get("I2C_BUS", proj_cfg["i2c_bus"]))
    i2c_address = int(config.get("I2C_ADDRESS", proj_cfg["i2c_address"]))
    projector_led_pwm = int(config.get("PROJECTOR_LED_PWM", proj_cfg["led_pwm"]))
    sequence_max_bytes = int(config.get("PROJECTOR_SEQUENCE_MAX_BYTES", 1024 * 1024 * 1024))

    if app.config.get("MAX_CONTENT_LENGTH") is None:
        app.config["MAX_CONTENT_LENGTH"] = max(
            expected_frame_bytes(projector_width, projector_height) * 4,
            16 * 1024 * 1024,
        )

    projector_lock = threading.Lock()
    sequences_lock = threading.Lock()
    projector_device = None
    projector_sequences: dict[str, dict] = {}

    def pwm_to_led_percent(pwm: int) -> float:
        return round(max(0.0, min(100.0, (1024.0 - float(pwm)) / 10.24)), 1)

    def led_percent_to_pwm(percent: float) -> int:
        clamped = max(5.0, min(95.0, float(percent)))
        return int(round(1024.0 * (1.0 - clamped / 100.0)))

    def ensure_projector():
        """Open and wake the TI EVM2000 projector once, returning the live device."""
        nonlocal projector_device
        if projector_device is None:
            if projector_factory is None:
                from .projector.projector import Projector

                projector_device = Projector(
                    fb_path=fb_path,
                    width=projector_width,
                    height=projector_height,
                    i2c_bus=i2c_bus,
                    i2c_address=i2c_address,
                    led_current=projector_led_pwm,
                )
            else:
                projector_device = projector_factory()
            dlp = getattr(projector_device, "dlp", None)
            if dlp is not None and hasattr(dlp, "led_current"):
                dlp.led_current = projector_led_pwm
            projector_device.wake_and_init()
        return projector_device

    def projector_failure(exc: Exception, context: str) -> str:
        """Drop the device after an error and describe the failure."""
        nonlocal projector_device
        failed = projector_device
        projector_device = None
        error = f"{context}: {exc}"
        if failed is not None:
            try:
                failed.close()
            except Exception as close_exc:  # noqa: BLE001
                error += f"; projector cleanup failed: {close_exc}"
        return error

    def display_frame(frame: np.ndarray) -> dict:
        device = ensure_projector()
        display = getattr(device, "display_rgb", None)
        if display is None:
            device.project_rgb(frame)
            return {}
        return display(frame)

    def decode_frame(payload: bytes, encoding: str) -> tuple[bytes, float]:
        if not encoding:
            return payload, 0.0
        if encoding not in ("deflate", "zlib"):
            raise ValueError(f"unsupported frame encoding: {encoding}")
        started = time.perf_counter()
        try:
            decoded = zlib.decompress(payload)
        except zlib.error as exc:
            raise ValueError(f"could not decompress frame: {exc}") from exc
        return decoded, round((time.perf_counter() - started) * 1e3, 2)

    def frame_array(payload: bytes) -> np.ndarray:
        expected = expected_frame_bytes(projector_width, projector_height)
        if len(payload) != expected:
            raise ValueError(
                f"expected {expected} RGB bytes for "
                f"{projector_width}x{projector_height}, got {len(payload)}"
            )
        return np.frombuffer(payload, dtype=np.uint8).reshape(
            projector_height, projector_width, 3
        )

    def play_sequence_loop(sequence: dict, device) -> None:
        interval = 1.0 / sequence["fps"]
        images = sequence["images"]
        n_frames = len(images)
        loop = bool(sequence.get("loop"))
        stop = sequence["stop"]
        display = getattr(device, "display_rgb", None) or device.project_rgb
        started = time.monotonic()
        index = 0
        try:
            while (loop or index < n_frames) and not stop.is_set():
                delay = started + index * interval - time.monotonic()
                if delay > 0 and stop.wait(delay):
                    break
                if stop.is_set():
                    break
                display(images[index % n_frames])
                sequence["played"] = index + 1
                index += 1
        except Exception as exc:  # noqa: BLE001
            sequence["error"] = projector_failure(exc, "sequence playback failed")
        finally:
            sequence["playing"] = False
            projector_lock.release()

    def stop_sequence_playback(sequence: dict) -> None:
        sequence["stop"].set()
        thread = sequence["thread"]
        if thread is not None and thread.is_alive():
            thread.join(timeout=10.0)

    def stop_all_sequences() -> None:
        with sequences_lock:
            seqs = list(projector_sequences.values())
        for seq in seqs:
            stop_sequence_playback(seq)

    @app.get("/")
    def index():
        return (
            "EVM2000 Moon Projection — Pi projector server. "
            "Connect the PC web UI to this host."
        )

    @app.get("/api/health")
    def health():
        return jsonify({
            "ok": True,
            "projector": {
                "width": projector_width,
                "height": projector_height,
                "active": projector_device is not None,
                "led_percent": pwm_to_led_percent(projector_led_pwm),
            },
        })

    @app.post("/api/projector/display")
    def projector_display():
        if projector_width <= 0 or projector_height <= 0:
            return jsonify({"error": "projector dimensions are invalid"}), 503
        if request.mimetype != "application/octet-stream":
            return jsonify({"error": "content type must be application/octet-stream"}), 415
        expected_size = expected_frame_bytes(projector_width, projector_height)
        encoding = (request.headers.get("X-Frame-Encoding") or "").strip().lower()
        if not encoding and request.content_length != expected_size:
            return jsonify({
                "error": f"expected {expected_size} RGB bytes for "
                         f"{projector_width}x{projector_height}"
            }), 400
        try:
            payload, decode_ms = decode_frame(request.get_data(cache=False), encoding)
            image = frame_array(payload)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not projector_lock.acquire(blocking=False):
            return jsonify({"error": "projector is busy"}), 409
        try:
            timings = display_frame(image)
        except Exception as exc:  # noqa: BLE001
            return jsonify({
                "error": projector_failure(exc, "could not display projector frame")
            }), 500
        finally:
            projector_lock.release()
        return jsonify({
            "displayed": True,
            "width": projector_width,
            "height": projector_height,
            "bytes": len(payload),
            "timings": {"decode_ms": decode_ms, **timings},
        })

    @app.post("/api/projector/focus")
    def projector_focus():
        stop_all_sequences()
        if not projector_lock.acquire(blocking=False):
            return jsonify({"error": "projector is busy"}), 409
        try:
            chart = focus_chart(projector_width, projector_height)
            timings = display_frame(chart)
        except Exception as exc:  # noqa: BLE001
            return jsonify({
                "error": projector_failure(exc, "could not display focus chart")
            }), 500
        finally:
            projector_lock.release()
        return jsonify({
            "displayed": True,
            "pattern": "focus",
            "width": projector_width,
            "height": projector_height,
            "timings": timings,
        })

    @app.post("/api/projector/clear")
    def projector_clear():
        stop_all_sequences()
        if not projector_lock.acquire(blocking=False):
            return jsonify({"error": "projector is busy"}), 409
        try:
            blank = np.zeros((projector_height, projector_width, 3), dtype=np.uint8)
            timings = display_frame(blank)
        except Exception as exc:  # noqa: BLE001
            return jsonify({
                "error": projector_failure(exc, "could not clear projector")
            }), 500
        finally:
            projector_lock.release()
        return jsonify({"cleared": True, "timings": timings})

    @app.get("/api/projector/led")
    def get_projector_led():
        return jsonify({
            "percent": pwm_to_led_percent(projector_led_pwm),
            "pwm": projector_led_pwm,
            "active": projector_device is not None,
        })

    @app.post("/api/projector/led")
    def set_projector_led():
        nonlocal projector_led_pwm
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "request body must be a JSON object"}), 400
        if "percent" in data:
            try:
                percent = float(data["percent"])
            except (TypeError, ValueError):
                return jsonify({"error": "percent must be a number"}), 400
            if not (5.0 <= percent <= 95.0):
                return jsonify({"error": "percent must be between 5 and 95"}), 400
            pwm = led_percent_to_pwm(percent)
        elif "pwm" in data:
            try:
                pwm = int(data["pwm"])
            except (TypeError, ValueError):
                return jsonify({"error": "pwm must be an integer"}), 400
            if not (51 <= pwm <= 973):
                return jsonify({"error": "pwm must be between 51 (95%) and 973 (5%)"}), 400
        else:
            return jsonify({"error": "provide percent (5-95) or pwm (51-973)"}), 400

        if not projector_lock.acquire(blocking=False):
            return jsonify({"error": "projector is busy (stop playback first)"}), 409
        try:
            projector_led_pwm = pwm
            if projector_device is not None:
                dlp = getattr(projector_device, "dlp", None)
                if dlp is not None and hasattr(dlp, "drive_current_on"):
                    dlp.led_current = pwm
                    dlp.drive_current_on(pwm)
        except Exception as exc:  # noqa: BLE001
            return jsonify({
                "error": projector_failure(exc, "could not set LED power")
            }), 500
        finally:
            projector_lock.release()
        return jsonify({
            "percent": pwm_to_led_percent(projector_led_pwm),
            "pwm": projector_led_pwm,
            "active": projector_device is not None,
        })

    @app.post("/api/projector/sequence")
    def create_sequence():
        data = request.get_json(force=True, silent=True) or {}
        try:
            frames = int(data.get("frames", 0))
            fps = float(data.get("fps", 30.0))
            width = int(data.get("width", projector_width))
            height = int(data.get("height", projector_height))
        except (TypeError, ValueError):
            return jsonify({"error": "frames, fps, width and height must be numbers"}), 400
        if not 1 <= frames <= 3600:
            return jsonify({"error": "frames must be between 1 and 3600"}), 400
        if not 1.0 <= fps <= 120.0:
            return jsonify({"error": "fps must be between 1 and 120"}), 400
        if (width, height) != (projector_width, projector_height):
            return jsonify({
                "error": f"frames must be {projector_width}x{projector_height}"
            }), 400
        memory = frames * expected_frame_bytes(projector_width, projector_height)
        if memory > sequence_max_bytes:
            return jsonify({
                "error": f"sequence needs {memory} bytes, above the "
                         f"{sequence_max_bytes} byte budget"
            }), 413
        loop = bool(data.get("loop", False))
        with sequences_lock:
            for existing in projector_sequences.values():
                stop_sequence_playback(existing)
            projector_sequences.clear()
            sequence_id = uuid.uuid4().hex[:12]
            projector_sequences[sequence_id] = {
                "frames": frames,
                "fps": fps,
                "loop": loop,
                "received": 0,
                "played": 0,
                "images": [None] * frames,
                "stop": threading.Event(),
                "thread": None,
                "playing": False,
                "error": None,
            }
        return jsonify({
            "sequence_id": sequence_id,
            "frames": frames,
            "fps": fps,
            "loop": loop,
            "width": projector_width,
            "height": projector_height,
            "bytes": memory,
        }), 201

    @app.post("/api/projector/sequence/<sequence_id>/frame/<int:index>")
    def upload_sequence_frame(sequence_id: str, index: int):
        sequence = projector_sequences.get(sequence_id)
        if sequence is None:
            return jsonify({"error": "unknown sequence"}), 404
        if not 0 <= index < sequence["frames"]:
            return jsonify({"error": "frame index out of range"}), 400
        if sequence["playing"]:
            return jsonify({"error": "sequence is already playing"}), 409
        if request.mimetype != "application/octet-stream":
            return jsonify({"error": "content type must be application/octet-stream"}), 415
        try:
            payload, decode_ms = decode_frame(
                request.get_data(cache=False),
                (request.headers.get("X-Frame-Encoding") or "").strip().lower(),
            )
            image = frame_array(payload)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        sequence["images"][index] = image
        sequence["received"] += 1
        return jsonify({
            "sequence_id": sequence_id,
            "received": sequence["received"],
            "frames": sequence["frames"],
            "decode_ms": decode_ms,
        })

    @app.post("/api/projector/sequence/<sequence_id>/play")
    def play_sequence(sequence_id: str):
        sequence = projector_sequences.get(sequence_id)
        if sequence is None:
            return jsonify({"error": "unknown sequence"}), 404
        if sequence["received"] < sequence["frames"]:
            return jsonify({
                "error": f"only {sequence['received']} of "
                         f"{sequence['frames']} frames were uploaded"
            }), 409
        if not projector_lock.acquire(blocking=False):
            return jsonify({"error": "projector is busy"}), 409
        try:
            device = ensure_projector()
        except Exception as exc:  # noqa: BLE001
            projector_lock.release()
            return jsonify({
                "error": projector_failure(exc, "could not start the sequence")
            }), 500
        sequence["stop"].clear()
        sequence["playing"] = True
        sequence["played"] = 0
        sequence["error"] = None
        thread = threading.Thread(
            target=play_sequence_loop,
            args=(sequence, device),
            name=f"projector-sequence-{sequence_id}",
            daemon=True,
        )
        sequence["thread"] = thread
        thread.start()
        return jsonify({
            "playing": True,
            "sequence_id": sequence_id,
            "frames": sequence["frames"],
            "fps": sequence["fps"],
        })

    @app.get("/api/projector/sequence/<sequence_id>")
    def sequence_status(sequence_id: str):
        sequence = projector_sequences.get(sequence_id)
        if sequence is None:
            return jsonify({"error": "unknown sequence"}), 404
        return jsonify({
            "sequence_id": sequence_id,
            "playing": sequence["playing"],
            "loop": bool(sequence.get("loop")),
            "received": sequence["received"],
            "played": sequence["played"],
            "frames": sequence["frames"],
            "fps": sequence["fps"],
            "error": sequence["error"],
        })

    @app.post("/api/projector/sequence/<sequence_id>/stop")
    def stop_sequence(sequence_id: str):
        sequence = projector_sequences.get(sequence_id)
        if sequence is None:
            return jsonify({"error": "unknown sequence"}), 404
        stop_sequence_playback(sequence)
        return jsonify({
            "playing": sequence["playing"],
            "played": sequence["played"],
            "frames": sequence["frames"],
        })

    @app.delete("/api/projector/sequence/<sequence_id>")
    def delete_sequence(sequence_id: str):
        sequence = projector_sequences.pop(sequence_id, None)
        if sequence is None:
            return jsonify({"error": "unknown sequence"}), 404
        stop_sequence_playback(sequence)
        return jsonify({"deleted": True, "played": sequence["played"]})

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="TI EVM2000 Raspberry Pi projector server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--height", type=int, default=None)
    parser.add_argument("--fb", default=None, help="Framebuffer device path (default /dev/fb0)")
    parser.add_argument("--i2c-bus", type=int, default=None)
    args = parser.parse_args()

    cfg: dict = {}
    if args.width is not None:
        cfg["PROJECTOR_WIDTH"] = args.width
    if args.height is not None:
        cfg["PROJECTOR_HEIGHT"] = args.height
    if args.fb is not None:
        cfg["FRAMEBUFFER"] = args.fb
    if args.i2c_bus is not None:
        cfg["I2C_BUS"] = args.i2c_bus

    app = create_app(cfg)
    app.run(host=args.host, port=args.port, threaded=True)


if __name__ == "__main__":
    main()
