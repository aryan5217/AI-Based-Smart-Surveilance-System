"""
============================================================
  SENTINEL AI — STANDALONE ENGINE ENTRYPOINT
  Delegates core AI, camera, recording, retention, and
  notification responsibilities to the modular `sentinel/`
  package while retaining compatibility with two-process mode.
============================================================
"""

from __future__ import annotations

import hmac
import logging
import signal
import smtplib
import threading
import time
import urllib.parse

from flask import Flask, Response, jsonify, render_template_string, request

import config
import database as db
from sentinel.camera import CameraManager
from sentinel.detector import FaceRegistry, ModelManager
from sentinel.health import HeartbeatReporter
from sentinel.notifier import NotificationWorker
from sentinel.notifier import send_email_sync as _notifier_send_email_sync
from sentinel.storage import RetentionScheduler

logger = logging.getLogger("sentinel.engine")
if not logger.handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

# Module-level lazy service singletons (zero import-time heavy side effects)
model_manager = ModelManager()
face_registry = FaceRegistry()
notifier = NotificationWorker()
camera_manager = CameraManager(
    model_manager=model_manager,
    face_registry=face_registry,
    notifier=notifier,
)
primary_model = None
weapons_model = None


def initialize_models() -> bool:
    """Explicitly initialize YOLO models and database state."""
    global primary_model, weapons_model
    config.validate_security_config()
    db.init_db()
    ok = model_manager.load()
    primary_model = model_manager.primary_model
    weapons_model = model_manager.weapons_model
    return ok


def _face_sources() -> list[tuple[str, str, str, str]]:
    """Compatibility helper returning strictly DB-registered face sources."""
    return [
        (name, path, "registry", level)
        for name, path, level in face_registry.registered_sources()
    ]


def _send_email_sync(subject: str, body: str, snap=None) -> bool:
    """Compatibility helper delegating to sentinel.notifier with patched smtplib support."""
    import sentinel.notifier as notifier_mod

    orig_smtp = notifier_mod.smtplib.SMTP
    if smtplib.SMTP is not orig_smtp:
        notifier_mod.smtplib.SMTP = smtplib.SMTP
    try:
        return _notifier_send_email_sync(subject, body, snap)
    finally:
        notifier_mod.smtplib.SMTP = orig_smtp


# ── INTERNAL STREAM SERVER (AUTHENTICATED) ───────────────────
stream_app = Flask(__name__)

_STREAM_INFO_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>{{ app_name }} — Stream Service</title>
<style>
body{background:#0a0d10;color:#eef2f6;font-family:system-ui,sans-serif;
display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:24px}
.box{max-width:460px;background:#171d24;border:1px solid #26303c;border-radius:8px;padding:24px}
h1{font-size:18px;margin:0 0 10px}
p{color:#a8b4c2;font-size:14px;line-height:1.6;margin:0 0 16px}
a{color:#60a5fa;text-decoration:none;font-weight:600}
</style>
</head>
<body>
<main class="box">
  <h1>{{ app_name }} Internal Stream Service</h1>
  <p>
    Direct unauthenticated camera access is disabled.
    Sign in to the Sentinel AI dashboard to view live feeds.
  </p>
  <a href="{{ dashboard_url }}">Open Dashboard</a>
</main>
</body>
</html>"""


@stream_app.after_request
def add_stream_security_headers(resp: Response) -> Response:
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    resp.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'",
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


@stream_app.route("/")
def stream_index():
    return render_template_string(
        _STREAM_INFO_TEMPLATE,
        app_name=config.APP_NAME,
        dashboard_url=config.DASHBOARD_PUBLIC_URL,
    )


@stream_app.route("/video_feed/<path:cam_name>")
def feed(cam_name: str):
    provided = request.headers.get("X-Stream-Token", "")
    if not hmac.compare_digest(
        str(provided).encode("utf-8"),
        config.STREAM_INTERNAL_TOKEN.encode("utf-8"),
    ):
        return jsonify({"error": "Stream authentication required"}), 401

    decoded_name = urllib.parse.unquote(cam_name).strip()
    valid_cameras = {c["name"] for c in config.CAMERAS}
    if camera_manager.has_camera(decoded_name):
        valid_cameras.add(decoded_name)
    if decoded_name not in valid_cameras:
        return jsonify({"error": "Camera not found"}), 404

    def gen():
        idle_deadline = time.monotonic() + 30.0
        while True:
            try:
                frame_bytes = camera_manager.get_latest_frame(decoded_name)
                if frame_bytes:
                    idle_deadline = time.monotonic() + 30.0
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                        + frame_bytes
                        + b"\r\n"
                    )
                elif time.monotonic() >= idle_deadline:
                    break
                time.sleep(config.STREAM_FRAME_DELAY_SEC)
            except GeneratorExit:
                break

    return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")


def main() -> None:
    initialize_models()
    face_registry.reload()
    notifier.start()
    camera_manager.start_all()
    retention = RetentionScheduler(get_active_files=camera_manager.active_recording_paths)
    retention.start()
    heartbeat = HeartbeatReporter(
        camera_manager=camera_manager,
        model_manager=model_manager,
        notifier=notifier,
    )
    heartbeat.start()

    stop_event = threading.Event()

    def _handle_stop(_signum, _frame) -> None:
        stop_event.set()

    for sig in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
        if sig is not None:
            try:
                signal.signal(sig, _handle_stop)
            except ValueError:
                pass

    def _run_stream_server() -> None:
        try:
            from waitress import serve

            serve(
                stream_app,
                host=config.STREAM_HOST,
                port=config.STREAM_PORT,
                threads=max(12, int(config.MAX_CONCURRENT_STREAMS) + 4),
            )
        except ImportError:
            stream_app.run(
                host=config.STREAM_HOST,
                port=config.STREAM_PORT,
                debug=False,
                threaded=True,
            )

    threading.Thread(target=_run_stream_server, name="sentinel-stream", daemon=True).start()

    print("=" * 56)
    print(f"  {config.APP_NAME.upper()} ENGINE")
    print(f"  Cameras    : {len(config.CAMERAS)}")
    print(f"  Model      : {model_manager.get_capabilities().get('status')}")
    print(f"  Biometrics : {'ENABLED' if config.BIOMETRICS_ENABLED else 'DISABLED (default)'}")
    print(f"  Dashboard  : {config.DASHBOARD_PUBLIC_URL}")
    print("  Tip: Prefer `python run.py` for single-process launch.")
    print("=" * 56)

    try:
        while not stop_event.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        logger.info("Stopping Sentinel AI engine cleanly...")
        camera_manager.stop_all()
        retention.stop()
        heartbeat.stop()
        notifier.stop()
        logger.info("Sentinel AI engine stopped cleanly.")


if __name__ == "__main__":
    main()
