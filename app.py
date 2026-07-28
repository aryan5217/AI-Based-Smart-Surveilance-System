"""
============================================================
  AI SMART SURVEILLANCE SYSTEM
  app.py — Flask Backend Server
  Member 2's responsibility

  HOW TO RUN:
    python app.py

  API ENDPOINTS:
    GET  /                    → Dashboard UI
    GET  /api/alerts          → All alerts (paginated)
    GET  /api/stats           → System statistics
    GET  /api/plates          → License plate log
    GET  /api/footage         → Footage index
    POST /api/alert           → (used by ai_engine internally)
    POST /api/alerts/acknowledge/<id>  → Mark alert as seen
    POST /api/alerts/clear    → Clear all alerts
    GET  /api/faces           → List registered faces
    POST /api/faces/register  → Register a new face
    GET  /footage/<filename>  → Stream a recorded clip
============================================================
"""

from flask import (Flask, jsonify, request, session,
                   send_from_directory, send_file, Response, abort)
from flask_cors import CORS
from werkzeug.utils import secure_filename
from datetime import datetime
import os
import re
import urllib.parse

import config
import database as db

FACE_ACCESS_LEVELS = ("authorized", "watchlist", "criminal", "banned", "suspicious")

# ── SETUP ────────────────────────────────────────────────────
app = Flask(__name__, static_folder=os.path.join(config.BASE_DIR, "static"))
app.secret_key = config.SECRET_KEY
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_NAME=config.SESSION_COOKIE_NAME,
)
CORS(app, supports_credentials=True)

os.makedirs(app.static_folder, exist_ok=True)
os.makedirs(config.FOOTAGE_DIR, exist_ok=True)
os.makedirs(config.FACES_DIR, exist_ok=True)


def _limit_arg(name, default):
    value = request.args.get(name, default, type=int)
    return max(1, min(value or default, getattr(config, "MAX_API_LIMIT", 500)))


def _is_authenticated():
    return (not config.AUTH_REQUIRED) or session.get("admin_authed") is True


@app.before_request
def require_dashboard_auth():
    public_endpoints = {
        "index",
        "health",
        "client_config",
        "auth_status",
        "login",
        "logout",
        "receive_alert",
        "static",
    }
    if request.endpoint in public_endpoints or request.path.startswith("/static/"):
        return None
    if _is_authenticated():
        return None
    return jsonify({"error": "Authentication required"}), 401


@app.after_request
def add_common_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    return resp


# ── DASHBOARD ────────────────────────────────────────────────
@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/health", methods=["GET"])
def health():
    db_ready = os.path.exists(config.DB_PATH)
    footage_ready = os.path.isdir(config.FOOTAGE_DIR)
    faces_ready = os.path.isdir(config.FACES_DIR)
    return jsonify({
        "status": "ok",
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "database_ready": db_ready,
        "footage_ready": footage_ready,
        "faces_ready": faces_ready,
    })


@app.route("/api/config", methods=["GET"])
def client_config():
    camera_name = config.CAMERAS[0]["name"] if config.CAMERAS else "CAM-01"
    return jsonify({
        "auth_required": config.AUTH_REQUIRED,
        "authenticated": _is_authenticated(),
        "camera_name": camera_name,
        "stream_url": (
            f"{config.STREAM_PUBLIC_URL.rstrip('/')}/video_feed/"
            f"{urllib.parse.quote(camera_name)}"
        ),
    })


@app.route("/api/auth/status", methods=["GET"])
def auth_status():
    return jsonify({
        "authenticated": _is_authenticated(),
        "auth_required": config.AUTH_REQUIRED,
    })


@app.route("/api/auth/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    admin_id = str(data.get("admin_id", "")).strip()
    password = str(data.get("password", ""))

    if (not config.AUTH_REQUIRED or
            (admin_id == config.ADMIN_ID and password == config.ADMIN_PASSWORD)):
        session["admin_authed"] = True
        return jsonify({"status": "ok", "authenticated": True})

    return jsonify({"error": "Invalid admin ID or password"}), 401


@app.route("/api/auth/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"status": "logged_out"})


# ── ALERTS ───────────────────────────────────────────────────
@app.route("/api/alerts", methods=["GET"])
def get_alerts():
    limit    = _limit_arg("limit", 100)
    severity = request.args.get("severity", None)
    unacked  = request.args.get("unacknowledged", "false").lower() == "true"
    alerts   = db.get_alerts(limit=limit, severity=severity,
                              unacknowledged_only=unacked)
    return jsonify({"alerts": alerts, "count": len(alerts)})


@app.route("/api/alert", methods=["POST"])
def receive_alert():
    """Internal endpoint — called by ai_engine.py."""
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "No JSON body"}), 400
    db.insert_alert(
        camera_name  = data.get("camera_name", "CAM-01"),
        label        = data.get("label", "unknown"),
        confidence   = data.get("confidence", 0),
        alert_type   = data.get("type", "detection"),
        severity     = data.get("severity", "LOW"),
        person_name  = data.get("person_name"),
        plate_text   = data.get("plate_text"),
        footage_path = data.get("footage_path"),
    )
    return jsonify({"status": "ok"}), 200


@app.route("/api/alerts/acknowledge/<int:alert_id>", methods=["POST"])
def acknowledge(alert_id):
    db.acknowledge_alert(alert_id)
    return jsonify({"status": "acknowledged", "id": alert_id})


@app.route("/api/alerts/clear", methods=["POST"])
def clear_alerts():
    db.clear_alerts()
    return jsonify({"status": "cleared"})


# ── STATS ────────────────────────────────────────────────────
@app.route("/api/stats", methods=["GET"])
def get_stats():
    stats = db.get_stats()
    stats["cameras_active"] = len(config.CAMERAS)
    stats["system_uptime"]  = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stats["recording"]      = config.RECORD_ON_DETECTION
    stats["email_alerts"]   = config.EMAIL_ENABLED
    return jsonify(stats)


@app.route("/api/analytics", methods=["GET"])
def get_analytics():
    days = request.args.get("days", 14, type=int)
    return jsonify(db.get_analytics(days=days))


# ── PLATES ───────────────────────────────────────────────────
@app.route("/api/plates", methods=["GET"])
def get_plates():
    limit  = _limit_arg("limit", 50)
    plates = db.get_plate_log(limit=limit)
    return jsonify({"plates": plates, "count": len(plates)})


# ── FOOTAGE ──────────────────────────────────────────────────
@app.route("/api/footage", methods=["GET"])
def get_footage():
    limit   = _limit_arg("limit", 30)
    footage = db.get_footage_list(limit=limit)
    return jsonify({"footage": footage, "count": len(footage)})


def _resolve_footage_path(filepath, allow_absolute=True):
    if not filepath:
        return None

    filepath = urllib.parse.unquote(filepath).strip()
    basename = os.path.basename(filepath)
    candidates = []

    if allow_absolute:
        candidates.append(filepath)

    if basename:
        candidates.append(os.path.join(config.FOOTAGE_DIR, basename))

    for path in candidates:
        if path and os.path.exists(path):
            return path

    if basename:
        try:
            for f in os.listdir(config.FOOTAGE_DIR):
                if f == basename or f.replace(" ", "_") == basename.replace(" ", "_"):
                    path = os.path.join(config.FOOTAGE_DIR, f)
                    if os.path.exists(path):
                        return path
        except Exception:
            pass

    return None


def _video_mimetype(full_path):
    ext = os.path.splitext(full_path)[1].lower()
    if ext == ".webm":
        return "video/webm"
    if ext in (".mp4", ".m4v", ".mov"):
        return "video/mp4"
    return "application/octet-stream"


def _inline_disposition(full_path):
    name = urllib.parse.quote(os.path.basename(full_path))
    return f"inline; filename*=UTF-8''{name}"


def _send_video_file(full_path):
    file_size = os.path.getsize(full_path)
    if file_size <= 0:
        abort(404)

    mimetype = _video_mimetype(full_path)
    range_header = request.headers.get("Range", None)

    if range_header:
        byte_start = 0
        byte_end   = file_size - 1
        match = re.search(r"bytes=(\d+)-(\d*)", range_header)
        if match:
            byte_start = int(match.group(1))
            if match.group(2):
                byte_end = min(int(match.group(2)), file_size - 1)
        if byte_start >= file_size or byte_start > byte_end:
            return Response(
                status=416,
                headers={
                    "Content-Range": f"bytes */{file_size}",
                    "Accept-Ranges": "bytes",
                }
            )
        length = byte_end - byte_start + 1

        with open(full_path, "rb") as f:
            f.seek(byte_start)
            data = f.read(length)

        return Response(
            data, 206,
            headers={
                "Content-Range":  f"bytes {byte_start}-{byte_end}/{file_size}",
                "Accept-Ranges":  "bytes",
                "Content-Length": str(length),
                "Content-Type":   mimetype,
                "Content-Disposition": _inline_disposition(full_path),
                "Cache-Control": "no-cache",
            }
        )

    resp = send_file(
        full_path,
        mimetype=mimetype,
        conditional=True,
        as_attachment=False,
        download_name=os.path.basename(full_path),
    )
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Disposition"] = _inline_disposition(full_path)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/footage/id/<int:footage_id>")
def stream_footage_by_id(footage_id):
    footage = db.get_footage_by_id(footage_id)
    if not footage:
        abort(404)

    full_path = _resolve_footage_path(footage["filepath"])
    if not full_path:
        abort(404)

    return _send_video_file(full_path)


@app.route("/footage/stream/<int:footage_id>")
def stream_footage_mjpeg(footage_id):
    footage = db.get_footage_by_id(footage_id)
    if not footage:
        abort(404)

    full_path = _resolve_footage_path(footage["filepath"])
    if not full_path:
        abort(404)

    try:
        import cv2
        import time
    except ImportError:
        return jsonify({"error": "OpenCV is required for fallback playback"}), 500

    def generate():
        cap = cv2.VideoCapture(full_path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 15
        delay = min(max(1.0 / fps, 0.01), 0.2)
        try:
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                ok, buf = cv2.imencode(".jpg", frame)
                if not ok:
                    continue
                yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" +
                       buf.tobytes() + b"\r\n")
                time.sleep(delay)
        finally:
            cap.release()

    return Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/footage/<path:filename>")
def stream_footage(filename):
    """Stream a recorded video clip — handles spaces and E drive paths."""
    full_path = _resolve_footage_path(filename, allow_absolute=False)

    if not full_path:
        return f"<h3>Video not found</h3><p>Looking for: {filename}</p>" \
               f"<p>Check the configured footage folder exists.</p>", 404

    return _send_video_file(full_path)

@app.route("/api/footage/open/<int:footage_id>")
def open_footage_folder(footage_id):
    """Return the full file path so browser can show it."""
    footage = db.get_footage_by_id(footage_id)
    if not footage:
        return jsonify({"error": "Not found"}), 404
    full_path = _resolve_footage_path(footage["filepath"])
    return jsonify({
        "path": footage["filepath"],
        "resolved_path": full_path,
        "exists": bool(full_path and os.path.exists(full_path)),
    })


@app.route("/api/footage/<int:footage_id>", methods=["DELETE"])
def delete_footage(footage_id):
    footage = db.get_footage_by_id(footage_id)
    if not footage:
        return jsonify({"error": "Not found"}), 404

    full_path = _resolve_footage_path(footage["filepath"])
    file_deleted = False
    if full_path and os.path.exists(full_path):
        try:
            os.remove(full_path)
            file_deleted = True
        except OSError as e:
            return jsonify({"error": f"Could not delete file: {e}"}), 500

    db.delete_footage(footage_id)
    return jsonify({
        "status": "deleted",
        "id": footage_id,
        "file_deleted": file_deleted
    })


# ── FACE REGISTRY ────────────────────────────────────────────
@app.route("/api/faces", methods=["GET"])
def list_faces():
    faces = db.get_known_faces()
    return jsonify({"faces": faces, "count": len(faces)})


@app.route("/api/faces/register", methods=["POST"])
def register_face():
    """
    Register a new known face.
    Send multipart/form-data with:
      - name (text)
      - image (file)
      - access_level (text, optional: authorized, watchlist, criminal, banned, suspicious)
    """
    if "name" not in request.form or "image" not in request.files:
        return jsonify({"error": "name and image required"}), 400

    name         = request.form["name"].strip()
    access_level = request.form.get("access_level", "authorized")
    img_file     = request.files["image"]

    if not name:
        return jsonify({"error": "name required"}), 400
    if access_level not in FACE_ACCESS_LEVELS:
        access_level = "authorized"

    ext = os.path.splitext(secure_filename(img_file.filename or ""))[1].lower()
    if ext not in (".jpg", ".jpeg", ".png"):
        return jsonify({"error": "image must be .jpg, .jpeg, or .png"}), 400

    safe_name = "".join(c for c in name if c.isalnum() or c in "_ -").strip()
    if not safe_name:
        return jsonify({"error": "invalid name"}), 400

    filename  = f"{safe_name}{ext}"
    save_path = os.path.join(config.FACES_DIR, filename)
    os.makedirs(config.FACES_DIR, exist_ok=True)
    img_file.save(save_path)

    db.register_face(name, save_path, access_level)

    return jsonify({
        "status": "registered",
        "name": name,
        "path": save_path
    }), 201


@app.route("/api/faces/<int:face_id>/access-level", methods=["PATCH", "POST"])
def update_face_access_level(face_id):
    face = db.get_face_by_id(face_id)
    if not face:
        return jsonify({"error": "Not found"}), 404

    data = request.get_json(silent=True) or {}
    access_level = (data.get("access_level") or "").strip().lower()
    if access_level not in FACE_ACCESS_LEVELS:
        return jsonify({"error": "invalid access_level"}), 400

    db.update_face_access_level(face_id, access_level)
    return jsonify({
        "status": "updated",
        "id": face_id,
        "access_level": access_level,
    })


@app.route("/api/faces/<int:face_id>", methods=["DELETE"])
def delete_face(face_id):
    face = db.get_face_by_id(face_id)
    if not face:
        return jsonify({"error": "Not found"}), 404

    image_deleted = False
    image_path = face.get("image_path")
    if image_path and os.path.exists(image_path):
        try:
            os.remove(image_path)
            image_deleted = True
        except OSError as e:
            return jsonify({"error": f"Could not delete image: {e}"}), 500

    db.delete_face(face_id)
    return jsonify({
        "status": "deleted",
        "id": face_id,
        "image_deleted": image_deleted
    })


# ── RUN ──────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 55)
    print("  SENTINEL·AI BACKEND SERVER")
    print(f"  Dashboard : {config.DASHBOARD_PUBLIC_URL}")
    print(f"  Admin ID  : {config.ADMIN_ID}")
    if config.AUTH_REQUIRED:
        if getattr(config, "ADMIN_PASSWORD_IS_GENERATED", False):
            print(f"  Admin PW  : {config.ADMIN_PASSWORD}  (temporary; set ADMIN_PASSWORD in .env)")
        else:
            print("  Admin PW  : loaded from .env/environment")
    print(f"  DB path   : {config.DB_PATH}")
    print(f"  Footage   : {config.FOOTAGE_DIR}")
    print("=" * 55)
    app.run(
        host  = config.FLASK_HOST,
        port  = config.FLASK_PORT,
        debug = config.FLASK_DEBUG,
        threaded = True
    )
