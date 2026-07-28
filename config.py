# ============================================================
#   AI SMART SURVEILLANCE SYSTEM
#   config.py - central configuration
# ============================================================

import os
import secrets


def _load_dotenv(path):
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        pass


_load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))


def _env(name, default=""):
    value = os.getenv(name)
    return default if value is None else value.strip()


def _env_bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name, default):
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_float(name, default):
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _env_path(name, default):
    value = os.getenv(name)
    if not value:
        return default
    return os.path.abspath(os.path.expanduser(value.strip()))


def _camera_source(value):
    if value is None or str(value).strip() == "":
        return 1
    value = str(value).strip()
    try:
        return int(value)
    except ValueError:
        return value


# Project paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = _env_path("DATA_DIR", os.path.join(BASE_DIR, "data"))
DB_PATH = _env_path("DB_PATH", os.path.join(DATA_DIR, "surveillance.db"))
FOOTAGE_DIR = _env_path("FOOTAGE_DIR", os.path.join(DATA_DIR, "footage"))
FACES_DIR = _env_path("FACES_DIR", os.path.join(DATA_DIR, "known_faces"))
PLATES_LOG = _env_path("PLATES_LOG", os.path.join(DATA_DIR, "plates.log"))
ALARM_SOUND = _env_path("ALARM_SOUND", os.path.join(BASE_DIR, "assets", "alarm.wav"))

YOLO_MODEL = _env("YOLO_MODEL", "yolov8s.pt")
YOLO_MODEL_PATH = YOLO_MODEL if os.path.isabs(YOLO_MODEL) else os.path.join(BASE_DIR, YOLO_MODEL)
WEAPONS_MODEL = _env_path("WEAPONS_MODEL", os.path.join(BASE_DIR, "weapons.pt"))


# Camera settings
CAMERAS = [
    {
        "id": _camera_source(os.getenv("CAMERA_SOURCE", os.getenv("CAMERA_ID", "1"))),
        "name": _env("CAMERA_NAME", "CAM-01 Main Entrance"),
        "type": _env("CAMERA_TYPE", "webcam"),
    }
]

FRAME_WIDTH = _env_int("FRAME_WIDTH", 1280)
FRAME_HEIGHT = _env_int("FRAME_HEIGHT", 720)
TARGET_FPS = _env_int("TARGET_FPS", 30)
STREAM_JPEG_QUALITY = _env_int("STREAM_JPEG_QUALITY", 68)
STREAM_FRAME_DELAY_SEC = 1 / max(TARGET_FPS, 1)
CAMERA_RECONNECT_DELAY = _env_float("CAMERA_RECONNECT_DELAY", 1.5)
CAMERA_BACKENDS = tuple(
    item.strip().upper()
    for item in _env("CAMERA_BACKENDS", "MSMF,ANY").split(",")
    if item.strip()
)
CAMERA_FOURCC = _env("CAMERA_FOURCC", "MJPG")
AUTO_CAMERA_FALLBACK = _env_bool("AUTO_CAMERA_FALLBACK", True)
CAMERA_FALLBACK_IDS = tuple(
    int(item.strip())
    for item in _env("CAMERA_FALLBACK_IDS", "0,1,2,3").split(",")
    if item.strip().isdigit()
)


# AI detection settings
CONFIDENCE_THRESHOLD = _env_float("CONFIDENCE_THRESHOLD", 0.50)
FACE_TOLERANCE = _env_float("FACE_TOLERANCE", 0.58)
FACE_DISTANCE_MARGIN = _env_float("FACE_DISTANCE_MARGIN", 0.03)
FACE_DETECTION_SCALE = _env_float("FACE_DETECTION_SCALE", 0.5)
FACE_DETECTION_MODEL = _env("FACE_DETECTION_MODEL", "hog")
FACE_DETECTION_UPSAMPLE = _env_int("FACE_DETECTION_UPSAMPLE", 1)
FACE_ENROLL_UPSAMPLE = _env_int("FACE_ENROLL_UPSAMPLE", 1)
FACE_ENCODING_JITTERS = _env_int("FACE_ENCODING_JITTERS", 1)
FACE_DUPLICATE_DISTANCE = _env_float("FACE_DUPLICATE_DISTANCE", 0.28)
FACE_INCLUDE_LOOSE_FILES = _env_bool("FACE_INCLUDE_LOOSE_FILES", True)
FACE_RELOAD_INTERVAL_SEC = _env_int("FACE_RELOAD_INTERVAL_SEC", 5)
FACE_RECOGNITION_INTERVAL = _env_int("FACE_RECOGNITION_INTERVAL", 3)
ALERT_COOLDOWN_SEC = _env_int("ALERT_COOLDOWN_SEC", 8)
MOTION_AREA_THRESHOLD = _env_int("MOTION_AREA_THRESHOLD", 4000)
MOTION_CHECK_INTERVAL = _env_int("MOTION_CHECK_INTERVAL", 3)
AI_SUBMIT_INTERVAL = _env_int("AI_SUBMIT_INTERVAL", 1)
AI_TARGET_FPS = _env_int("AI_TARGET_FPS", 10)
AI_IMGSZ = _env_int("AI_IMGSZ", 960)
AI_IOU = _env_float("AI_IOU", 0.45)
AI_MAX_DETECTIONS = _env_int("AI_MAX_DETECTIONS", 80)
PERSON_DETECTION_CONF = _env_float("PERSON_DETECTION_CONF", 0.18)
GENERAL_OBJECT_CONF = _env_float("GENERAL_OBJECT_CONF", 0.30)

WEAPON_CLASSES = [
    "knife", "gun", "pistol", "rifle", "scissors", "baseball bat", "fire"
]
PERSON_CLASS = "person"

COMMON_OBJECT_CLASSES = {
    "person", "bicycle", "car", "motorcycle", "bus", "truck",
    "backpack", "handbag", "suitcase", "bottle", "cell phone", "laptop",
    "chair", "couch", "bed", "dining table", "tv", "remote", "keyboard",
    "mouse", "microwave", "oven", "toaster", "sink", "refrigerator",
    "book", "clock", "umbrella", "fire hydrant"
}


# Night vision
NIGHT_MODE_AUTO = _env_bool("NIGHT_MODE_AUTO", True)
NIGHT_BRIGHTNESS_THRESH = _env_int("NIGHT_BRIGHTNESS_THRESH", 60)


# Recording
RECORD_ON_DETECTION = _env_bool("RECORD_ON_DETECTION", True)
CONTINUOUS_RECORDING = _env_bool("CONTINUOUS_RECORDING", True)
RECORD_SEGMENT_SECONDS = _env_int("RECORD_SEGMENT_SECONDS", 120)
RECORD_SECONDS_BEFORE = _env_int("RECORD_SECONDS_BEFORE", 3)
RECORD_SECONDS_AFTER = _env_int("RECORD_SECONDS_AFTER", 5)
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


# Email alerts. Keep disabled unless real credentials are supplied through env vars.
EMAIL_ENABLED = _env_bool("EMAIL_ENABLED", False)
EMAIL_SENDER = _env("EMAIL_SENDER", "")
EMAIL_PASSWORD = _env("EMAIL_PASSWORD", "")
EMAIL_RECEIVER = _env("EMAIL_RECEIVER", "")
EMAIL_SMTP_HOST = _env("EMAIL_SMTP_HOST", "smtp.gmail.com")
EMAIL_SMTP_PORT = _env_int("EMAIL_SMTP_PORT", 587)


# Sound alarm
ALARM_ENABLED = _env_bool("ALARM_ENABLED", True)
ALARM_DURATION_SEC = _env_int("ALARM_DURATION_SEC", 3)


# Flask/dashboard server
FLASK_HOST = _env("FLASK_HOST", "127.0.0.1")
FLASK_PORT = _env_int("FLASK_PORT", 5000)
FLASK_DEBUG = _env_bool("FLASK_DEBUG", False)
AUTH_REQUIRED = _env_bool("AUTH_REQUIRED", True)
ADMIN_ID = _env("ADMIN_ID", "Admin")
ADMIN_PASSWORD_IS_GENERATED = not bool(os.getenv("ADMIN_PASSWORD"))
ADMIN_PASSWORD = _env("ADMIN_PASSWORD", "") or secrets.token_urlsafe(12)
SECRET_KEY = _env("SECRET_KEY", "") or os.urandom(32).hex()
SESSION_COOKIE_NAME = _env("SESSION_COOKIE_NAME", "sentinel_ai_session")


# MJPEG stream server
STREAM_HOST = _env("STREAM_HOST", "127.0.0.1")
STREAM_PORT = _env_int("STREAM_PORT", 8080)
STREAM_PUBLIC_URL = _env("STREAM_PUBLIC_URL", f"http://127.0.0.1:{STREAM_PORT}")
DASHBOARD_PUBLIC_URL = _env("DASHBOARD_PUBLIC_URL", f"http://127.0.0.1:{FLASK_PORT}")


# Database/API limits
MAX_ALERTS_IN_DB = _env_int("MAX_ALERTS_IN_DB", 10000)
DB_TIMEOUT_SEC = _env_int("DB_TIMEOUT_SEC", 30)
MAX_API_LIMIT = _env_int("MAX_API_LIMIT", 500)


def get_severity(label: str) -> str:
    label = (label or "").lower()
    if label in WEAPON_CLASSES:
        return "CRITICAL"
    if label == "intruder":
        return "HIGH"
    if label == PERSON_CLASS:
        return "MEDIUM"
    if label == "motion":
        return "LOW"
    return "LOW"
