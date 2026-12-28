"""
============================================================
  SENTINEL AI — ENGINE v5 (Phase 1 Security Hardened)
  - Lazy model initialization (no import-time side effects)
  - Fail-closed biometrics (disabled by default, no loose-file auto-enrollment)
  - Verified TLS for SMTP alerts & CRLF header sanitization
  - Authenticated internal stream server with camera allowlist & security headers
============================================================
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import hmac
import logging
import os
import re
import smtplib
import sqlite3
import ssl
import threading
import time
import urllib.parse

import cv2
from flask import Flask, Response, jsonify, render_template_string, request
import numpy as np

try:
    import winsound
except ImportError:
    winsound = None

try:
    from ultralytics import YOLO
except ImportError:
    YOLO = None

try:
    import face_recognition
except ImportError:
    face_recognition = None

import config
import database as db

logger = logging.getLogger("sentinel.engine")
if not logger.handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

# ── MODEL STATE (LAZY INITIALIZATION) ────────────────────────
primary_model = None
weapons_model = None
USE_WEAPONS_MODEL = False
_model_lock = threading.Lock()


def initialize_models() -> None:
    """Load and warm up YOLO models on explicit engine startup."""
    global primary_model, weapons_model, USE_WEAPONS_MODEL

    config.validate_security_config()
    db.init_db()
    os.makedirs(config.FOOTAGE_DIR, exist_ok=True)
    os.makedirs(config.FACES_DIR, exist_ok=True)

    if YOLO is None:
        raise RuntimeError(
            "ultralytics is not installed in the active environment. "
            "Install requirements.txt to run live AI detection."
        )

    if os.path.exists(config.YOLO_MODEL_PATH):
        config.verify_file_sha256(config.YOLO_MODEL_PATH, config.YOLO_MODEL_SHA256)

    logger.info("Loading YOLO primary model: %s", os.path.basename(config.YOLO_MODEL_PATH))
    primary_model = YOLO(config.YOLO_MODEL_PATH)
    if config.YOLO_MODEL_SHA256 and os.path.exists(config.YOLO_MODEL_PATH):
        config.verify_file_sha256(config.YOLO_MODEL_PATH, config.YOLO_MODEL_SHA256)
    try:
        primary_model.fuse()
    except Exception as exc:
        logger.debug("Primary model fuse skipped: %s", exc)

    if os.path.exists(config.WEAPONS_MODEL):
        try:
            config.verify_file_sha256(config.WEAPONS_MODEL, config.WEAPONS_MODEL_SHA256)
            weapons_model = YOLO(config.WEAPONS_MODEL)
            try:
                weapons_model.fuse()
            except Exception as exc:
                logger.debug("Weapons model fuse skipped: %s", exc)
            USE_WEAPONS_MODEL = True
            logger.info("Custom weapons model loaded.")
        except Exception as exc:
            logger.warning("Weapons model unavailable (%s); falling back to primary model.", exc)
            weapons_model = None
            USE_WEAPONS_MODEL = False
    else:
        weapons_model = None
        USE_WEAPONS_MODEL = False

    primary_model(np.zeros((480, 640, 3), dtype=np.uint8), verbose=False)
    logger.info("AI models ready.")


# ── DETECTION CONFIG ─────────────────────────────────────────
PRIMARY_THREATS = {
    "gun": ("CRITICAL", (0, 0, 255), True),
    "pistol": ("CRITICAL", (0, 0, 255), True),
    "rifle": ("CRITICAL", (0, 0, 255), True),
    "knife": ("CRITICAL", (0, 0, 255), True),
    "scissors": ("CRITICAL", (0, 0, 200), True),
    "baseball bat": ("HIGH", (0, 60, 255), True),
    "fire": ("HIGH", (0, 80, 255), True),
    "bottle": ("MEDIUM", (0, 150, 255), False),
    "backpack": ("LOW", (0, 180, 180), False),
    "handbag": ("LOW", (0, 180, 180), False),
}
WEAPON_LABELS = {
    "gun": ("CRITICAL", (0, 0, 255), True),
    "pistol": ("CRITICAL", (0, 0, 255), True),
    "rifle": ("CRITICAL", (0, 0, 255), True),
    "knife": ("CRITICAL", (0, 0, 220), True),
    "grenade": ("CRITICAL", (0, 0, 200), True),
    "fire": ("HIGH", (0, 80, 255), True),
    "smoke": ("HIGH", (0, 100, 220), False),
}

PERSON_CLASS = config.PERSON_CLASS
COMMON_OBJECTS = set(getattr(config, "COMMON_OBJECT_CLASSES", set()))
PRIMARY_WATCH = set(PRIMARY_THREATS) | COMMON_OBJECTS | {PERSON_CLASS}

PERSON_CONF = getattr(config, "PERSON_DETECTION_CONF", 0.25)
THREAT_CONF = 0.25
WEAPON_CONF = 0.30
GENERAL_CONF = getattr(config, "GENERAL_OBJECT_CONF", 0.35)

# ── KNOWN FACES (FAIL-CLOSED & GOVERNANCE-GATED) ─────────────
known_enc: list = []
known_names: list[str] = []
known_levels: list[str] = []
faces_lock = threading.Lock()
_faces_stamp: tuple = ()
_faces_last_check = 0.0
_FACE_EXTS = (".jpg", ".jpeg", ".png")
WATCHLIST_LEVELS = {"criminal", "banned", "suspicious"}
_SAFE_FILE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _safe_stem(value: str, fallback: str = "cam") -> str:
    cleaned = _SAFE_FILE_RE.sub("_", (value or "").strip()).strip("_")
    return cleaned[:64] or fallback


def _resolve_face_image(image_path: str = "") -> str | None:
    """Resolve a registered face image strictly within config.FACES_DIR."""
    if not image_path:
        return None
    real_base = os.path.realpath(config.FACES_DIR)
    candidate = image_path if os.path.isabs(image_path) else os.path.join(real_base, image_path)
    if os.path.islink(candidate):
        return None
    real_target = os.path.realpath(candidate)
    try:
        common = os.path.commonpath([real_base, real_target])
    except ValueError:
        return None
    if common != real_base or real_target == real_base:
        return None
    if os.path.splitext(real_target)[1].lower() not in _FACE_EXTS:
        return None
    if os.path.isfile(real_target):
        return real_target
    return None


def _registered_face_sources() -> list[tuple[str, str, str, str]]:
    """
    Read registered faces from SQLite, propagating DB errors (fail-closed)
    and sorting highest-risk access levels first so an authorized duplicate
    can never suppress a criminal/banned/suspicious record.
    """
    rows = db.get_known_faces()
    priority_map = getattr(
        config,
        "FACE_RISK_PRIORITY",
        {"criminal": 5, "banned": 4, "suspicious": 3, "watchlist": 2, "authorized": 1},
    )

    def _sort_key(row: dict) -> tuple[int, str, int]:
        level = (row.get("access_level") or "").strip().lower()
        return (
            priority_map.get(level, 0),
            row.get("added_on") or "",
            int(row.get("id") or 0),
        )

    sources: list[tuple[str, str, str, str]] = []
    for row in sorted(rows, key=_sort_key, reverse=True):
        name = (row.get("name") or "").strip()
        level = (row.get("access_level") or "").strip().lower()
        if not name or level not in config.FACE_ACCESS_LEVELS:
            logger.warning("Skipping face record with missing name or invalid access_level.")
            continue
        path = _resolve_face_image(row.get("image_path") or "")
        if path:
            sources.append((name, path, "registry", level))
        else:
            logger.warning("Missing or invalid image for registered face id=%s", row.get("id"))
    return sources


def _face_sources() -> list[tuple[str, str, str, str]]:
    """Return ONLY database-registered face sources. Loose files are never auto-enrolled."""
    return _registered_face_sources()


def _face_files_signature() -> tuple:
    files = []
    for name, path, source, level in _face_sources():
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
        files.append((name, path, source, level, mtime))
    return tuple(files)


def _largest_face_location(locations):
    return max(
        locations,
        key=lambda loc: max(0, loc[2] - loc[0]) * max(0, loc[1] - loc[3]),
    )


def load_faces() -> None:
    """Load registered face encodings only when BIOMETRICS_ENABLED is True."""
    global known_enc, known_names, known_levels, _faces_stamp, _faces_last_check

    if not config.BIOMETRICS_ENABLED or face_recognition is None:
        with faces_lock:
            known_enc = []
            known_names = []
            known_levels = []
            _faces_stamp = ()
            _faces_last_check = time.time()
        return

    signature = _face_files_signature()
    encodings = []
    names: list[str] = []
    levels: list[str] = []

    for name, path, _source, level, _ in signature:
        try:
            img = face_recognition.load_image_file(path)
            locs = face_recognition.face_locations(
                img,
                number_of_times_to_upsample=getattr(config, "FACE_ENROLL_UPSAMPLE", 1),
                model=getattr(config, "FACE_DETECTION_MODEL", "hog"),
            )
            if not locs:
                logger.warning("No face detected in enrollment image for %s", name)
                continue
            loc = _largest_face_location(locs)
            encs = face_recognition.face_encodings(
                img,
                [loc],
                num_jitters=getattr(config, "FACE_ENCODING_JITTERS", 1),
            )
            if encs:
                enc = encs[0]
                if encodings:
                    dists = face_recognition.face_distance(encodings, enc)
                    duplicate = False
                    for idx, dist in enumerate(dists):
                        if names[idx].casefold() == name.casefold():
                            continue
                        if float(dist) <= getattr(config, "FACE_DUPLICATE_DISTANCE", 0.28):
                            duplicate = True
                            logger.warning(
                                "Skipped lower-priority duplicate face %s matching %s (dist=%.3f)",
                                name,
                                names[idx],
                                float(dist),
                            )
                            break
                    if duplicate:
                        continue
                encodings.append(enc)
                names.append(name)
                levels.append(level)
        except Exception as exc:
            logger.error("Failed encoding face %s: %s", name, exc)

    with faces_lock:
        known_enc = encodings
        known_names = names
        known_levels = levels
        _faces_stamp = signature
        _faces_last_check = time.time()
    logger.info("Loaded %d registered face(s).", len(names))


def refresh_faces_if_needed(force: bool = False) -> None:
    """Refresh face cache while preserving last known-good state on DB errors."""
    global _faces_last_check
    if not config.BIOMETRICS_ENABLED or face_recognition is None:
        return
    now = time.time()
    if not force and now - _faces_last_check < config.FACE_RELOAD_INTERVAL_SEC:
        return
    try:
        signature = _face_files_signature()
        if force or signature != _faces_stamp:
            load_faces()
        else:
            _faces_last_check = now
    except Exception as exc:
        logger.error("Face reload failed; retaining previous known-good cache: %s", exc)


# ── SHARED STATE ─────────────────────────────────────────────
latest_frames: dict[str, bytes] = {}
frame_lock = threading.Lock()

_banner_lock = threading.Lock()
_banners: dict[str, dict] = {}


def show_banner(
    text: str,
    sub: str = "",
    color: tuple[int, int, int] = (0, 0, 255),
    secs: int = 6,
    cam_name: str = "default",
) -> None:
    with _banner_lock:
        _banners[cam_name] = {
            "text": text,
            "sub": sub,
            "color": color,
            "until": time.time() + secs,
        }


_cd_lock = threading.Lock()
_cd: dict[str, float] = {}


def cooled(key: str, secs: int | None = None) -> bool:
    interval = secs or config.ALERT_COOLDOWN_SEC
    now = time.time()
    with _cd_lock:
        if len(_cd) > 2000:
            cutoff = now - max(interval * 2, 60)
            for k in [k for k, ts in _cd.items() if ts < cutoff]:
                _cd.pop(k, None)
        if now - _cd.get(key, 0.0) < interval:
            return False
        _cd[key] = now
        return True


# ── ALARM ────────────────────────────────────────────────────
def alarm(critical: bool = False) -> None:
    if not config.ALARM_ENABLED:
        return
    if winsound is None:
        logger.info("Audio alarm skipped: winsound unavailable on this platform.")
        return

    def _beep() -> None:
        if critical:
            for _ in range(6):
                winsound.Beep(1900, 150)
                time.sleep(0.03)
                winsound.Beep(700, 150)
                time.sleep(0.03)
        else:
            for _ in range(3):
                winsound.Beep(1100, 300)
                time.sleep(0.1)

    threading.Thread(target=_beep, daemon=True).start()


# ── EMAIL (VERIFIED TLS + HEADER SANITIZATION) ───────────────
def _sanitize_header_value(value: str) -> str:
    return re.sub(r"[\r\n]+", " ", str(value or "")).strip()[:200]


def _send_email_sync(subject: str, body: str, snap=None) -> bool:
    if not config.EMAIL_ENABLED:
        return False
    if not (config.EMAIL_SENDER and config.EMAIL_PASSWORD and config.EMAIL_RECEIVER):
        return False
    if "your_" in config.EMAIL_SENDER or "your_" in config.EMAIL_PASSWORD:
        return False

    clean_sender = _sanitize_header_value(config.EMAIL_SENDER)
    clean_receiver = _sanitize_header_value(config.EMAIL_RECEIVER)
    clean_subject = _sanitize_header_value(subject)

    msg = MIMEMultipart()
    msg["From"] = clean_sender
    msg["To"] = clean_receiver
    msg["Subject"] = f"[SENTINEL AI] {clean_subject}"
    msg.attach(MIMEText(str(body or "")))

    if snap is not None and getattr(config, "EMAIL_ATTACH_SNAPSHOT", False):
        ok, buf = cv2.imencode(".jpg", snap)
        if ok:
            msg.attach(MIMEImage(buf.tobytes(), name="alert_snapshot.jpg"))

    tls_context = ssl.create_default_context()
    timeout = getattr(config, "EMAIL_SMTP_TIMEOUT_SEC", 15)
    with smtplib.SMTP(config.EMAIL_SMTP_HOST, config.EMAIL_SMTP_PORT, timeout=timeout) as smtp:
        smtp.starttls(context=tls_context)
        smtp.login(clean_sender, config.EMAIL_PASSWORD)
        smtp.send_message(msg)
    return True


def email_alert(subject: str, body: str, snap=None) -> None:
    if not config.EMAIL_ENABLED:
        return

    def _worker() -> None:
        try:
            _send_email_sync(subject, body, snap)
            logger.info("Sent email alert: %s", _sanitize_header_value(subject))
        except Exception as exc:
            logger.error("Email alert failed: %s", exc)

    threading.Thread(target=_worker, daemon=True).start()


# ── NIGHT VISION ─────────────────────────────────────────────
def night_enhance(frame):
    if not config.NIGHT_MODE_AUTO:
        return frame, False
    if np.mean(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)) >= config.NIGHT_BRIGHTNESS_THRESH:
        return frame, False
    l_ch, a_ch, b_ch = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2LAB))
    l_ch = cv2.createCLAHE(3.0, (8, 8)).apply(l_ch)
    return cv2.cvtColor(cv2.merge((l_ch, a_ch, b_ch)), cv2.COLOR_LAB2BGR), True


# ── MOTION ───────────────────────────────────────────────────
class Motion:
    def __init__(self) -> None:
        self.prev = None

    def check(self, frame) -> bool:
        gray = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (15, 15), 0)
        if self.prev is None:
            self.prev = gray
            return False
        diff = cv2.absdiff(self.prev, gray)
        self.prev = gray
        return (
            cv2.countNonZero(cv2.threshold(diff, 25, 255, cv2.THRESH_BINARY)[1])
            > config.MOTION_AREA_THRESHOLD
        )


# ── RECORDER ─────────────────────────────────────────────────
def _video_writer_apis() -> list[int]:
    apis = [
        getattr(cv2, "CAP_MSMF", 0),
        getattr(cv2, "CAP_FFMPEG", 0),
        getattr(cv2, "CAP_ANY", 0),
    ]
    return list(dict.fromkeys(apis))


def _recording_codecs() -> list[tuple[str, str]]:
    seen = set()
    codecs = []
    first = (
        getattr(config, "VIDEO_CODEC", "avc1"),
        getattr(config, "VIDEO_EXT", ".mp4"),
    )
    for codec, ext in [first] + list(getattr(config, "VIDEO_CODEC_FALLBACKS", [])):
        key = (codec, ext)
        if len(codec) == 4 and key not in seen:
            codecs.append(key)
            seen.add(key)
    return codecs


class Recorder:
    def __init__(self, cam: str) -> None:
        self.cam = cam
        self.safe_cam = _safe_stem(cam, "cam")
        self.w = None
        self.path: str | None = None
        self.filename: str | None = None
        self.stop_at = 0.0
        self.segment_end_at = 0.0
        self.frame_size: tuple[int, int] | None = None
        self.codec: str | None = None
        self.started_at: str | None = None
        self.trigger = "auto"
        self.continuous = bool(getattr(config, "CONTINUOUS_RECORDING", False))
        self.segment_seconds = max(10, int(getattr(config, "RECORD_SEGMENT_SECONDS", 120) or 120))
        self.fps = max(1, int(getattr(config, "TARGET_FPS", 20) or 20))
        self.prebuffer: deque = deque(
            maxlen=(
                max(1, int(self.fps * getattr(config, "RECORD_SECONDS_BEFORE", 0)))
                if (not self.continuous and config.RECORD_ON_DETECTION)
                else 1
            )
        )
        self._lk = threading.Lock()

    def _open_writer(self, frame, tag: str, include_prebuffer: bool = True):
        h, w = frame.shape[:2]
        w -= w % 2
        h -= h % 2
        if w <= 0 or h <= 0:
            return None

        safe_tag = _safe_stem(tag, "auto")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
        real_base = os.path.realpath(config.FOOTAGE_DIR)
        os.makedirs(real_base, exist_ok=True)

        for codec, ext in _recording_codecs():
            filename = f"{self.safe_cam}_{safe_tag}_{ts}{ext}"
            path = os.path.realpath(os.path.join(real_base, filename))
            if os.path.commonpath([real_base, path]) != real_base:
                continue
            fourcc = cv2.VideoWriter_fourcc(*codec)
            for api in _video_writer_apis():
                try:
                    writer = cv2.VideoWriter(path, api, fourcc, self.fps, (w, h))
                except TypeError:
                    writer = cv2.VideoWriter(path, fourcc, self.fps, (w, h))
                if writer and writer.isOpened():
                    self.path = path
                    self.filename = filename
                    self.frame_size = (w, h)
                    self.codec = codec
                    if include_prebuffer:
                        for buffered in self.prebuffer:
                            writer.write(buffered[:h, :w])
                    logger.info("Recording with %s -> %s", codec, filename)
                    return writer
                if writer:
                    writer.release()
            if os.path.exists(path) and os.path.getsize(path) == 0:
                try:
                    os.remove(path)
                except OSError:
                    pass

        logger.error("No compatible VideoWriter codec available.")
        return None

    def _close_writer_locked(self) -> None:
        if not self.w:
            return
        writer = self.w
        self.w = None
        path = self.path
        filename = self.filename
        trigger = self.trigger
        started_at = self.started_at or ""
        codec = self.codec
        try:
            writer.release()
            sz = int(os.path.getsize(path) / 1024) if path and os.path.exists(path) else 0
            try:
                db.index_footage(
                    self.cam,
                    filename or os.path.basename(path or ""),
                    trigger,
                    started_at,
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    sz,
                )
            except sqlite3.Error as exc:
                logger.error("Failed to index recording %s in database: %s", filename, exc)
            else:
                logger.info("Saved recording %s (%d KB, %s)", filename, sz, codec)
        finally:
            self.path = None
            self.filename = None
            self.frame_size = None
            self.codec = None
            self.started_at = None
            self.trigger = "auto"
            self.stop_at = 0.0
            self.segment_end_at = 0.0

    def _start_writer_locked(
        self, frame, tag: str, duration: int, include_prebuffer: bool = True
    ) -> bool:
        self.w = self._open_writer(frame, tag, include_prebuffer=include_prebuffer)
        if not self.w:
            self.path = None
            self.filename = None
            self.frame_size = None
            self.codec = None
            self.segment_end_at = 0.0
            return False
        self.started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.trigger = tag or "auto"
        self.stop_at = time.time() + duration if (duration and not self.continuous) else 0.0
        self.segment_end_at = time.time() + self.segment_seconds if self.continuous else 0.0
        return True

    def ensure_continuous(self, frame) -> None:
        with self._lk:
            if self.w:
                return
            self._start_writer_locked(
                frame, "continuous", self.segment_seconds, include_prebuffer=False
            )

    def start(self, frame, tag: str) -> None:
        if not (self.continuous or config.RECORD_ON_DETECTION):
            return
        with self._lk:
            if self.w:
                if tag and tag != "continuous" and self.trigger in ("auto", "continuous"):
                    self.trigger = tag
                if not self.continuous:
                    self.stop_at = time.time() + config.RECORD_SECONDS_AFTER
                return
            self._start_writer_locked(
                frame,
                tag,
                config.RECORD_SECONDS_AFTER,
                include_prebuffer=True,
            )

    def write(self, frame) -> None:
        with self._lk:
            if self.frame_size:
                w, h = self.frame_size
                rec_frame = (
                    cv2.resize(frame, (w, h))
                    if (frame.shape[1], frame.shape[0]) != (w, h)
                    else frame
                )
            else:
                h, w = frame.shape[:2]
                rec_frame = frame[: h - h % 2, : w - w % 2]
            if not self.continuous and config.RECORD_ON_DETECTION:
                self.prebuffer.append(rec_frame.copy())
            if not self.w:
                return
            self.w.write(rec_frame)
            now = time.time()
            should_rotate = (
                self.continuous and self.segment_end_at > 0 and now >= self.segment_end_at
            )
            should_stop = (
                (not self.continuous) and self.stop_at > 0 and now >= self.stop_at
            )
            if should_rotate:
                self._close_writer_locked()
                self._start_writer_locked(
                    frame, "continuous", self.segment_seconds, include_prebuffer=False
                )
            elif should_stop:
                self._close_writer_locked()

    def close(self) -> None:
        with self._lk:
            self._close_writer_locked()


# ── COMPACT BANNER & HUD ─────────────────────────────────────
def draw_banner(frame, cam_name: str = "default"):
    with _banner_lock:
        banner = dict(_banners.get(cam_name, {}))
    if not banner or time.time() > banner.get("until", 0.0):
        return frame
    _h, w = frame.shape[:2]
    col = banner["color"]
    bw, bh = 295, 58
    bx, by = w - bw - 10, 44

    ov = frame.copy()
    cv2.rectangle(ov, (bx, by), (bx + bw, by + bh), col, -1)
    cv2.addWeighted(ov, 0.78, frame, 0.22, 0, frame)

    thickness = 2 if int(time.time() * 2.5) % 2 == 0 else 1
    cv2.rectangle(frame, (bx, by), (bx + bw, by + bh), (255, 255, 255), thickness)
    cv2.putText(
        frame,
        banner["text"],
        (bx + 10, by + 22),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.62,
        (255, 255, 255),
        2,
    )
    if banner.get("sub"):
        cv2.putText(
            frame,
            banner["sub"],
            (bx + 10, by + 44),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.47,
            (220, 220, 220),
            1,
        )
    return frame


def draw_hud(
    frame,
    cam: str,
    fps: float,
    night: bool,
    motion: bool,
    person_count: int,
    threat_active: bool,
):
    h, w = frame.shape[:2]
    bar = (20, 0, 0) if threat_active else (0, 0, 0)
    cv2.rectangle(frame, (0, 0), (w, 38), bar, -1)
    col = (0, 0, 255) if threat_active else (0, 210, 255)
    cv2.putText(frame, "SENTINEL AI", (8, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.72, col, 2)
    tags = []
    if threat_active:
        tags.append("THREAT")
    if night:
        tags.append("NIGHT")
    if motion:
        tags.append("MOTION")
    if person_count:
        tags.append(f"PPL:{person_count}")
    if tags:
        cv2.putText(
            frame,
            " | ".join(tags),
            (160, 26),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.48,
            (0, 0, 255) if threat_active else (0, 120, 255),
            1,
        )
    cv2.putText(
        frame,
        f"{fps:.0f}FPS  {datetime.now().strftime('%H:%M:%S')}",
        (w - 160, 26),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        (140, 140, 140),
        1,
    )
    cv2.rectangle(frame, (0, h - 22), (w, h), (0, 0, 0), -1)
    cv2.putText(frame, cam, (8, h - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (60, 100, 140), 1)
    return frame


# ── AI WORKER THREAD ─────────────────────────────────────────
class AIWorker:
    def __init__(self, cam_name: str) -> None:
        self.cam_name = cam_name
        self._frame_in = None
        self._lock = threading.Lock()
        self.det_cache: list = []
        self.face_cache: list = []
        self.running = True
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def submit(self, frame) -> bool:
        with self._lock:
            if self._frame_in is not None:
                return False
            self._frame_in = frame.copy()
            return True

    def get(self):
        with self._lock:
            return list(self.det_cache), list(self.face_cache)

    def _run_yolo(self, frame):
        if primary_model is None:
            return []
        detections = []
        with _model_lock:
            results = primary_model(
                frame,
                verbose=False,
                imgsz=config.AI_IMGSZ,
                conf=min(PERSON_CONF, THREAT_CONF, GENERAL_CONF),
                iou=getattr(config, "AI_IOU", 0.45),
                max_det=getattr(config, "AI_MAX_DETECTIONS", 80),
            )[0]

        for box in (results.boxes or []):
            conf = float(box.conf[0])
            label = primary_model.names[int(box.cls[0])].lower()
            if label not in PRIMARY_WATCH:
                continue
            x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
            is_known = label in PRIMARY_THREATS
            is_threat = is_known and PRIMARY_THREATS[label][2]
            min_conf = (
                THREAT_CONF
                if is_threat
                else (PERSON_CONF if label == PERSON_CLASS else GENERAL_CONF)
            )
            if conf < min_conf:
                continue

            if is_known:
                color = PRIMARY_THREATS[label][1]
                sev = PRIMARY_THREATS[label][0]
            elif label == PERSON_CLASS:
                sev = config.get_severity(label)
                box_h = y2 - y1
                if box_h < 80:
                    color = (0, 140, 255)
                elif box_h < 160:
                    color = (0, 200, 255)
                else:
                    color = (0, 255, 200)
            else:
                color = (255, 180, 60)
                sev = config.get_severity(label)

            detections.append((x1, y1, x2, y2, label, conf, color, is_threat, sev))

        if USE_WEAPONS_MODEL and weapons_model is not None:
            with _model_lock:
                w_results = weapons_model(frame, verbose=False, conf=WEAPON_CONF)[0]
            for box in (w_results.boxes or []):
                conf = float(box.conf[0])
                label = weapons_model.names[int(box.cls[0])].lower()
                if label not in WEAPON_LABELS:
                    continue
                x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
                sev, color, is_threat = WEAPON_LABELS[label]
                detections.append((x1, y1, x2, y2, label, conf, color, is_threat, sev))

        return detections

    def _run_faces(self, frame):
        if not config.BIOMETRICS_ENABLED or face_recognition is None:
            return []
        refresh_faces_if_needed()
        with faces_lock:
            enc_list = list(known_enc)
            name_list = list(known_names)
            level_list = list(known_levels)

        scale = max(0.1, min(1.0, float(getattr(config, "FACE_DETECTION_SCALE", 0.5) or 0.5)))
        work = cv2.resize(frame, (0, 0), fx=scale, fy=scale) if scale != 1.0 else frame
        rgb = cv2.cvtColor(work, cv2.COLOR_BGR2RGB)
        locs = face_recognition.face_locations(
            rgb,
            number_of_times_to_upsample=getattr(config, "FACE_DETECTION_UPSAMPLE", 1),
            model=getattr(config, "FACE_DETECTION_MODEL", "hog"),
        )
        encs = face_recognition.face_encodings(
            rgb, locs, num_jitters=getattr(config, "FACE_ENCODING_JITTERS", 1)
        )
        inv_scale = 1.0 / scale
        results = []
        for enc, loc in zip(encs, locs, strict=False):
            top, right, bottom, left = [int(v * inv_scale) for v in loc]
            name = "UNKNOWN"
            level = "unknown"
            col = (0, 0, 255)
            if enc_list:
                dists = face_recognition.face_distance(enc_list, enc)
                best = int(np.argmin(dists))
                best_dist = float(dists[best])
                best_name = name_list[best]
                other_dists = [
                    float(dist)
                    for dist, candidate_name in zip(dists, name_list, strict=False)
                    if candidate_name.casefold() != best_name.casefold()
                ]
                margin_ok = not other_dists or (
                    min(other_dists) - best_dist
                ) >= config.FACE_DISTANCE_MARGIN
                if best_dist <= config.FACE_TOLERANCE and margin_ok:
                    name = best_name
                    level = level_list[best] if best < len(level_list) else "watchlist"
                    if level in WATCHLIST_LEVELS:
                        col = (0, 0, 255)
                    elif level == "watchlist":
                        col = (0, 180, 255)
                    else:
                        col = (0, 255, 80)
            results.append((top, right, bottom, left, name, col, level))
        return results

    def _loop(self) -> None:
        face_tick = 0
        while self.running:
            with self._lock:
                frame = self._frame_in
                self._frame_in = None
            if frame is None:
                time.sleep(0.01)
                continue

            try:
                dets = self._run_yolo(frame)
            except Exception as exc:
                logger.error("YOLO error on %s: %s", self.cam_name, exc)
                time.sleep(0.1)
                continue

            for (_x1, _y1, _x2, _y2, label, conf, color, is_threat, sev) in dets:
                if not cooled(f"y_{label}_{self.cam_name}"):
                    continue
                try:
                    db.insert_alert(self.cam_name, label, conf * 100, "detection", sev)
                except sqlite3.Error as exc:
                    logger.error("Failed to record detection alert: %s", exc)
                if is_threat:
                    ts_str = datetime.now().strftime("%H:%M:%S")
                    show_banner(
                        f"ALERT: {label.upper()}",
                        f"Conf:{conf * 100:.0f}% Cam:{self.cam_name} {ts_str}",
                        color=color,
                        secs=7,
                        cam_name=self.cam_name,
                    )
                    alarm(critical=True)
                    email_alert(
                        f"THREAT: {label.upper()}",
                        f"CRITICAL threat detected.\nObject: {label}\n"
                        f"Confidence: {conf * 100:.1f}%\nCamera: {self.cam_name}\n"
                        f"Time: {datetime.now()}",
                        frame,
                    )

            face_tick += 1
            faces = []
            face_due = (
                config.BIOMETRICS_ENABLED
                and face_tick % config.FACE_RECOGNITION_INTERVAL == 0
            )
            if face_due:
                try:
                    faces = self._run_faces(frame)
                except Exception as exc:
                    logger.error("Face recognition error on %s: %s", self.cam_name, exc)
                    faces = []
                for (_t, _r, _b, _l, name, _col, level) in faces:
                    if not cooled(f"f_{name}_{level}_{self.cam_name}"):
                        continue
                    level = (level or "unknown").lower()
                    if name == "UNKNOWN":
                        sev, lbl = "HIGH", "intruder"
                    elif level in WATCHLIST_LEVELS:
                        sev, lbl = "CRITICAL", level
                    elif level == "watchlist":
                        sev, lbl = "HIGH", "watchlist"
                    else:
                        sev, lbl = "MEDIUM", name
                    try:
                        db.insert_alert(
                            self.cam_name, lbl, 100, "face", sev, person_name=name
                        )
                    except sqlite3.Error as exc:
                        logger.error("Failed to record face alert: %s", exc)

            with self._lock:
                self.det_cache = dets
                if face_due:
                    self.face_cache = faces

    def stop(self) -> None:
        self.running = False
        self._t.join(timeout=3.0)


# ── CAMERA THREAD ────────────────────────────────────────────
class CameraThread(threading.Thread):
    def __init__(self, cam_cfg: dict) -> None:
        super().__init__(daemon=False)
        self.cam_name = cam_cfg["name"]
        self.source = cam_cfg["id"]
        self.running = True
        self.motion = Motion()
        self.rec = Recorder(self.cam_name)
        self.ai = AIWorker(self.cam_name)
        self.fps = 0.0
        self._fc = 0
        self._ft = time.time()
        self.frame_n = 0
        self._last_ai_submit = 0.0

    def _camera_sources(self):
        if not isinstance(self.source, int):
            return [self.source]
        sources = [self.source]
        if getattr(config, "AUTO_CAMERA_FALLBACK", False):
            sources += list(getattr(config, "CAMERA_FALLBACK_IDS", (0, 1, 2, 3)))
        return list(dict.fromkeys(sources))

    def _backend_api(self, backend: str) -> int:
        backend = (backend or "ANY").upper()
        if backend == "MSMF":
            return getattr(cv2, "CAP_MSMF", cv2.CAP_ANY)
        if backend == "DSHOW":
            return getattr(cv2, "CAP_DSHOW", cv2.CAP_ANY)
        return cv2.CAP_ANY

    def _configure_capture(self, cap) -> None:
        if isinstance(self.source, int):
            fourcc = getattr(config, "CAMERA_FOURCC", "")
            if isinstance(fourcc, str) and len(fourcc) == 4:
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
            cap.set(cv2.CAP_PROP_AUTOFOCUS, 1)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, config.FRAME_WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, config.FRAME_HEIGHT)
        cap.set(cv2.CAP_PROP_FPS, config.TARGET_FPS)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    def _open_capture(self):
        backends = getattr(config, "CAMERA_BACKENDS", ("MSMF", "ANY"))
        for source in self._camera_sources():
            for backend in backends:
                api = self._backend_api(backend)
                cap = (
                    cv2.VideoCapture(source, api)
                    if api != cv2.CAP_ANY
                    else cv2.VideoCapture(source)
                )
                if not cap.isOpened():
                    cap.release()
                    continue
                self._configure_capture(cap)
                ok, test_frame = cap.read()
                if ok and test_frame is not None:
                    logger.info("Opened %s (source=%s, backend=%s)", self.cam_name, source, backend)
                    return cap
                cap.release()
        return None

    def run(self) -> None:
        cap = None
        while self.running and cap is None:
            cap = self._open_capture()
            if cap is None:
                logger.warning("Cannot open %s; retrying...", self.cam_name)
                time.sleep(config.CAMERA_RECONNECT_DELAY)
        if not self.running:
            self.ai.stop()
            return

        while self.running:
            ret, frame = cap.read()
            if not ret:
                logger.warning("Frame read failed on %s; reconnecting...", self.cam_name)
                self.rec.close()
                with frame_lock:
                    latest_frames.pop(self.cam_name, None)
                cap.release()
                cap = None
                while self.running and cap is None:
                    time.sleep(config.CAMERA_RECONNECT_DELAY)
                    cap = self._open_capture()
                continue

            self.frame_n += 1
            self._fc += 1
            if time.time() - self._ft >= 1.0:
                self.fps = float(self._fc)
                self._fc = 0
                self._ft = time.time()

            frame, night = night_enhance(frame)

            motion = False
            if self.frame_n % config.MOTION_CHECK_INTERVAL == 0:
                motion = self.motion.check(frame)
                if motion and cooled(f"m_{self.cam_name}"):
                    try:
                        db.insert_alert(self.cam_name, "motion", 100, "motion", "LOW")
                    except sqlite3.Error as exc:
                        logger.error("Failed to record motion alert: %s", exc)

            ai_target_fps = max(1, int(getattr(config, "AI_TARGET_FPS", 10) or 10))
            now = time.time()
            if (
                self.frame_n % config.AI_SUBMIT_INTERVAL == 0
                and now - self._last_ai_submit >= 1.0 / ai_target_fps
            ):
                if self.ai.submit(frame):
                    self._last_ai_submit = now

            dets, faces = self.ai.get()
            person_count = 0
            threat_active = False
            for (x1, y1, x2, y2, label, conf, color, is_threat, _sev) in dets:
                if label == PERSON_CLASS:
                    person_count += 1
                if is_threat:
                    threat_active = True
                cv2.rectangle(frame, (x1, y1), (x2, y2), color, 3 if is_threat else 2)
                tag = f"{label.upper()} {conf * 100:.0f}%"
                (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
                cv2.rectangle(frame, (x1, y1 - th - 10), (x1 + tw + 8, y1), color, -1)
                cv2.putText(
                    frame, tag, (x1 + 4, y1 - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1
                )
                if is_threat:
                    self.rec.start(frame, label)

            for (top, right, bottom, left, name, col, level) in faces:
                cv2.rectangle(frame, (left, top), (right, bottom), col, 2)
                cv2.rectangle(frame, (left, bottom - 26), (right, bottom), col, -1)
                face_tag = (
                    name if level in ("authorized", "unknown") else f"{name} [{level.upper()}]"
                )
                cv2.putText(
                    frame,
                    face_tag,
                    (left + 4, bottom - 7),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (255, 255, 255),
                    1,
                )
                if name == "UNKNOWN" or level in WATCHLIST_LEVELS:
                    self.rec.start(frame, "intruder")

            if getattr(config, "CONTINUOUS_RECORDING", False):
                self.rec.ensure_continuous(frame)
                self.rec.write(frame)
            elif config.RECORD_ON_DETECTION:
                self.rec.write(frame)

            frame = draw_hud(
                frame, self.cam_name, self.fps, night, motion, person_count, threat_active
            )
            frame = draw_banner(frame, self.cam_name)

            encode_res = (
                cv2.resize(frame, (config.FRAME_WIDTH, config.FRAME_HEIGHT))
                if frame.shape[1] > config.FRAME_WIDTH
                else frame
            )
            ok, jpeg = cv2.imencode(
                ".jpg", encode_res, [cv2.IMWRITE_JPEG_QUALITY, config.STREAM_JPEG_QUALITY]
            )
            if ok:
                with frame_lock:
                    latest_frames[self.cam_name] = jpeg.tobytes()

        if cap is not None:
            cap.release()
        self.rec.close()
        self.ai.stop()
        logger.info("Stopped camera thread: %s", self.cam_name)

    def stop(self) -> None:
        self.running = False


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
    if decoded_name not in valid_cameras:
        return jsonify({"error": "Camera not found"}), 404

    def gen():
        while True:
            try:
                with frame_lock:
                    frame_bytes = latest_frames.get(decoded_name)
                if frame_bytes:
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                        + frame_bytes
                        + b"\r\n"
                    )
                time.sleep(config.STREAM_FRAME_DELAY_SEC)
            except GeneratorExit:
                break

    return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")


# ── MAIN ─────────────────────────────────────────────────────
if __name__ == "__main__":
    initialize_models()
    load_faces()

    print("=" * 56)
    print(f"  {config.APP_NAME.upper()} ENGINE")
    print(f"  Cameras    : {len(config.CAMERAS)}")
    print(f"  Biometrics : {'ENABLED' if config.BIOMETRICS_ENABLED else 'DISABLED (default)'}")
    print(f"  Dashboard  : {config.DASHBOARD_PUBLIC_URL}")
    print("  Press Ctrl+C to stop cleanly")
    print("=" * 56)

    threads = []
    for cam in config.CAMERAS:
        cam_thread = CameraThread(cam)
        cam_thread.start()
        threads.append(cam_thread)
        time.sleep(0.3)

    def _run_stream_server() -> None:
        try:
            from waitress import serve

            serve(stream_app, host=config.STREAM_HOST, port=config.STREAM_PORT, threads=8)
        except ImportError:
            stream_app.run(
                host=config.STREAM_HOST,
                port=config.STREAM_PORT,
                debug=False,
                threaded=True,
            )

    threading.Thread(target=_run_stream_server, daemon=True).start()

    try:
        while any(t.is_alive() for t in threads):
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Shutdown signal received; finalizing recordings...")
        for t in threads:
            t.stop()
        for t in threads:
            t.join(timeout=8.0)
    logger.info("Sentinel AI engine stopped cleanly.")
