"""
============================================================
  SENTINEL AI — SURVEILLANCE SYSTEM
  app.py — Hardened Flask Backend & API Server
============================================================
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
import hmac
import http.client
import io
import logging
from logging.handlers import RotatingFileHandler
import math
import os
import queue
import re
import threading
import time
import urllib.parse
import uuid

from flask import (
    Flask,
    Response,
    abort,
    g,
    jsonify,
    request,
    send_file,
    send_from_directory,
    session,
)
from flask_cors import CORS
from PIL import Image, UnidentifiedImageError
from werkzeug.utils import secure_filename

import config
import database as db
from sentinel.events import event_bus, format_sse
from sentinel.health import collect_system_health
from sentinel.routes_phase4 import register_phase4_routes
from sentinel.storage import (
    get_storage_usage,
    invalidate_storage_cache,
    run_retention_sweep,
)

Image.MAX_IMAGE_PIXELS = 25_000_000

FACE_ACCESS_LEVELS = config.FACE_ACCESS_LEVELS
ALLOWED_VIDEO_EXTS = (".mp4", ".m4v", ".mov", ".webm")
ALLOWED_IMAGE_EXTS = (".jpg", ".jpeg", ".png")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9 _.'-]{1,80}$")
_RANGE_RE = re.compile(r"^bytes=(\d+)-(\d*)$")
_VIDEO_CHUNK_BYTES = 64 * 1024
_STREAM_CHUNK_BYTES = 16 * 1024


def _configure_logger() -> logging.Logger:
    logger = logging.getLogger("sentinel.api")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    try:
        os.makedirs(config.LOG_DIR, exist_ok=True)
        file_handler = RotatingFileHandler(
            config.AUDIT_LOG_PATH,
            maxBytes=2 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        pass
    return logger


class LoginRateLimiter:
    """Thread-safe sliding-window rate limiter keyed by client IP."""

    def __init__(self, max_attempts: int, window_sec: int, max_keys: int = 4096) -> None:
        self._max_attempts = max(1, int(max_attempts))
        self._window_sec = max(1, int(window_sec))
        self._max_keys = max(64, int(max_keys))
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, bucket: deque[float], now: float) -> None:
        cutoff = now - self._window_sec
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def _sweep_locked(self, now: float) -> None:
        if len(self._hits) <= self._max_keys:
            return
        for key in list(self._hits.keys()):
            bucket = self._hits[key]
            self._prune(bucket, now)
            if not bucket:
                self._hits.pop(key, None)

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            bucket = self._hits.get(key)
            if not bucket:
                return 0
            self._prune(bucket, now)
            if not bucket:
                self._hits.pop(key, None)
                return 0
            if len(bucket) < self._max_attempts:
                return 0
            remaining = int(math.ceil(self._window_sec - (now - bucket[0])))
            return max(1, remaining)

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._sweep_locked(now)
            bucket = self._hits.setdefault(key, deque())
            self._prune(bucket, now)
            bucket.append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


def _const_eq(left: str, right: str) -> bool:
    return hmac.compare_digest(str(left or "").encode("utf-8"), str(right or "").encode("utf-8"))


def _clean_log_text(value: str | None, max_len: int = 200) -> str:
    return re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()[:max_len]


logger = _configure_logger()
_login_limiter = LoginRateLimiter(
    config.LOGIN_RATE_LIMIT_ATTEMPTS,
    config.LOGIN_RATE_LIMIT_WINDOW_SEC,
)
_stream_semaphore = threading.BoundedSemaphore(config.MAX_CONCURRENT_STREAMS)
_sse_semaphore = threading.BoundedSemaphore(getattr(config, "MAX_CONCURRENT_SSE", 16))


def _client_ip() -> str:
    return (request.remote_addr or "unknown")[:64]


def _audit(
    action: str,
    outcome: str,
    resource: str | None = None,
    detail: str | None = None,
    actor: str | None = None,
) -> None:
    resolved_actor = actor
    if resolved_actor is None:
        active = getattr(g, "active_session", None)
        resolved_actor = active["admin_id"] if active else None
    ip = _client_ip()
    safe_actor = _clean_log_text(resolved_actor, 120) if resolved_actor else None
    safe_resource = _clean_log_text(resource or request.path, 200)
    safe_detail = _clean_log_text(detail, 400) if detail else None
    logger.info(
        "audit action=%s outcome=%s actor=%s ip=%s resource=%s detail=%s",
        _clean_log_text(action, 80),
        _clean_log_text(outcome, 40),
        safe_actor or "-",
        ip,
        safe_resource,
        safe_detail or "-",
    )
    try:
        db.record_audit_event(
            action=_clean_log_text(action, 80),
            outcome=_clean_log_text(outcome, 40),
            actor=safe_actor,
            ip_address=ip,
            resource=safe_resource,
            detail=safe_detail,
        )
    except Exception:
        logger.warning("Failed to persist audit event for action=%s", _clean_log_text(action, 80))


def _resolve_within_status(
    base_dir: str,
    candidate: str | None,
    allowed_exts: tuple[str, ...],
) -> tuple[str | None, str]:
    """
    Resolve candidate strictly inside base_dir without following symlinks outside.
    Returns (resolved_path, status) where status is 'ok', 'missing', or 'blocked'.
    """
    if not candidate or not isinstance(candidate, str):
        return None, "missing"
    raw = urllib.parse.unquote(candidate).strip()
    if not raw or "\x00" in raw:
        return None, "blocked"

    real_base = os.path.realpath(base_dir)
    target = raw if os.path.isabs(raw) else os.path.join(real_base, raw)
    if os.path.islink(target):
        return None, "blocked"
    real_target = os.path.realpath(target)
    try:
        common = os.path.commonpath([real_base, real_target])
    except ValueError:
        return None, "blocked"
    if common != real_base or real_target == real_base:
        return None, "blocked"
    ext = os.path.splitext(real_target)[1].lower()
    if ext not in allowed_exts:
        return None, "blocked"
    if os.path.isfile(real_target):
        return real_target, "ok"
    return None, "missing"


def _safe_resolve_within(
    base_dir: str,
    candidate: str | None,
    allowed_exts: tuple[str, ...],
) -> str | None:
    resolved, status = _resolve_within_status(base_dir, candidate, allowed_exts)
    return resolved if status == "ok" else None


def _allowed_origin(origin: str) -> bool:
    clean = (origin or "").strip().rstrip("/")
    if not clean:
        return True
    allowed = {o.rstrip("/") for o in config.CORS_ALLOWED_ORIGINS}
    return clean in allowed


def _is_authenticated() -> bool:
    if not config.AUTH_REQUIRED:
        return True
    sid = session.get("sid")
    active = db.get_active_session(sid)
    g.active_session = active
    return active is not None


def _current_csrf_token() -> str:
    active = getattr(g, "active_session", None)
    if active:
        return str(active["csrf_token"])
    return ""


def _current_role() -> str:
    if not config.AUTH_REQUIRED:
        return "admin"
    active = getattr(g, "active_session", None)
    if not active:
        return "viewer"
    role = active.get("role")
    return str(role) if role in db.VALID_ROLES else "viewer"


def _current_actor() -> str:
    active = getattr(g, "active_session", None)
    if active and active.get("admin_id"):
        return str(active["admin_id"])
    return config.ADMIN_ID


def _current_user_id() -> int | None:
    active = getattr(g, "active_session", None)
    if active and active.get("user_id") is not None:
        return int(active["user_id"])
    return None


def _current_user_payload() -> dict[str, object]:
    if not config.AUTH_REQUIRED:
        return {
            "id": None,
            "username": config.ADMIN_ID,
            "role": "admin",
            "allowed_cameras": [],
        }
    active = getattr(g, "active_session", None)
    if not active:
        return {"id": None, "username": "", "role": "viewer", "allowed_cameras": []}
    return {
        "id": active.get("user_id"),
        "username": str(active.get("admin_id") or ""),
        "role": str(active.get("role") or "admin"),
        "allowed_cameras": list(active.get("allowed_cameras") or []),
    }


def _allowed_cameras_scope() -> list[str] | None:
    """Return None for unrestricted roles (admin/operator) or explicit allowlist for viewer."""
    if _current_role() in ("admin", "operator"):
        return None
    active = getattr(g, "active_session", None)
    if not active:
        return []
    return list(active.get("allowed_cameras") or [])


def _can_access_camera(cam_name: str) -> bool:
    scope = _allowed_cameras_scope()
    if scope is None:
        return True
    return cam_name in scope


def _require_roles(*roles: str):
    role = _current_role()
    if role in roles:
        return None
    _audit(
        "rbac_denied",
        "denied",
        detail=f"role={role} required={','.join(roles)}",
    )
    return jsonify({"error": "Insufficient permissions for this action"}), 403


def _session_still_valid(sid: str | None) -> bool:
    """Re-verify an active session during long-lived streams/SSE so logout stops delivery."""
    if not config.AUTH_REQUIRED:
        return True
    return db.get_active_session(sid) is not None


def _session_can_access_camera(sid: str | None, cam_name: str) -> bool:
    """Re-verify both session validity and live camera RBAC scope for long-lived streams."""
    if not config.AUTH_REQUIRED:
        return True
    active = db.get_active_session(sid)
    if not active:
        return False
    if active.get("role") in ("admin", "operator"):
        return True
    return cam_name in (active.get("allowed_cameras") or [])


def _offset_arg(name: str = "offset") -> int:
    raw = request.args.get(name)
    if raw is None:
        return 0
    try:
        return max(0, min(int(raw), 1_000_000))
    except (TypeError, ValueError):
        return 0


def _make_stream_guard(on_release=None):
    """Return an idempotent, thread-safe stream cleanup callback releasing _stream_semaphore."""
    lock = threading.Lock()
    done = False

    def release() -> None:
        nonlocal done
        with lock:
            if done:
                return
            done = True
        try:
            if on_release is not None:
                on_release()
        finally:
            _stream_semaphore.release()

    return release


def _limit_arg(name: str, default: int) -> int:
    raw = request.args.get(name)
    if raw is None:
        return max(1, min(default, config.MAX_API_LIMIT))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    return max(1, min(value, config.MAX_API_LIMIT))


def _video_mimetype(full_path: str) -> str:
    ext = os.path.splitext(full_path)[1].lower()
    if ext == ".webm":
        return "video/webm"
    if ext in (".mp4", ".m4v", ".mov"):
        return "video/mp4"
    return "application/octet-stream"


def _inline_disposition(full_path: str) -> str:
    name = urllib.parse.quote(os.path.basename(full_path))
    return f"inline; filename*=UTF-8''{name}"


def _stream_file_range(full_path: str, byte_start: int, length: int):
    remaining = length
    with open(full_path, "rb") as fh:
        fh.seek(byte_start)
        while remaining > 0:
            chunk = fh.read(min(_VIDEO_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _send_video_file(full_path: str) -> Response:
    try:
        file_size = os.path.getsize(full_path)
    except OSError:
        abort(404)
    if file_size <= 0:
        abort(404)

    mimetype = _video_mimetype(full_path)
    range_header = request.headers.get("Range")

    if range_header:
        match = _RANGE_RE.fullmatch(range_header.strip())
        if not match:
            return Response(
                status=416,
                headers={
                    "Content-Range": f"bytes */{file_size}",
                    "Accept-Ranges": "bytes",
                },
            )
        byte_start = int(match.group(1))
        byte_end = min(int(match.group(2)), file_size - 1) if match.group(2) else file_size - 1
        if byte_start >= file_size or byte_start > byte_end:
            return Response(
                status=416,
                headers={
                    "Content-Range": f"bytes */{file_size}",
                    "Accept-Ranges": "bytes",
                },
            )
        length = byte_end - byte_start + 1
        return Response(
            _stream_file_range(full_path, byte_start, length),
            status=206,
            direct_passthrough=True,
            headers={
                "Content-Range": f"bytes {byte_start}-{byte_end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(length),
                "Content-Type": mimetype,
                "Content-Disposition": _inline_disposition(full_path),
                "Cache-Control": "no-store",
            },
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
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _validate_and_reencode_face_image(img_file, ext: str) -> bytes:
    """Validate uploaded bytes as a genuine image and re-encode to strip EXIF/metadata."""
    raw = img_file.read()
    if not raw:
        raise ValueError("Uploaded image is empty.")
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(raw)) as decoded:
            fmt = (decoded.format or "").upper()
            if fmt not in ("JPEG", "PNG"):
                raise ValueError("Only genuine JPEG and PNG images are accepted.")
            out = io.BytesIO()
            if ext == ".png":
                decoded.convert("RGB").save(out, format="PNG")
            else:
                decoded.convert("RGB").save(out, format="JPEG", quality=92)
            return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError("Invalid or corrupted image file.") from exc


def create_app(
    camera_manager=None,
    model_manager=None,
    notifier=None,
    face_registry=None,
) -> Flask:
    """Build and configure the hardened Sentinel AI Flask application."""
    config.validate_security_config()
    db.init_db()
    db.sync_configured_cameras(config.CAMERAS)

    frontend_dist = os.path.join(config.BASE_DIR, "frontend", "dist")
    legacy_static = os.path.join(config.BASE_DIR, "static")

    def _ui_root() -> tuple[str, bool]:
        if os.path.isfile(os.path.join(frontend_dist, "index.html")):
            return frontend_dist, True
        return frontend_dist, False

    def _serve_spa_index() -> Response:
        ui_dir, ready = _ui_root()
        if not ready:
            body = (
                "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                "<title>Sentinel AI — Frontend Build Required</title></head>"
                "<body><h1>Sentinel AI Console Not Built</h1>"
                "<p>Run <code>cd frontend &amp;&amp; npm ci &amp;&amp; npm run build</code> "
                "or <code>powershell -ExecutionPolicy Bypass -File .\\scripts\\setup.ps1</code>, "
                "then reload this page.</p></body></html>"
            )
            return Response(
                body,
                status=503,
                mimetype="text/html; charset=utf-8",
                headers={"Cache-Control": "no-store"},
            )
        resp = send_from_directory(ui_dir, "index.html")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    flask_app = Flask(__name__, static_folder=legacy_static)
    flask_app.secret_key = config.SECRET_KEY
    flask_app.permanent_session_lifetime = timedelta(minutes=config.SESSION_LIFETIME_MINUTES)
    flask_app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=config.SESSION_COOKIE_SECURE,
        SESSION_COOKIE_NAME=config.SESSION_COOKIE_NAME,
        MAX_CONTENT_LENGTH=config.MAX_UPLOAD_MB * 1024 * 1024,
    )

    CORS(
        flask_app,
        origins=config.CORS_ALLOWED_ORIGINS,
        supports_credentials=True,
        allow_headers=["Content-Type", "X-CSRF-Token"],
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )

    os.makedirs(flask_app.static_folder, exist_ok=True)
    os.makedirs(config.FOOTAGE_DIR, exist_ok=True)
    os.makedirs(config.SNAPSHOTS_DIR, exist_ok=True)
    os.makedirs(config.FACES_DIR, exist_ok=True)

    @flask_app.before_request
    def enforce_security_guards():
        if request.method == "OPTIONS":
            return None

        # Validate Origin header on all state-changing requests
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("Origin")
            if origin and not _allowed_origin(origin):
                _audit("origin_check", "denied", detail=f"Blocked origin={origin[:120]}")
                return jsonify({"error": "Origin not allowed"}), 403

        public_endpoints = {
            "index",
            "spa_route",
            "frontend_assets",
            "health",
            "client_config",
            "auth_status",
            "login",
            "receive_alert",
            "static",
        }
        if (
            request.endpoint in public_endpoints
            or request.path.startswith("/static/")
            or request.path.startswith("/assets/")
        ):
            return None

        if not _is_authenticated():
            return jsonify({"error": "Authentication required"}), 401

        # Enforce CSRF token on authenticated state-changing requests
        if config.AUTH_REQUIRED and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            expected_csrf = _current_csrf_token()
            provided_csrf = request.headers.get("X-CSRF-Token", "")
            if not expected_csrf or not _const_eq(provided_csrf, expected_csrf):
                _audit("csrf_check", "denied", detail="Missing or invalid CSRF token")
                return jsonify({"error": "Invalid or missing CSRF token"}), 403
        return None

    @flask_app.after_request
    def add_security_headers(resp: Response) -> Response:
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        resp.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if config.SESSION_COOKIE_SECURE:
            resp.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        csp_policy = (
            "default-src 'self'; "
            "img-src 'self' data: blob:; "
            "media-src 'self' blob:; "
            "style-src 'self'; "
            "font-src 'self'; "
            "script-src 'self'; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "object-src 'none'; "
            "base-uri 'self'"
        )
        resp.headers.setdefault("Content-Security-Policy", csp_policy)
        if (
            request.path.startswith("/api/")
            or request.path.startswith("/footage/")
        ):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    # ── JSON ERROR HANDLERS ──────────────────────────────────
    @flask_app.errorhandler(400)
    def handle_400(_err):
        return jsonify({"error": "Bad request"}), 400

    @flask_app.errorhandler(401)
    def handle_401(_err):
        return jsonify({"error": "Authentication required"}), 401

    @flask_app.errorhandler(403)
    def handle_403(_err):
        return jsonify({"error": "Forbidden"}), 403

    @flask_app.errorhandler(404)
    def handle_404(_err):
        return jsonify({"error": "Not found"}), 404

    @flask_app.errorhandler(405)
    def handle_405(_err):
        return jsonify({"error": "Method not allowed"}), 405

    @flask_app.errorhandler(413)
    def handle_413(_err):
        return jsonify({"error": f"Payload exceeds {config.MAX_UPLOAD_MB} MB limit"}), 413

    @flask_app.errorhandler(500)
    def handle_500(_err):
        logger.exception("Unhandled internal server error on %s", request.path)
        return jsonify({"error": "Internal server error"}), 500

    # ── DASHBOARD & SPA ROUTES ───────────────────────────────
    @flask_app.route("/")
    def index():
        return _serve_spa_index()

    @flask_app.route("/assets/<path:filename>")
    def frontend_assets(filename: str):
        assets_dir = os.path.join(frontend_dist, "assets")
        if not os.path.isdir(assets_dir):
            abort(404)
        resp = send_from_directory(assets_dir, filename)
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp

    @flask_app.route("/live")
    @flask_app.route("/cameras")
    @flask_app.route("/zones")
    @flask_app.route("/alerts")
    @flask_app.route("/recordings")
    @flask_app.route("/analytics")
    @flask_app.route("/health")
    @flask_app.route("/users")
    @flask_app.route("/demo")
    @flask_app.route("/settings")
    @flask_app.route("/login")
    def spa_route():
        return _serve_spa_index()

    @flask_app.route("/api/health", methods=["GET"])
    def health():
        if not _is_authenticated():
            return jsonify({"status": "ok"})
        return jsonify(
            {
                "status": "ok",
                "app_name": config.APP_NAME,
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "database_ready": os.path.exists(config.DB_PATH),
                "footage_ready": os.path.isdir(config.FOOTAGE_DIR),
                "faces_ready": os.path.isdir(config.FACES_DIR),
                "biometrics_enabled": config.BIOMETRICS_ENABLED,
            }
        )

    @flask_app.route("/api/config", methods=["GET"])
    def client_config():
        authed = _is_authenticated()
        payload: dict[str, object] = {
            "app_name": config.APP_NAME,
            "auth_required": config.AUTH_REQUIRED,
            "authenticated": authed,
            "biometrics_enabled": config.BIOMETRICS_ENABLED,
        }
        if authed:
            scope = _allowed_cameras_scope()
            all_cams = db.get_cameras()
            if scope is not None:
                visible_cams = [c for c in all_cams if c["name"] in scope]
            else:
                visible_cams = all_cams
            camera_name = (
                visible_cams[0]["name"]
                if visible_cams
                else (config.CAMERAS[0]["name"] if (config.CAMERAS and scope is None) else "")
            )
            payload["camera_name"] = camera_name
            payload["stream_url"] = (
                f"/api/stream/{urllib.parse.quote(camera_name, safe='')}" if camera_name else ""
            )
            payload["csrf_token"] = _current_csrf_token()
            payload["user"] = _current_user_payload()
        return jsonify(payload)

    @flask_app.route("/api/auth/status", methods=["GET"])
    def auth_status():
        authed = _is_authenticated()
        payload: dict[str, object] = {
            "authenticated": authed,
            "auth_required": config.AUTH_REQUIRED,
        }
        if authed:
            payload["csrf_token"] = _current_csrf_token()
            payload["user"] = _current_user_payload()
        return jsonify(payload)

    @flask_app.route("/api/auth/login", methods=["POST"])
    def login():
        ip = _client_ip()
        retry_after = _login_limiter.retry_after(ip)
        if retry_after > 0:
            _audit("login", "rate_limited", detail=f"retry_after={retry_after}s")
            resp = jsonify({"error": "Too many login attempts. Please wait and try again."})
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry_after)
            return resp

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        username = str(data.get("username") or data.get("admin_id") or "").strip()
        password = str(data.get("password", ""))

        user = db.authenticate_user(username, password)
        if user is not None:
            _login_limiter.clear(ip)
            session.clear()
            sess = db.create_session(
                user["username"],
                role=user["role"],
                user_id=user["id"],
                allowed_cameras=user["allowed_cameras"],
            )
            session["sid"] = sess["sid"]
            session.permanent = True
            _audit(
                "login",
                "success",
                actor=sess["admin_id"],
                detail=f"role={sess['role']}",
            )
            return jsonify(
                {
                    "status": "ok",
                    "authenticated": True,
                    "csrf_token": sess["csrf_token"],
                    "user": {
                        "id": user["id"],
                        "username": user["username"],
                        "role": user["role"],
                        "allowed_cameras": user["allowed_cameras"],
                    },
                }
            )

        _login_limiter.record_failure(ip)
        _audit("login", "failure", actor=username or "unknown")
        return jsonify({"error": "Invalid credentials or account deactivated"}), 401

    @flask_app.route("/api/auth/logout", methods=["POST"])
    def logout():
        sid = session.get("sid")
        active = getattr(g, "active_session", None)
        actor = active["admin_id"] if active else None
        db.revoke_session(sid)
        session.clear()
        _audit("logout", "success", actor=actor)
        return jsonify({"status": "logged_out"})

    # ── AUTHENTICATED LIVE STREAM PROXY & SSE EVENTS ─────────
    @flask_app.route("/api/stream/<path:cam_name>", methods=["GET"])
    def proxy_live_stream(cam_name: str):
        decoded_name = urllib.parse.unquote(cam_name).strip()
        valid_cameras = {c["name"] for c in config.CAMERAS}
        for row in db.get_cameras():
            valid_cameras.add(row["name"])
        if camera_manager is not None and camera_manager.has_camera(decoded_name):
            valid_cameras.add(decoded_name)
        if decoded_name not in valid_cameras:
            return jsonify({"error": "Camera not found"}), 404
        if not _can_access_camera(decoded_name):
            _audit("stream_access", "denied", resource=f"/api/stream/{decoded_name}")
            return jsonify({"error": "Forbidden"}), 403

        if not _stream_semaphore.acquire(blocking=False):
            return jsonify({"error": "Maximum concurrent stream viewers reached"}), 503

        sid = session.get("sid")
        check_interval = max(0.05, float(config.STREAM_SESSION_CHECK_INTERVAL_SEC))

        # Fast in-process stream path when running under unified launcher
        if camera_manager is not None and camera_manager.has_camera(decoded_name):
            cleanup_local = _make_stream_guard()

            def generate_local():
                last_check = time.monotonic()
                stream_epoch = db.get_revocation_epoch()
                try:
                    while True:
                        if not camera_manager.has_camera(decoded_name):
                            break
                        if db.is_session_locally_revoked(sid, stream_epoch):
                            if not _session_can_access_camera(sid, decoded_name):
                                break
                            stream_epoch = db.get_revocation_epoch()
                        now = time.monotonic()
                        if now - last_check >= check_interval:
                            last_check = now
                            if not _session_can_access_camera(sid, decoded_name):
                                break
                        frame_bytes = camera_manager.get_latest_frame(decoded_name)
                        if frame_bytes:
                            if db.is_session_locally_revoked(sid, stream_epoch):
                                if not _session_can_access_camera(sid, decoded_name):
                                    break
                                stream_epoch = db.get_revocation_epoch()
                            yield (
                                b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                                + frame_bytes
                                + b"\r\n"
                            )
                        time.sleep(config.STREAM_FRAME_DELAY_SEC)
                finally:
                    cleanup_local()

            resp = Response(
                generate_local(),
                mimetype="multipart/x-mixed-replace; boundary=frame",
                headers={"Cache-Control": "no-store"},
            )
            resp.call_on_close(cleanup_local)
            return resp

        upstream_path = f"/video_feed/{urllib.parse.quote(decoded_name, safe='')}"
        upstream_host = (
            config.STREAM_HOST if config.STREAM_HOST in config.LOOPBACK_HOSTS else "127.0.0.1"
        )
        conn = http.client.HTTPConnection(upstream_host, config.STREAM_PORT, timeout=1.5)
        try:
            conn.request(
                "GET",
                upstream_path,
                headers={"X-Stream-Token": config.STREAM_INTERNAL_TOKEN},
            )
            upstream = conn.getresponse()
            if upstream.status != 200:
                conn.close()
                _stream_semaphore.release()
                return jsonify({"error": "Camera stream unavailable"}), 503
        except (OSError, http.client.HTTPException):
            conn.close()
            _stream_semaphore.release()
            return jsonify({"error": "Camera stream unavailable"}), 503

        cleanup = _make_stream_guard(conn.close)

        def generate():
            last_check = time.monotonic()
            stream_epoch = db.get_revocation_epoch()
            read_fn = getattr(upstream, "read1", upstream.read)
            try:
                while True:
                    if db.is_session_locally_revoked(sid, stream_epoch):
                        if not _session_can_access_camera(sid, decoded_name):
                            break
                        stream_epoch = db.get_revocation_epoch()
                    now = time.monotonic()
                    if now - last_check >= check_interval:
                        last_check = now
                        if not _session_can_access_camera(sid, decoded_name):
                            break
                    try:
                        chunk = read_fn(_STREAM_CHUNK_BYTES)
                    except TimeoutError:
                        last_check = time.monotonic()
                        if not _session_can_access_camera(sid, decoded_name):
                            break
                        continue
                    except (OSError, http.client.HTTPException):
                        break
                    if not chunk:
                        break
                    if db.is_session_locally_revoked(sid, stream_epoch):
                        if not _session_can_access_camera(sid, decoded_name):
                            break
                        stream_epoch = db.get_revocation_epoch()
                    now = time.monotonic()
                    if now - last_check >= check_interval:
                        last_check = now
                        if not _session_can_access_camera(sid, decoded_name):
                            break
                    yield chunk
            finally:
                cleanup()

        resp = Response(
            generate(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )
        resp.call_on_close(cleanup)
        return resp

    @flask_app.route("/api/events", methods=["GET"])
    def stream_events():
        """Authenticated Server-Sent Events stream with live session & Viewer RBAC filtering."""
        if not _sse_semaphore.acquire(blocking=False):
            return jsonify({"error": "Maximum concurrent event streams reached"}), 503

        sid = session.get("sid")
        sub_id, sub_queue = event_bus.subscribe()
        keepalive = max(0.2, float(config.SSE_KEEPALIVE_SEC))
        check_interval = max(0.05, float(config.STREAM_SESSION_CHECK_INTERVAL_SEC))
        poll_timeout = min(keepalive, check_interval)
        released = {"done": False}

        def cleanup() -> None:
            if not released["done"]:
                released["done"] = True
                try:
                    event_bus.unsubscribe(sub_id)
                finally:
                    _sse_semaphore.release()

        def generate():
            last_keepalive = time.monotonic()
            try:
                if not _session_still_valid(sid):
                    return
                yield format_sse(
                    "connected",
                    {
                        "app_name": config.APP_NAME,
                        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    },
                )
                while True:
                    active_sess = (
                        db.get_active_session(sid) if config.AUTH_REQUIRED else {"role": "admin"}
                    )
                    if active_sess is None:
                        break
                    try:
                        msg = sub_queue.get(timeout=poll_timeout)
                    except queue.Empty:
                        now = time.monotonic()
                        if now - last_keepalive >= keepalive:
                            last_keepalive = now
                            yield ": keepalive\n\n"
                        continue
                    if msg is None:
                        break
                    active_sess = (
                        db.get_active_session(sid) if config.AUTH_REQUIRED else {"role": "admin"}
                    )
                    if active_sess is None:
                        break
                    if active_sess.get("role") == "viewer":
                        ev_name = msg.get("event")
                        ev_data = msg.get("data") or {}
                        if ev_name == "health":
                            # Strip global cross-camera counts and aggregate FPS for scoped viewers
                            yield format_sse(
                                "health",
                                {"engine_status": ev_data.get("engine_status", "offline")},
                            )
                            continue
                        ev_cam = ev_data.get("camera_name")
                        allowed = active_sess.get("allowed_cameras") or []
                        if not ev_cam or ev_cam not in allowed:
                            continue
                    yield format_sse(msg["event"], msg["data"])
            finally:
                cleanup()

        resp = Response(
            generate(),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )
        resp.call_on_close(cleanup)
        return resp

    # ── CAMERAS & SYSTEM HEALTH ──────────────────────────────
    @flask_app.route("/api/cameras", methods=["GET"])
    def list_cameras():
        if camera_manager is not None:
            cams = camera_manager.camera_statuses()
        else:
            cams = db.get_cameras()
        scope = _allowed_cameras_scope()
        if scope is not None:
            cams = [c for c in cams if c.get("name") in scope]
        return jsonify({"cameras": cams, "count": len(cams)})

    @flask_app.route("/api/cameras/<path:cam_name>/state", methods=["PATCH", "POST"])
    def set_camera_state(cam_name: str):
        denied = _require_roles("admin", "operator")
        if denied:
            return denied
        decoded_name = urllib.parse.unquote(cam_name).strip()
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
            return jsonify({"error": "JSON object with boolean 'enabled' required"}), 400
        enabled = bool(data["enabled"])

        if camera_manager is not None:
            updated = camera_manager.set_camera_enabled(decoded_name, enabled)
        else:
            updated = db.set_camera_enabled(decoded_name, enabled)

        if not updated:
            return jsonify({"error": "Camera not found"}), 404

        event_bus.publish(
            "camera_status",
            {
                "camera_name": decoded_name,
                "enabled": enabled,
                "status": "connecting" if enabled else "deactivated",
            },
        )
        _audit(
            "camera_state",
            "success",
            resource=f"/api/cameras/{decoded_name}/state",
            detail=f"enabled={enabled}",
        )
        return jsonify(
            {
                "status": "updated",
                "camera_name": decoded_name,
                "enabled": enabled,
            }
        )

    @flask_app.route("/api/system/health", methods=["GET"])
    def system_health():
        payload = collect_system_health(
            camera_manager=camera_manager,
            model_manager=model_manager,
            notifier=notifier,
        )
        scope = _allowed_cameras_scope()
        if scope is not None:
            cam_block = payload.get("cameras")
            filtered: list[dict[str, object]] = []
            if isinstance(cam_block, dict) and isinstance(cam_block.get("items"), list):
                filtered = [c for c in cam_block["items"] if c.get("name") in scope]
                payload["cameras"] = {
                    "total": len(filtered),
                    "enabled": sum(1 for c in filtered if bool(c.get("enabled", True))),
                    "online": sum(1 for c in filtered if c.get("status") == "online"),
                    "items": filtered,
                }
            elif isinstance(cam_block, list):
                filtered = [c for c in cam_block if c.get("name") in scope]
                payload["cameras"] = filtered
            # Scope aggregate engine FPS strictly to viewer's permitted cameras
            engine_block = payload.get("engine")
            if isinstance(engine_block, dict):
                scoped_fps = round(sum(float(c.get("fps") or 0.0) for c in filtered), 1)
                scoped_ai_fps = (
                    round(
                        sum(float(c.get("ai_fps") or 0.0) for c in filtered) / len(filtered),
                        2,
                    )
                    if filtered
                    else 0.0
                )
                engine_block["fps"] = scoped_fps
                engine_block["ai_fps"] = scoped_ai_fps
            # Scope footage/snapshot storage counters via direct SQL aggregate (no 500-row cap)
            storage_block = payload.get("storage")
            if isinstance(storage_block, dict):
                scoped_count, scoped_kb = (
                    db.get_scoped_footage_stats(scope) if scope else (0, 0)
                )
                scoped_bytes = int(scoped_kb * 1024)
                quota_gb = float(storage_block.get("quota_gb") or config.MAX_FOOTAGE_DISK_GB)
                quota_bytes = int(max(0.05, quota_gb) * (1024**3))
                storage_block["footage_bytes"] = scoped_bytes
                storage_block["footage_mb"] = round(scoped_bytes / (1024**2), 2)
                storage_block["footage_files"] = scoped_count
                storage_block["snapshot_bytes"] = 0
                storage_block["snapshot_mb"] = 0.0
                storage_block["snapshot_files"] = 0
                storage_block["quota_used_pct"] = (
                    round(min(100.0, (scoped_bytes / quota_bytes) * 100.0), 1)
                    if quota_bytes
                    else 0.0
                )
            payload.pop("notifications", None)
        return jsonify(payload)

    @flask_app.route("/api/storage/retention/run", methods=["POST"])
    def trigger_retention():
        denied = _require_roles("admin")
        if denied:
            return denied
        if camera_manager is not None:
            result = run_retention_sweep(active_files=camera_manager.active_recording_paths)
        else:
            # Two-process safety: protect recently written segments when camera_manager is external
            result = run_retention_sweep(
                active_files=[],
                active_grace_sec=max(60, int(config.RECORD_SEGMENT_SECONDS) + 30),
            )
        _audit(
            "retention_sweep",
            "success",
            detail=f"deleted_footage={result['deleted_footage']} freed={result['freed_bytes']}",
        )
        return jsonify({"status": "ok", **result, "storage": get_storage_usage()})

    # ── ALERTS ───────────────────────────────────────────────
    @flask_app.route("/api/alerts", methods=["GET"])
    def get_alerts():
        limit = _limit_arg("limit", 100)
        offset = _offset_arg("offset")
        severity = request.args.get("severity")
        unacked = request.args.get("unacknowledged", "false").lower() == "true"
        search = request.args.get("search")
        camera_name = request.args.get("camera")
        alert_type = request.args.get("type")
        status_filter = request.args.get("status")
        date_from = request.args.get("from")
        date_to = request.args.get("to")
        alerts, total = db.query_alerts(
            limit=limit,
            offset=offset,
            severity=severity,
            unacknowledged_only=unacked,
            search=search,
            camera_name=camera_name,
            alert_type=alert_type,
            status=status_filter,
            date_from=date_from,
            date_to=date_to,
            allowed_cameras=_allowed_cameras_scope(),
        )
        return jsonify(
            {
                "alerts": alerts,
                "count": len(alerts),
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": (offset + len(alerts)) < total,
            }
        )

    @flask_app.route("/api/alerts/<int:alert_id>/snapshot", methods=["GET"])
    def get_alert_snapshot(alert_id: int):
        alert = db.get_alert_by_id(alert_id)
        if not alert or not alert.get("snapshot_path"):
            return jsonify({"error": "Snapshot not found"}), 404
        if not _can_access_camera(str(alert.get("camera_name") or "")):
            _audit("snapshot_read", "denied", detail=f"RBAC blocked snapshot for alert={alert_id}")
            return jsonify({"error": "Forbidden"}), 403
        full_path, status = _resolve_within_status(
            config.SNAPSHOTS_DIR, alert.get("snapshot_path"), ALLOWED_IMAGE_EXTS
        )
        if status == "blocked":
            _audit("snapshot_read", "denied", detail=f"Blocked snapshot path for alert={alert_id}")
            return jsonify({"error": "Snapshot not found"}), 404
        if not full_path:
            return jsonify({"error": "Snapshot not found"}), 404
        ext = os.path.splitext(full_path)[1].lower()
        mime = "image/png" if ext == ".png" else "image/jpeg"
        resp = send_file(full_path, mimetype=mime)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.route("/api/alert", methods=["POST"])
    def receive_alert():
        """Internal ingestion endpoint — disabled unless ENGINE_API_TOKEN is configured."""
        if not config.ENGINE_API_TOKEN:
            _audit("internal_alert", "denied", detail="ENGINE_API_TOKEN not configured")
            return jsonify({"error": "Internal alert ingestion is disabled"}), 403

        provided_token = request.headers.get("X-Engine-Token", "")
        if not _const_eq(provided_token, config.ENGINE_API_TOKEN):
            _audit("internal_alert", "denied", detail="Invalid X-Engine-Token")
            return jsonify({"error": "Invalid engine token"}), 401

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400

        raw_label = data.get("label")
        if not isinstance(raw_label, str) or not raw_label.strip() or len(raw_label.strip()) > 80:
            return jsonify({"error": "Invalid label"}), 400
        label = raw_label.strip()

        raw_cam = data.get("camera_name", "CAM-01")
        if not isinstance(raw_cam, str) or not raw_cam.strip() or len(raw_cam.strip()) > 120:
            return jsonify({"error": "Invalid camera_name"}), 400

        raw_conf = data.get("confidence", 0)
        try:
            conf_val = float(raw_conf)
            if not math.isfinite(conf_val) or conf_val < 0 or conf_val > 100:
                return jsonify({"error": "Invalid confidence"}), 400
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid confidence"}), 400

        severity = str(data.get("severity", "LOW")).strip().upper()
        if severity not in config.VALID_SEVERITIES:
            return jsonify({"error": "Invalid severity"}), 400

        alert_type = str(data.get("type", "detection")).strip().lower()
        if alert_type not in config.VALID_ALERT_TYPES:
            return jsonify({"error": "Invalid alert type"}), 400

        raw_person = data.get("person_name")
        alert_id = db.insert_alert(
            camera_name=raw_cam.strip(),
            label=label,
            confidence=conf_val,
            alert_type=alert_type,
            severity=severity,
            person_name=raw_person if isinstance(raw_person, str) else None,
        )
        event_bus.publish(
            "alert",
            {
                "id": alert_id,
                "camera_name": raw_cam.strip(),
                "label": label,
                "confidence": conf_val,
                "alert_type": alert_type,
                "severity": severity,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )
        return jsonify({"status": "ok", "id": alert_id}), 201

    @flask_app.route("/api/alerts/acknowledge/<int:alert_id>", methods=["POST"])
    def acknowledge(alert_id: int):
        denied = _require_roles("admin", "operator")
        if denied:
            return denied
        updated = db.acknowledge_alert(alert_id, actor=_current_actor())
        if not updated:
            return jsonify({"error": "Alert not found"}), 404
        _audit("alert_acknowledge", "success", resource=f"/api/alerts/{alert_id}")
        return jsonify({"status": "acknowledged", "id": alert_id})

    @flask_app.route("/api/alerts/clear", methods=["POST"])
    def clear_alerts():
        denied = _require_roles("admin")
        if denied:
            return denied
        deleted = db.clear_alerts()
        _audit("alerts_clear", "success", detail=f"deleted={deleted}")
        return jsonify({"status": "cleared", "deleted": deleted})

    # ── AUDIT LOGS ───────────────────────────────────────────
    @flask_app.route("/api/audit-logs", methods=["GET"])
    def list_audit_logs():
        denied = _require_roles("admin")
        if denied:
            return denied
        limit = _limit_arg("limit", 100)
        logs = db.get_audit_logs(limit=limit)
        return jsonify({"logs": logs, "count": len(logs)})

    # ── STATS & ANALYTICS ────────────────────────────────────
    @flask_app.route("/api/stats", methods=["GET"])
    def get_stats():
        scope = _allowed_cameras_scope()
        stats = db.get_stats(allowed_cameras=scope)
        cams = (
            camera_manager.camera_statuses()
            if camera_manager is not None
            else db.get_cameras()
        )
        if scope is not None:
            cams = [c for c in cams if c.get("name") in scope]
        stats["cameras_configured"] = (
            len(cams) if (cams or scope is not None) else len(config.CAMERAS)
        )
        stats["cameras_enabled"] = sum(1 for c in cams if bool(c.get("enabled", True)))
        stats["cameras_active"] = sum(1 for c in cams if c.get("status") == "online")
        stats["server_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        stats["system_uptime"] = stats["server_time"]
        stats["recording"] = bool(config.RECORD_ON_DETECTION or config.CONTINUOUS_RECORDING)
        stats["email_alerts"] = config.EMAIL_ENABLED
        return jsonify(stats)

    @flask_app.route("/api/analytics", methods=["GET"])
    def get_analytics():
        days = request.args.get("days", 14, type=int)
        return jsonify(db.get_analytics(days=days, allowed_cameras=_allowed_cameras_scope()))

    # ── FOOTAGE ──────────────────────────────────────────────
    @flask_app.route("/api/footage", methods=["GET"])
    def get_footage():
        limit = _limit_arg("limit", 30)
        offset = _offset_arg("offset")
        footage, total = db.query_footage(
            limit=limit,
            offset=offset,
            camera_name=request.args.get("camera"),
            trigger=request.args.get("trigger"),
            search=request.args.get("search"),
            date_from=request.args.get("from"),
            date_to=request.args.get("to"),
            allowed_cameras=_allowed_cameras_scope(),
        )
        # Never expose raw server filesystem paths in list responses
        sanitized = [
            {
                "id": item["id"],
                "camera_name": item.get("camera_name"),
                "filename": os.path.basename(item.get("filepath") or ""),
                "trigger": item.get("trigger"),
                "started_at": item.get("started_at"),
                "ended_at": item.get("ended_at"),
                "size_kb": item.get("size_kb", 0),
            }
            for item in footage
        ]
        return jsonify(
            {
                "footage": sanitized,
                "count": len(sanitized),
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": (offset + len(sanitized)) < total,
                "storage": get_storage_usage(),
            }
        )

    @flask_app.route("/footage/id/<int:footage_id>")
    def stream_footage_by_id(footage_id: int):
        footage = db.get_footage_by_id(footage_id)
        if not footage:
            return jsonify({"error": "Footage not found"}), 404
        if not _can_access_camera(str(footage.get("camera_name") or "")):
            _audit("footage_read", "denied", detail=f"RBAC blocked footage id={footage_id}")
            return jsonify({"error": "Forbidden"}), 403

        full_path, status = _resolve_within_status(
            config.FOOTAGE_DIR, footage.get("filepath"), ALLOWED_VIDEO_EXTS
        )
        if status == "blocked":
            _audit(
                "footage_read",
                "denied",
                detail=f"Blocked out-of-bounds path for id={footage_id}",
            )
            return jsonify({"error": "Footage file not found"}), 404
        if not full_path:
            return jsonify({"error": "Footage file not found"}), 404

        return _send_video_file(full_path)

    @flask_app.route("/footage/stream/<int:footage_id>")
    def stream_footage_mjpeg(footage_id: int):
        footage = db.get_footage_by_id(footage_id)
        if not footage:
            return jsonify({"error": "Footage not found"}), 404
        cam_owner = str(footage.get("camera_name") or "")
        if not _can_access_camera(cam_owner):
            _audit(
                "footage_stream",
                "denied",
                detail=f"RBAC blocked footage stream id={footage_id}",
            )
            return jsonify({"error": "Forbidden"}), 403

        full_path, status = _resolve_within_status(
            config.FOOTAGE_DIR, footage.get("filepath"), ALLOWED_VIDEO_EXTS
        )
        if status == "blocked":
            _audit(
                "footage_stream",
                "denied",
                detail=f"Blocked out-of-bounds path for id={footage_id}",
            )
            return jsonify({"error": "Footage file not found"}), 404
        if not full_path:
            return jsonify({"error": "Footage file not found"}), 404

        try:
            import cv2
        except ImportError:
            return jsonify({"error": "OpenCV is required for fallback playback"}), 500

        if not _stream_semaphore.acquire(blocking=False):
            return jsonify({"error": "Maximum concurrent stream viewers reached"}), 503

        stop_flag = threading.Event()
        cleanup = _make_stream_guard(stop_flag.set)
        sid = session.get("sid")
        check_interval = max(0.05, float(config.STREAM_SESSION_CHECK_INTERVAL_SEC))

        def generate():
            last_check = time.monotonic()
            cap = None
            try:
                cap = cv2.VideoCapture(full_path)
                raw_fps = cap.get(cv2.CAP_PROP_FPS)
                fps = raw_fps if (raw_fps and not math.isnan(raw_fps) and raw_fps > 0) else 15.0
                delay = min(max(1.0 / fps, 0.01), 0.2)
                while not stop_flag.is_set():
                    now = time.monotonic()
                    if now - last_check >= check_interval:
                        last_check = now
                        if not _session_can_access_camera(sid, cam_owner):
                            break
                    ok, frame = cap.read()
                    if not ok:
                        break
                    ok, buf = cv2.imencode(".jpg", frame)
                    if not ok:
                        continue
                    if stop_flag.is_set():
                        break
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                        + buf.tobytes()
                        + b"\r\n"
                    )
                    stop_flag.wait(delay)
            finally:
                if cap is not None:
                    cap.release()
                cleanup()

        resp = Response(
            generate(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )
        resp.call_on_close(cleanup)
        return resp

    @flask_app.route("/footage/<path:filename>")
    def stream_footage(filename: str):
        """Stream a recorded video clip strictly within FOOTAGE_DIR with Viewer RBAC check."""
        full_path, status = _resolve_within_status(
            config.FOOTAGE_DIR, filename, ALLOWED_VIDEO_EXTS
        )
        if status == "blocked":
            _audit("footage_read", "denied", detail="Blocked out-of-bounds filename request")
            return jsonify({"error": "Video not found"}), 404
        if not full_path:
            return jsonify({"error": "Video not found"}), 404
        scope = _allowed_cameras_scope()
        if scope is not None:
            target_base = os.path.basename(full_path)
            if not db.viewer_can_access_footage_file(target_base, scope):
                _audit("footage_read", "denied", detail="RBAC blocked direct footage filename")
                return jsonify({"error": "Forbidden"}), 403
        return _send_video_file(full_path)

    @flask_app.route("/api/footage/<int:footage_id>", methods=["DELETE"])
    def delete_footage(footage_id: int):
        denied = _require_roles("admin")
        if denied:
            return denied
        footage = db.get_footage_by_id(footage_id)
        if not footage:
            return jsonify({"error": "Not found"}), 404

        full_path, status = _resolve_within_status(
            config.FOOTAGE_DIR, footage.get("filepath"), ALLOWED_VIDEO_EXTS
        )
        file_deleted = False
        if status == "ok" and full_path and os.path.isfile(full_path):
            try:
                os.remove(full_path)
                file_deleted = True
            except OSError:
                logger.exception("Failed to delete footage file for id=%s", footage_id)
                return jsonify({"error": "Could not delete footage file"}), 500
        elif status == "blocked":
            _audit(
                "footage_delete",
                "blocked_path",
                detail=f"Skipped out-of-bounds file deletion for id={footage_id}",
            )

        db.delete_footage(footage_id)
        invalidate_storage_cache()
        _audit("footage_delete", "success", resource=f"/api/footage/{footage_id}")
        return jsonify(
            {
                "status": "deleted",
                "id": footage_id,
                "file_deleted": file_deleted,
            }
        )

    # ── FACE REGISTRY (GOVERNED & FAIL-CLOSED) ───────────────
    @flask_app.route("/api/faces", methods=["GET"])
    def list_faces():
        denied = _require_roles("admin", "operator")
        if denied:
            return denied
        limit = _limit_arg("limit", 200)
        faces = db.get_known_faces(limit=limit)
        sanitized = [
            {
                "id": f["id"],
                "name": f["name"],
                "added_on": f["added_on"],
                "access_level": f["access_level"],
            }
            for f in faces
        ]
        return jsonify(
            {
                "faces": sanitized,
                "count": len(sanitized),
                "biometrics_enabled": config.BIOMETRICS_ENABLED,
            }
        )

    @flask_app.route("/api/faces/register", methods=["POST"])
    def register_face():
        """Register a face only when biometrics governance is explicitly enabled."""
        denied = _require_roles("admin")
        if denied:
            return denied
        if not config.BIOMETRICS_ENABLED:
            _audit("face_register", "denied", detail="Biometrics disabled by policy")
            return (
                jsonify(
                    {
                        "error": (
                            "Biometric enrollment is disabled until consent, retention, "
                            "and access-control requirements are reviewed and enabled."
                        )
                    }
                ),
                403,
            )

        if "name" not in request.form or "image" not in request.files:
            return jsonify({"error": "name and image are required"}), 400

        name = request.form["name"].strip()
        if not _SAFE_NAME_RE.fullmatch(name):
            return (
                jsonify(
                    {
                        "error": (
                            "Invalid name. Use 1-80 letters, digits, spaces, or _ . ' -"
                        )
                    }
                ),
                400,
            )

        access_level = (request.form.get("access_level") or "").strip().lower()
        if access_level not in FACE_ACCESS_LEVELS:
            return jsonify({"error": "Invalid access_level"}), 400

        img_file = request.files["image"]
        ext = os.path.splitext(secure_filename(img_file.filename or ""))[1].lower()
        if ext not in ALLOWED_IMAGE_EXTS:
            return jsonify({"error": "image must be .jpg, .jpeg, or .png"}), 400

        try:
            clean_bytes = _validate_and_reencode_face_image(img_file, ext)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        os.makedirs(config.FACES_DIR, exist_ok=True)
        stored_filename = f"{uuid.uuid4().hex}{ext}"
        save_path = os.path.join(config.FACES_DIR, stored_filename)
        try:
            with open(save_path, "wb") as fh:
                fh.write(clean_bytes)
            face_id, old_image_path = db.register_face(name, stored_filename, access_level)
        except Exception:
            if os.path.exists(save_path):
                try:
                    os.remove(save_path)
                except OSError:
                    pass
            logger.exception("Failed to register face record")
            return jsonify({"error": "Failed to save face record"}), 500

        if old_image_path and old_image_path != stored_filename:
            old_resolved = _safe_resolve_within(
                config.FACES_DIR, old_image_path, ALLOWED_IMAGE_EXTS
            )
            if old_resolved and old_resolved != os.path.realpath(save_path):
                try:
                    os.remove(old_resolved)
                except OSError:
                    logger.warning("Could not clean up replaced face image for id=%s", face_id)

        if face_registry is not None:
            face_registry.invalidate()
        _audit(
            "face_register",
            "success",
            resource=f"/api/faces/{face_id}",
            detail=f"access_level={access_level}",
        )
        return (
            jsonify(
                {
                    "status": "registered",
                    "id": face_id,
                    "name": name,
                    "access_level": access_level,
                }
            ),
            201,
        )

    @flask_app.route("/api/faces/<int:face_id>/access-level", methods=["PATCH", "POST"])
    def update_face_access_level(face_id: int):
        denied = _require_roles("admin")
        if denied:
            return denied
        face = db.get_face_by_id(face_id)
        if not face:
            return jsonify({"error": "Not found"}), 404

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        raw_level = data.get("access_level")
        if not isinstance(raw_level, str):
            return jsonify({"error": "Invalid access_level"}), 400
        access_level = raw_level.strip().lower()
        if access_level not in FACE_ACCESS_LEVELS:
            return jsonify({"error": "Invalid access_level"}), 400

        db.update_face_access_level(face_id, access_level)
        if face_registry is not None:
            face_registry.invalidate()
        _audit(
            "face_update_access",
            "success",
            resource=f"/api/faces/{face_id}",
            detail=f"access_level={access_level}",
        )
        return jsonify(
            {
                "status": "updated",
                "id": face_id,
                "access_level": access_level,
            }
        )

    @flask_app.route("/api/faces/<int:face_id>", methods=["DELETE"])
    def delete_face(face_id: int):
        denied = _require_roles("admin")
        if denied:
            return denied
        face = db.get_face_by_id(face_id)
        if not face:
            return jsonify({"error": "Not found"}), 404

        image_deleted = False
        resolved_image, status = _resolve_within_status(
            config.FACES_DIR, face.get("image_path"), ALLOWED_IMAGE_EXTS
        )
        if status == "ok" and resolved_image and os.path.isfile(resolved_image):
            try:
                os.remove(resolved_image)
                image_deleted = True
            except OSError:
                logger.exception("Failed to delete face image for id=%s", face_id)
                return jsonify({"error": "Could not delete image file"}), 500
        elif status == "blocked":
            _audit(
                "face_delete",
                "blocked_path",
                detail=f"Skipped out-of-bounds face image deletion for id={face_id}",
            )

        db.delete_face(face_id)
        if face_registry is not None:
            face_registry.invalidate()
        _audit("face_delete", "success", resource=f"/api/faces/{face_id}")
        return jsonify(
            {
                "status": "deleted",
                "id": face_id,
                "image_deleted": image_deleted,
            }
        )

    register_phase4_routes(
        flask_app,
        camera_manager=camera_manager,
        audit_fn=_audit,
        require_roles_fn=_require_roles,
        current_actor_fn=_current_actor,
        current_role_fn=_current_role,
        current_user_id_fn=_current_user_id,
        allowed_cameras_scope_fn=_allowed_cameras_scope,
        can_access_camera_fn=_can_access_camera,
        session_still_valid_fn=_session_still_valid,
        stream_semaphore=_stream_semaphore,
        make_stream_guard_fn=_make_stream_guard,
        send_video_file_fn=_send_video_file,
    )

    return flask_app


app = create_app()


if __name__ == "__main__":
    logger.info(
        "Starting %s Backend Server on %s:%s",
        config.APP_NAME,
        config.FLASK_HOST,
        config.FLASK_PORT,
    )
    print("=" * 58)
    print(f"  {config.APP_NAME.upper()} BACKEND SERVER")
    print(f"  Dashboard  : {config.DASHBOARD_PUBLIC_URL}")
    print(f"  Admin ID   : {config.ADMIN_ID}")
    if config.AUTH_REQUIRED:
        if config.ADMIN_PASSWORD_IS_GENERATED:
            print(
                f"  Admin PW   : {config.ADMIN_PASSWORD}  "
                "(temporary local password; set ADMIN_PASSWORD or ADMIN_PASSWORD_HASH in .env)"
            )
        else:
            print("  Admin PW   : loaded from environment")
    print(f"  Biometrics : {'ENABLED' if config.BIOMETRICS_ENABLED else 'DISABLED (default)'}")
    print(f"  DB path    : {config.DB_PATH}")
    print("=" * 58)

    try:
        from waitress import serve

        waitress_threads = max(20, int(config.MAX_CONCURRENT_STREAMS) * 2 + 8)
        serve(app, host=config.FLASK_HOST, port=config.FLASK_PORT, threads=waitress_threads)
    except ImportError:
        app.run(
            host=config.FLASK_HOST,
            port=config.FLASK_PORT,
            debug=False,
            threaded=True,
        )
