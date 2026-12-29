# ============================================================
#   SENTINEL AI — SURVEILLANCE SYSTEM
#   config.py — central configuration & security validation
# ============================================================

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import urllib.parse

from werkzeug.security import check_password_hash, generate_password_hash

try:
    from dotenv import load_dotenv as _python_load_dotenv
except ImportError:
    _python_load_dotenv = None


def _load_dotenv(path: str) -> None:
    if not os.path.exists(path):
        return
    if _python_load_dotenv is not None:
        _python_load_dotenv(path, override=False)
        return
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        pass


_load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return default if value is None else value.strip()


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(
    name: str,
    default: int,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    try:
        parsed = int(_env(name, str(default)))
    except ValueError:
        parsed = default
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def _env_float(
    name: str,
    default: float,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    try:
        parsed = float(_env(name, str(default)))
        if not math.isfinite(parsed):
            parsed = default
    except ValueError:
        parsed = default
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def _env_path(name: str, default: str) -> str:
    value = os.getenv(name)
    if not value or not value.strip():
        return default
    return os.path.abspath(os.path.expanduser(value.strip()))


def _camera_source(value: str | None) -> int | str:
    if value is None or str(value).strip() == "":
        return 1
    raw = str(value).strip()
    try:
        return int(raw)
    except ValueError:
        return raw


# Brand & identity
APP_NAME = "Sentinel AI"

# Project paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = _env_path("DATA_DIR", os.path.join(BASE_DIR, "data"))
DB_PATH = _env_path("DB_PATH", os.path.join(DATA_DIR, "surveillance.db"))
FOOTAGE_DIR = _env_path("FOOTAGE_DIR", os.path.join(DATA_DIR, "footage"))
SNAPSHOTS_DIR = _env_path("SNAPSHOTS_DIR", os.path.join(DATA_DIR, "snapshots"))
FACES_DIR = _env_path("FACES_DIR", os.path.join(DATA_DIR, "known_faces"))
LOG_DIR = _env_path("LOG_DIR", os.path.join(DATA_DIR, "logs"))
AUDIT_LOG_PATH = _env_path("AUDIT_LOG_PATH", os.path.join(LOG_DIR, "sentinel_audit.log"))
ALARM_SOUND = _env_path("ALARM_SOUND", os.path.join(BASE_DIR, "assets", "alarm.wav"))

YOLO_MODEL = _env("YOLO_MODEL", "yolov8s.pt")
YOLO_MODEL_PATH = (
    YOLO_MODEL if os.path.isabs(YOLO_MODEL) else os.path.join(BASE_DIR, YOLO_MODEL)
)
YOLO_MODEL_SHA256 = _env("YOLO_MODEL_SHA256", "")
WEAPONS_MODEL = _env_path("WEAPONS_MODEL", os.path.join(BASE_DIR, "weapons.pt"))
WEAPONS_MODEL_SHA256 = _env("WEAPONS_MODEL_SHA256", "")


def redact_camera_source(source: object) -> str:
    """Strip embedded user:pass@ and query/fragment/param secrets from RTSP/HTTP URLs."""
    raw = str(source if source is not None else "").strip()
    if "://" not in raw:
        return raw
    try:
        scheme_sep = raw.index("://")
        scheme = raw[:scheme_sep].lower()
        rest = raw[scheme_sep + 3 :]
        slash_idx = rest.find("/")
        authority = rest if slash_idx == -1 else rest[:slash_idx]
        path_and_more = "" if slash_idx == -1 else rest[slash_idx:]
        # Safely strip any credentials before the last '@' inside authority,
        # even when passwords contain literal '?' or '#' characters.
        if "@" in authority:
            before_at, after_at = authority.rsplit("@", 1)
            # Reject ambiguous '@' appearing after query/fragment/param delimiters
            if "@" in before_at and any(sep in before_at for sep in ("?", "#", ";")):
                return "[redacted-url]"
            authority = after_at
        # If query/fragment/param delimiter appears before any '/', any '/' was
        # part of the query/fragment/param payload, not a URL path.
        if any(sep in authority for sep in ("?", "#", ";")):
            path_and_more = ""
        # Strip query/fragment/params from authority for pathless URLs
        # (e.g. rtsp://user:pass@192.168.1.10:554?token=abc/SECRET)
        authority = authority.split("?", 1)[0].split("#", 1)[0].split(";", 1)[0].strip()
        # Reject unencoded '/' inside userinfo (which leaves '@' in path/query/fragment)
        if "@" in path_and_more:
            return "[redacted-url]"
        # Strip query/fragment/params from display string so token/password params never leak
        clean_path = path_and_more.split("?", 1)[0].split("#", 1)[0].split(";", 1)[0]
        if not authority or any(ord(ch) < 32 or ch.isspace() for ch in authority):
            return "[redacted-url]"
        return f"{scheme}://{authority}{clean_path}"
    except ValueError:
        return "[redacted-url]"


def _load_cameras() -> list[dict[str, object]]:
    raw_json = _env("CAMERAS_JSON", "")
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list) and parsed:
                cams: list[dict[str, object]] = []
                seen_names: set[str] = set()
                for idx, item in enumerate(parsed):
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("name") or f"CAM-{idx + 1:02d}").strip()
                    if not name or name in seen_names:
                        continue
                    seen_names.add(name)
                    cams.append(
                        {
                            "id": _camera_source(item.get("id", item.get("source", idx))),
                            "name": name,
                            "type": str(item.get("type", "webcam")).strip() or "webcam",
                        }
                    )
                if cams:
                    return cams
        except ValueError:
            pass
    return [
        {
            "id": _camera_source(os.getenv("CAMERA_SOURCE", os.getenv("CAMERA_ID", "1"))),
            "name": _env("CAMERA_NAME", "CAM-01 Main Entrance"),
            "type": _env("CAMERA_TYPE", "webcam"),
        }
    ]


# Camera settings
CAMERAS = _load_cameras()

FRAME_WIDTH = _env_int("FRAME_WIDTH", 1280, minimum=160)
FRAME_HEIGHT = _env_int("FRAME_HEIGHT", 720, minimum=120)
TARGET_FPS = _env_int("TARGET_FPS", 30, minimum=1)
STREAM_JPEG_QUALITY = _env_int("STREAM_JPEG_QUALITY", 68, minimum=10)
STREAM_FRAME_DELAY_SEC = 1 / max(TARGET_FPS, 1)
CAMERA_RECONNECT_DELAY = _env_float("CAMERA_RECONNECT_DELAY", 1.5)
CAMERA_BACKENDS = tuple(
    item.strip().upper()
    for item in _env("CAMERA_BACKENDS", "MSMF,ANY").split(",")
    if item.strip()
)
CAMERA_FOURCC = _env("CAMERA_FOURCC", "MJPG")
AUTO_CAMERA_FALLBACK = _env_bool("AUTO_CAMERA_FALLBACK", False)
CAMERA_FALLBACK_IDS = tuple(
    int(item.strip())
    for item in _env("CAMERA_FALLBACK_IDS", "0,1,2,3").split(",")
    if item.strip().isdigit()
)


# Biometrics governance — fail-closed defaults
# Disabled by default until consent, retention, and access-control controls are verified.
BIOMETRICS_ENABLED = _env_bool("BIOMETRICS_ENABLED", False)
# Loose folder files must NEVER be auto-enrolled or classified as authorized.
FACE_INCLUDE_LOOSE_FILES = False

FACE_ACCESS_LEVELS = ("authorized", "watchlist", "suspicious", "banned", "criminal")
FACE_RISK_PRIORITY = {
    "criminal": 5,
    "banned": 4,
    "suspicious": 3,
    "watchlist": 2,
    "authorized": 1,
}


# AI detection settings
CONFIDENCE_THRESHOLD = _env_float("CONFIDENCE_THRESHOLD", 0.50)
FACE_TOLERANCE = _env_float("FACE_TOLERANCE", 0.52)
FACE_DISTANCE_MARGIN = _env_float("FACE_DISTANCE_MARGIN", 0.05)
FACE_DETECTION_SCALE = _env_float("FACE_DETECTION_SCALE", 0.5)
FACE_DETECTION_MODEL = _env("FACE_DETECTION_MODEL", "hog")
FACE_DETECTION_UPSAMPLE = _env_int("FACE_DETECTION_UPSAMPLE", 1, minimum=0)
FACE_ENROLL_UPSAMPLE = _env_int("FACE_ENROLL_UPSAMPLE", 1, minimum=0)
FACE_ENCODING_JITTERS = _env_int("FACE_ENCODING_JITTERS", 1, minimum=1)
FACE_DUPLICATE_DISTANCE = _env_float("FACE_DUPLICATE_DISTANCE", 0.28)
FACE_RELOAD_INTERVAL_SEC = _env_int("FACE_RELOAD_INTERVAL_SEC", 5, minimum=1)
FACE_RECOGNITION_INTERVAL = _env_int("FACE_RECOGNITION_INTERVAL", 3, minimum=1)
ALERT_COOLDOWN_SEC = _env_int("ALERT_COOLDOWN_SEC", 8, minimum=1)
MOTION_AREA_THRESHOLD = _env_int("MOTION_AREA_THRESHOLD", 4000, minimum=1)
MOTION_CHECK_INTERVAL = _env_int("MOTION_CHECK_INTERVAL", 3, minimum=1)
AI_SUBMIT_INTERVAL = _env_int("AI_SUBMIT_INTERVAL", 1, minimum=1)
AI_TARGET_FPS = _env_int("AI_TARGET_FPS", 10, minimum=1)
AI_IMGSZ = _env_int("AI_IMGSZ", 640, minimum=160)
AI_IOU = _env_float("AI_IOU", 0.45)
AI_MAX_DETECTIONS = _env_int("AI_MAX_DETECTIONS", 80, minimum=1)
PERSON_DETECTION_CONF = _env_float("PERSON_DETECTION_CONF", 0.25)
GENERAL_OBJECT_CONF = _env_float("GENERAL_OBJECT_CONF", 0.35)

VALID_SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
VALID_ALERT_TYPES = ("detection", "face", "motion", "weapon", "system")

WEAPON_CLASSES = [
    "knife",
    "gun",
    "pistol",
    "rifle",
    "grenade",
    "scissors",
    "baseball bat",
    "fire",
]
PERSON_CLASS = "person"

COMMON_OBJECT_CLASSES = {
    "person",
    "bicycle",
    "car",
    "motorcycle",
    "bus",
    "truck",
    "backpack",
    "handbag",
    "suitcase",
    "bottle",
    "cell phone",
    "laptop",
    "chair",
    "couch",
    "bed",
    "dining table",
    "tv",
    "remote",
    "keyboard",
    "mouse",
    "microwave",
    "oven",
    "toaster",
    "sink",
    "refrigerator",
    "book",
    "clock",
    "umbrella",
    "fire hydrant",
}


# Night vision
NIGHT_MODE_AUTO = _env_bool("NIGHT_MODE_AUTO", True)
NIGHT_BRIGHTNESS_THRESH = _env_int("NIGHT_BRIGHTNESS_THRESH", 60, minimum=0)


# Recording & storage retention
RECORD_ON_DETECTION = _env_bool("RECORD_ON_DETECTION", True)
CONTINUOUS_RECORDING = _env_bool("CONTINUOUS_RECORDING", True)
RECORD_SEGMENT_SECONDS = _env_int("RECORD_SEGMENT_SECONDS", 120, minimum=10)
RECORD_SECONDS_BEFORE = _env_int("RECORD_SECONDS_BEFORE", 3, minimum=0)
RECORD_SECONDS_AFTER = _env_int("RECORD_SECONDS_AFTER", 5, minimum=1)
FOOTAGE_RETENTION_DAYS = _env_int("FOOTAGE_RETENTION_DAYS", 7, minimum=1, maximum=3650)
MAX_FOOTAGE_DISK_GB = _env_float("MAX_FOOTAGE_DISK_GB", 10.0, minimum=0.05, maximum=100000.0)
SNAPSHOT_RETENTION_DAYS = _env_int("SNAPSHOT_RETENTION_DAYS", 14, minimum=1, maximum=3650)
RETENTION_CHECK_INTERVAL_SEC = _env_int("RETENTION_CHECK_INTERVAL_SEC", 300, minimum=10)
VIDEO_CODEC = _env("VIDEO_CODEC", "avc1")
VIDEO_EXT = _env("VIDEO_EXT", ".mp4")
VIDEO_CODEC_FALLBACKS = [
    ("avc1", ".mp4"),
    ("H264", ".mp4"),
    ("X264", ".mp4"),
    ("VP90", ".webm"),
    ("VP80", ".webm"),
    ("mp4v", ".mp4"),
]


# Notifications (bounded worker queue; external connectors disabled by default)
NOTIFICATION_QUEUE_SIZE = _env_int("NOTIFICATION_QUEUE_SIZE", 64, minimum=4)
EMAIL_ENABLED = _env_bool("EMAIL_ENABLED", False)
EMAIL_SENDER = _env("EMAIL_SENDER", "")
EMAIL_PASSWORD = _env("EMAIL_PASSWORD", "")
EMAIL_RECEIVER = _env("EMAIL_RECEIVER", "")
EMAIL_SMTP_HOST = _env("EMAIL_SMTP_HOST", "smtp.gmail.com")
EMAIL_SMTP_PORT = _env_int("EMAIL_SMTP_PORT", 587, minimum=1, maximum=65535)
EMAIL_SMTP_TIMEOUT_SEC = _env_int("EMAIL_SMTP_TIMEOUT_SEC", 15, minimum=1)
EMAIL_ATTACH_SNAPSHOT = _env_bool("EMAIL_ATTACH_SNAPSHOT", False)

# Optional free-tier push connectors (disabled by default)
NTFY_ENABLED = _env_bool("NTFY_ENABLED", False)
NTFY_URL = _env("NTFY_URL", "https://ntfy.sh")
NTFY_TOPIC = _env("NTFY_TOPIC", "")
TELEGRAM_ENABLED = _env_bool("TELEGRAM_ENABLED", False)
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = _env("TELEGRAM_CHAT_ID", "")


# Health, SSE & real-time session checks
ENGINE_HEARTBEAT_INTERVAL_SEC = _env_int("ENGINE_HEARTBEAT_INTERVAL_SEC", 5, minimum=1)
ENGINE_HEARTBEAT_STALE_SEC = _env_int("ENGINE_HEARTBEAT_STALE_SEC", 20, minimum=5)
SSE_KEEPALIVE_SEC = _env_float("SSE_KEEPALIVE_SEC", 15.0, minimum=0.2, maximum=120.0)
STREAM_SESSION_CHECK_INTERVAL_SEC = _env_float(
    "STREAM_SESSION_CHECK_INTERVAL_SEC", 0.25, minimum=0.05, maximum=2.0
)


# Sound alarm
ALARM_ENABLED = _env_bool("ALARM_ENABLED", True)
ALARM_DURATION_SEC = _env_int("ALARM_DURATION_SEC", 3, minimum=1)


# Flask/dashboard server & security
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
FLASK_HOST = _env("FLASK_HOST", "127.0.0.1")
FLASK_PORT = _env_int("FLASK_PORT", 5000, minimum=1, maximum=65535)
FLASK_DEBUG = _env_bool("FLASK_DEBUG", False)
ALLOW_NON_LOCAL_BIND = _env_bool("ALLOW_NON_LOCAL_BIND", False)
ALLOW_INSECURE_NON_LOCAL_HTTP = _env_bool("ALLOW_INSECURE_NON_LOCAL_HTTP", False)

AUTH_REQUIRED = _env_bool("AUTH_REQUIRED", True)
ADMIN_ID = _env("ADMIN_ID", "Admin")
_RAW_ADMIN_PASSWORD = _env("ADMIN_PASSWORD", "")
_RAW_ADMIN_PASSWORD_HASH = _env("ADMIN_PASSWORD_HASH", "")
ADMIN_PASSWORD_IS_GENERATED = not bool(_RAW_ADMIN_PASSWORD or _RAW_ADMIN_PASSWORD_HASH)
ADMIN_PASSWORD = (
    _RAW_ADMIN_PASSWORD
    if _RAW_ADMIN_PASSWORD
    else ("" if _RAW_ADMIN_PASSWORD_HASH else secrets.token_urlsafe(16))
)
ADMIN_PASSWORD_HASH = (
    _RAW_ADMIN_PASSWORD_HASH
    if _RAW_ADMIN_PASSWORD_HASH
    else generate_password_hash(ADMIN_PASSWORD, method="scrypt")
)


def _load_or_create_local_secret(data_dir: str) -> str:
    """Persist an auto-generated local secret inside DATA_DIR so multi-process runs share it."""
    secret_file = os.path.join(data_dir, ".secret_key")
    try:
        if os.path.isfile(secret_file):
            with open(secret_file, "r", encoding="utf-8") as fh:
                existing = fh.read().strip()
            if len(existing) >= 32:
                return existing
        os.makedirs(data_dir, exist_ok=True)
        generated = secrets.token_hex(32)
        try:
            fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(generated)
            try:
                from sentinel.crypto import restrict_file_permissions

                restrict_file_permissions(secret_file)
            except Exception:
                try:
                    os.chmod(secret_file, 0o600)
                except OSError:
                    pass
            return generated
        except FileExistsError:
            with open(secret_file, "r", encoding="utf-8") as fh:
                existing = fh.read().strip()
            if len(existing) >= 32:
                return existing
            return generated
    except OSError:
        return secrets.token_hex(32)


_RAW_SECRET_KEY = _env("SECRET_KEY", "")
SECRET_KEY_IS_GENERATED = not bool(_RAW_SECRET_KEY)
SECRET_KEY = _RAW_SECRET_KEY or _load_or_create_local_secret(DATA_DIR)

SESSION_COOKIE_NAME = _env("SESSION_COOKIE_NAME", "sentinel_ai_session")
SESSION_LIFETIME_MINUTES = _env_int("SESSION_LIFETIME_MINUTES", 60, minimum=5)
LOGIN_RATE_LIMIT_ATTEMPTS = _env_int("LOGIN_RATE_LIMIT_ATTEMPTS", 5, minimum=1)
LOGIN_RATE_LIMIT_WINDOW_SEC = _env_int("LOGIN_RATE_LIMIT_WINDOW_SEC", 60, minimum=5)
MAX_UPLOAD_MB = _env_int("MAX_UPLOAD_MB", 10, minimum=1)
MAX_CONCURRENT_STREAMS = _env_int("MAX_CONCURRENT_STREAMS", 8, minimum=1)
MAX_CONCURRENT_SSE = _env_int("MAX_CONCURRENT_SSE", 16, minimum=2)

# Dedicated encryption-at-rest key for stored RTSP camera credentials
# Stored outside SQLite and Git via env var or key file in DATA_DIR.
CREDENTIALS_ENCRYPTION_KEY = _env("CREDENTIALS_ENCRYPTION_KEY", "")
CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS = tuple(
    item.strip()
    for item in _env("CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS", "").split(",")
    if item.strip()
)
CREDENTIALS_KEY_FILE = _env_path(
    "CREDENTIALS_KEY_FILE", os.path.join(DATA_DIR, ".credentials.key")
)
CREDENTIALS_AUTO_GENERATE_KEY = _env_bool("CREDENTIALS_AUTO_GENERATE_KEY", True)


# MJPEG stream server & public URLs
STREAM_HOST = _env("STREAM_HOST", "127.0.0.1")
STREAM_PORT = _env_int("STREAM_PORT", 8080, minimum=1, maximum=65535)
STREAM_PUBLIC_URL = _env("STREAM_PUBLIC_URL", f"http://127.0.0.1:{STREAM_PORT}")
DASHBOARD_PUBLIC_URL = _env("DASHBOARD_PUBLIC_URL", f"http://127.0.0.1:{FLASK_PORT}")
SESSION_COOKIE_SECURE = _env_bool(
    "SESSION_COOKIE_SECURE",
    DASHBOARD_PUBLIC_URL.lower().startswith("https://"),
)

_RAW_CORS_ORIGINS = _env("CORS_ALLOWED_ORIGINS", "")
CORS_ALLOWED_ORIGINS = (
    [item.strip().rstrip("/") for item in _RAW_CORS_ORIGINS.split(",") if item.strip()]
    if _RAW_CORS_ORIGINS
    else [DASHBOARD_PUBLIC_URL.rstrip("/")]
)

ENGINE_API_TOKEN = _env("ENGINE_API_TOKEN", "")
_RAW_STREAM_INTERNAL_TOKEN = _env("STREAM_INTERNAL_TOKEN", "")
STREAM_INTERNAL_TOKEN = _RAW_STREAM_INTERNAL_TOKEN or hmac.new(
    SECRET_KEY.encode("utf-8"),
    b"sentinel-ai-stream-token-v1",
    hashlib.sha256,
).hexdigest()


# Database/API limits
MAX_ALERTS_IN_DB = _env_int("MAX_ALERTS_IN_DB", 10000, minimum=1)
MAX_AUDIT_LOG_ROWS = _env_int("MAX_AUDIT_LOG_ROWS", 20000, minimum=100)
DB_TIMEOUT_SEC = _env_int("DB_TIMEOUT_SEC", 30, minimum=1)
MAX_API_LIMIT = _env_int("MAX_API_LIMIT", 500, minimum=1)

_PLACEHOLDER_SECRETS = frozenset(
    {
        "replace-with-a-long-random-string",
        "changeme",
        "secret",
        "secret-key",
        "your-secret-key",
    }
)
_PLACEHOLDER_PASSWORDS = frozenset(
    {
        "change-this-before-use",
        "changeme",
        "password",
        "admin",
        "123456",
        "12345678",
    }
)
_DUMMY_PASSWORD_HASH = generate_password_hash(
    "sentinel-dummy-timing-equalizer-value", method="scrypt"
)


def _validate_http_url(name: str, url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{name} must be a valid http:// or https:// URL.")


def validate_security_config() -> None:
    """Fail closed when insecure placeholder secrets or unsafe bindings are configured."""
    if not SECRET_KEY_IS_GENERATED:
        lowered_secret = SECRET_KEY.lower()
        if (
            lowered_secret in _PLACEHOLDER_SECRETS
            or lowered_secret.startswith("replace-with-")
            or lowered_secret.startswith("change-this-")
            or len(SECRET_KEY) < 32
        ):
            raise ValueError(
                "SECRET_KEY is weak or uses a placeholder value. "
                "Set a random 32+ character SECRET_KEY in .env or leave it unset to auto-generate."
            )

    if AUTH_REQUIRED and not _RAW_ADMIN_PASSWORD_HASH and not ADMIN_PASSWORD_IS_GENERATED:
        lowered_pw = ADMIN_PASSWORD.lower()
        if (
            lowered_pw in _PLACEHOLDER_PASSWORDS
            or lowered_pw.startswith("change-this-")
            or len(ADMIN_PASSWORD) < 8
        ):
            raise ValueError(
                "ADMIN_PASSWORD is weak or uses a placeholder value. "
                "Set an 8+ character password (or ADMIN_PASSWORD_HASH) in .env."
            )

    if _RAW_ADMIN_PASSWORD_HASH and not _RAW_ADMIN_PASSWORD_HASH.startswith(("scrypt:", "pbkdf2:")):
        raise ValueError(
            "ADMIN_PASSWORD_HASH must be a Werkzeug scrypt: or pbkdf2: password hash."
        )

    if ENGINE_API_TOKEN and len(ENGINE_API_TOKEN) < 16:
        raise ValueError("ENGINE_API_TOKEN must be at least 16 characters when configured.")

    if _RAW_STREAM_INTERNAL_TOKEN and len(_RAW_STREAM_INTERNAL_TOKEN) < 16:
        raise ValueError("STREAM_INTERNAL_TOKEN must be at least 16 characters when configured.")

    if CREDENTIALS_ENCRYPTION_KEY or CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS:
        from sentinel.crypto import CredentialKeyError, validate_fernet_key

        try:
            if CREDENTIALS_ENCRYPTION_KEY:
                validate_fernet_key(CREDENTIALS_ENCRYPTION_KEY)
            for prev_key in CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS:
                validate_fernet_key(prev_key)
        except CredentialKeyError as exc:
            raise ValueError(str(exc)) from exc

    if FLASK_DEBUG and FLASK_HOST not in LOOPBACK_HOSTS:
        raise ValueError(
            "FLASK_DEBUG=true is forbidden on non-loopback FLASK_HOST bindings."
        )

    if not ALLOW_NON_LOCAL_BIND:
        if FLASK_HOST not in LOOPBACK_HOSTS:
            raise ValueError(
                f"FLASK_HOST={FLASK_HOST!r} is non-loopback; set ALLOW_NON_LOCAL_BIND=true "
                "only after reviewing TLS/reverse-proxy security."
            )
        if STREAM_HOST not in LOOPBACK_HOSTS:
            raise ValueError(
                f"STREAM_HOST={STREAM_HOST!r} is non-loopback; set ALLOW_NON_LOCAL_BIND=true "
                "only after reviewing TLS/reverse-proxy security."
            )
    else:
        if FLASK_HOST not in LOOPBACK_HOSTS:
            if not AUTH_REQUIRED:
                raise ValueError("AUTH_REQUIRED=false is forbidden on non-loopback bindings.")
            if not SESSION_COOKIE_SECURE and not ALLOW_INSECURE_NON_LOCAL_HTTP:
                raise ValueError(
                    "Non-loopback FLASK_HOST requires HTTPS (SESSION_COOKIE_SECURE=true / "
                    "https:// DASHBOARD_PUBLIC_URL) or explicit ALLOW_INSECURE_NON_LOCAL_HTTP=true."
                )
        if STREAM_HOST not in LOOPBACK_HOSTS and not ALLOW_INSECURE_NON_LOCAL_HTTP:
            raise ValueError(
                "Non-loopback STREAM_HOST serves plaintext HTTP MJPEG and requires explicit "
                "ALLOW_INSECURE_NON_LOCAL_HTTP=true (or bind STREAM_HOST to 127.0.0.1)."
            )

    _validate_http_url("DASHBOARD_PUBLIC_URL", DASHBOARD_PUBLIC_URL)
    _validate_http_url("STREAM_PUBLIC_URL", STREAM_PUBLIC_URL)

    for origin in CORS_ALLOWED_ORIGINS:
        if origin == "*" or "*" in origin:
            raise ValueError("CORS_ALLOWED_ORIGINS must not contain wildcards ('*').")
        _validate_http_url("CORS_ALLOWED_ORIGINS entry", origin)


def verify_admin_credentials(admin_id: str, password: str) -> bool:
    """Verify admin credentials using constant-time ID check and scrypt password hash."""
    if not AUTH_REQUIRED:
        return True
    id_ok = hmac.compare_digest(
        str(admin_id or "").encode("utf-8"),
        ADMIN_ID.encode("utf-8"),
    )
    # Always verify against a real hash to avoid username-enumeration timing leaks.
    target_hash = ADMIN_PASSWORD_HASH if id_ok else _DUMMY_PASSWORD_HASH
    pw_ok = check_password_hash(target_hash, str(password or ""))
    return bool(id_ok and pw_ok)


def verify_file_sha256(filepath: str, expected_sha256: str) -> None:
    """Verify a file's SHA-256 digest when an expected hash is configured."""
    expected = (expected_sha256 or "").strip().lower()
    if not expected:
        return
    digest = hashlib.sha256()
    with open(filepath, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    if not hmac.compare_digest(actual, expected):
        raise ValueError(
            f"SHA-256 verification failed for {os.path.basename(filepath)}: "
            f"expected {expected}, got {actual}"
        )


def get_severity(label: str) -> str:
    label = (label or "").lower()
    if label in WEAPON_CLASSES:
        return "CRITICAL"
    if label in ("intruder", "criminal", "banned"):
        return "CRITICAL" if label in ("criminal", "banned") else "HIGH"
    if label == PERSON_CLASS:
        return "MEDIUM"
    if label == "motion":
        return "LOW"
    return "LOW"
