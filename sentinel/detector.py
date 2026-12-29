"""Thread-safe AI detection manager and fail-closed biometric face registry."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import logging
import os
import threading
import time
from typing import Any

import cv2
import numpy as np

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

logger = logging.getLogger("sentinel.detector")

PRIMARY_THREATS: dict[str, tuple[str, tuple[int, int, int], bool]] = {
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

WEAPON_LABELS: dict[str, tuple[str, tuple[int, int, int], bool]] = {
    "gun": ("CRITICAL", (0, 0, 255), True),
    "pistol": ("CRITICAL", (0, 0, 255), True),
    "rifle": ("CRITICAL", (0, 0, 255), True),
    "knife": ("CRITICAL", (0, 0, 220), True),
    "grenade": ("CRITICAL", (0, 0, 200), True),
    "fire": ("HIGH", (0, 80, 255), True),
    "smoke": ("HIGH", (0, 100, 220), False),
}

VEHICLE_CLASSES = frozenset({"bicycle", "car", "motorcycle", "bus", "truck"})
WATCHLIST_LEVELS = frozenset({"criminal", "banned", "suspicious"})
_FACE_EXTS = (".jpg", ".jpeg", ".png")


@dataclass(frozen=True)
class Detection:
    x1: int
    y1: int
    x2: int
    y2: int
    label: str
    confidence: float
    color: tuple[int, int, int]
    is_threat: bool
    severity: str


class ModelManager:
    """Thread-safe YOLO model manager with verified capability reporting and graceful fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._meta_lock = threading.Lock()
        self.primary_model: Any = None
        self.weapons_model: Any = None
        self.status: str = "unloaded"
        self.last_error: str | None = None
        self.primary_classes: list[str] = []
        self.weapons_classes: list[str] = []
        self._primary_loaded: bool = False
        self._weapons_loaded: bool = False
        self._inference_samples: deque[float] = deque(maxlen=30)

    def load(self) -> bool:
        """Load available models safely; degrade gracefully when models/ultralytics are missing."""
        with self._lock:
            if YOLO is None:
                self.primary_model = None
                self.weapons_model = None
                with self._meta_lock:
                    self.primary_classes = []
                    self.weapons_classes = []
                    self._primary_loaded = False
                    self._weapons_loaded = False
                    self.status = "unavailable"
                    self.last_error = "ultralytics package not installed"
                logger.warning("AI detection unavailable: %s", self.last_error)
                return False

            if not os.path.isfile(config.YOLO_MODEL_PATH):
                self.primary_model = None
                self.weapons_model = None
                model_name = os.path.basename(config.YOLO_MODEL_PATH)
                with self._meta_lock:
                    self.primary_classes = []
                    self.weapons_classes = []
                    self._primary_loaded = False
                    self._weapons_loaded = False
                    self.status = "unavailable"
                    self.last_error = f"Model file not found: {model_name}"
                logger.warning("Primary YOLO model missing: %s", self.last_error)
                return False

            try:
                config.verify_file_sha256(config.YOLO_MODEL_PATH, config.YOLO_MODEL_SHA256)
                model = YOLO(config.YOLO_MODEL_PATH)
                try:
                    model.fuse()
                except Exception as exc:
                    logger.debug("Primary model fuse skipped: %s", exc)
                # Warm up with a small zero tensor to initialize backend
                model(np.zeros((320, 320, 3), dtype=np.uint8), imgsz=320, verbose=False)
                self.primary_model = model
                names_obj = getattr(model, "names", {})
                primary_classes = (
                    [str(v).lower() for v in names_obj.values()]
                    if isinstance(names_obj, dict)
                    else [str(v).lower() for v in names_obj]
                )
            except Exception as exc:
                self.primary_model = None
                self.weapons_model = None
                with self._meta_lock:
                    self.primary_classes = []
                    self.weapons_classes = []
                    self._primary_loaded = False
                    self._weapons_loaded = False
                    self.status = "error"
                    self.last_error = str(exc)
                logger.error("Failed to load primary YOLO model: %s", exc)
                return False

            # Optional dedicated weapons model
            self.weapons_model = None
            weapons_classes: list[str] = []
            if os.path.isfile(config.WEAPONS_MODEL):
                try:
                    config.verify_file_sha256(config.WEAPONS_MODEL, config.WEAPONS_MODEL_SHA256)
                    w_model = YOLO(config.WEAPONS_MODEL)
                    try:
                        w_model.fuse()
                    except Exception as exc:
                        logger.debug("Weapons model fuse skipped: %s", exc)
                    self.weapons_model = w_model
                    w_names = getattr(w_model, "names", {})
                    weapons_classes = (
                        [str(v).lower() for v in w_names.values()]
                        if isinstance(w_names, dict)
                        else [str(v).lower() for v in w_names]
                    )
                except Exception as exc:
                    logger.warning("Optional weapons model skipped: %s", exc)

            with self._meta_lock:
                self.primary_classes = primary_classes
                self.weapons_classes = weapons_classes
                self._primary_loaded = True
                self._weapons_loaded = self.weapons_model is not None
                self.status = "ready"
                self.last_error = None
            logger.info(
                "ModelManager ready (primary=%s, classes=%d, weapons_model=%s)",
                os.path.basename(config.YOLO_MODEL_PATH),
                len(primary_classes),
                self.weapons_model is not None,
            )
            return True

    def get_capabilities(self) -> dict[str, Any]:
        """Return ONLY verified capabilities supported by the currently loaded weights."""
        with self._meta_lock:
            all_classes = set(self.primary_classes) | set(self.weapons_classes)
            samples = list(self._inference_samples)
            status = self.status
            last_error = self.last_error
            primary_loaded = self._primary_loaded
            weapons_loaded = self._weapons_loaded
        avg_ms = round(sum(samples) / len(samples), 1) if samples else 0.0
        ai_fps = round(1000.0 / avg_ms, 2) if avg_ms > 0 else 0.0
        threat_vocab = set(PRIMARY_THREATS) | set(WEAPON_LABELS)
        supported_threats = sorted(c for c in threat_vocab if c in all_classes)
        supported_vehicles = sorted(c for c in VEHICLE_CLASSES if c in all_classes)
        return {
            "status": status,
            "last_error": last_error,
            "primary_model": os.path.basename(config.YOLO_MODEL_PATH),
            "primary_loaded": primary_loaded,
            "weapons_model_loaded": weapons_loaded,
            "total_classes": len(all_classes),
            "supports_person": "person" in all_classes,
            "supports_vehicles": bool(supported_vehicles),
            "supported_vehicles": supported_vehicles,
            "supported_threats": supported_threats,
            "supports_firearms": bool({"gun", "pistol", "rifle"} & all_classes),
            "supports_fire": "fire" in all_classes,
            "biometrics_enabled": bool(config.BIOMETRICS_ENABLED),
            "avg_inference_ms": avg_ms,
            "measured_ai_fps": ai_fps,
        }

    def detect(
        self,
        frame: Any,
        person_conf: float | None = None,
        threat_conf: float = 0.25,
        general_conf: float | None = None,
        weapon_conf: float = 0.30,
    ) -> list[Detection]:
        """Run thread-safe YOLO inference and return filtered Detection objects."""
        if frame is None:
            return []
        p_conf = person_conf if person_conf is not None else config.PERSON_DETECTION_CONF
        g_conf = general_conf if general_conf is not None else config.GENERAL_OBJECT_CONF
        watch_set = frozenset(PRIMARY_THREATS) | frozenset(config.COMMON_OBJECT_CLASSES) | {
            config.PERSON_CLASS
        }

        with self._lock:
            if self.primary_model is None:
                return []
            t0 = time.perf_counter()
            results = self.primary_model(
                frame,
                verbose=False,
                imgsz=config.AI_IMGSZ,
                conf=min(p_conf, threat_conf, g_conf),
                iou=config.AI_IOU,
                max_det=config.AI_MAX_DETECTIONS,
            )[0]
            w_results = (
                self.weapons_model(frame, verbose=False, imgsz=config.AI_IMGSZ, conf=weapon_conf)[0]
                if self.weapons_model is not None
                else None
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            with self._meta_lock:
                self._inference_samples.append(elapsed_ms)
            p_names = self.primary_model.names
            w_names = self.weapons_model.names if self.weapons_model is not None else {}

        detections: list[Detection] = []
        for box in results.boxes or []:
            conf = float(box.conf[0])
            label = str(p_names[int(box.cls[0])]).lower()
            if label not in watch_set:
                continue
            x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
            is_known = label in PRIMARY_THREATS
            is_threat = is_known and PRIMARY_THREATS[label][2]
            min_conf = (
                threat_conf
                if is_threat
                else (p_conf if label == config.PERSON_CLASS else g_conf)
            )
            if conf < min_conf:
                continue

            if is_known:
                sev, color, _ = PRIMARY_THREATS[label]
            elif label == config.PERSON_CLASS:
                sev = config.get_severity(label)
                box_h = y2 - y1
                if box_h < 80:
                    color = (0, 140, 255)
                elif box_h < 160:
                    color = (0, 200, 255)
                else:
                    color = (0, 255, 200)
            else:
                sev = config.get_severity(label)
                color = (255, 180, 60)

            detections.append(
                Detection(x1, y1, x2, y2, label, conf, color, is_threat, sev)
            )

        if w_results is not None:
            for box in w_results.boxes or []:
                conf = float(box.conf[0])
                label = str(w_names[int(box.cls[0])]).lower()
                if label not in WEAPON_LABELS:
                    continue
                x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
                sev, color, is_threat = WEAPON_LABELS[label]
                detections.append(
                    Detection(x1, y1, x2, y2, label, conf, color, is_threat, sev)
                )

        return detections


def resolve_face_image_strict(image_path: str) -> str | None:
    """Resolve a registered face image strictly within FACES_DIR (no basename fallback)."""
    if not image_path:
        return None
    real_base = os.path.realpath(config.FACES_DIR)
    candidate = image_path if os.path.isabs(image_path) else os.path.join(real_base, image_path)
    if os.path.islink(candidate):
        return None
    real_target = os.path.realpath(candidate)
    try:
        if os.path.commonpath([real_base, real_target]) != real_base:
            return None
    except ValueError:
        return None
    if real_target == real_base:
        return None
    if os.path.splitext(real_target)[1].lower() not in _FACE_EXTS:
        return None
    return real_target if os.path.isfile(real_target) else None


class FaceRegistry:
    """
    Fail-closed biometric registry (disabled by default via BIOMETRICS_ENABLED=false).
    Never auto-enrolls loose files and never silently authorizes individuals when the
    database becomes unavailable or changes.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reload_lock = threading.Lock()
        self._generation: int = 0
        self.encodings: list[Any] = []
        self.names: list[str] = []
        self.levels: list[str] = []
        self.signature: tuple = ()
        self.last_check: float = 0.0
        self.registry_healthy: bool = True

    def registered_sources(self) -> list[tuple[str, str, str]]:
        """Read DB-registered faces ordered highest-risk first; propagates DB errors."""
        rows = db.get_known_faces()
        priority_map = config.FACE_RISK_PRIORITY

        def _sort_key(row: dict[str, Any]) -> tuple[int, str, int]:
            level = (row.get("access_level") or "").strip().lower()
            return (
                priority_map.get(level, 0),
                row.get("added_on") or "",
                int(row.get("id") or 0),
            )

        sources: list[tuple[str, str, str]] = []
        for row in sorted(rows, key=_sort_key, reverse=True):
            name = (row.get("name") or "").strip()
            level = (row.get("access_level") or "").strip().lower()
            if not name or level not in config.FACE_ACCESS_LEVELS:
                continue
            path = resolve_face_image_strict(row.get("image_path") or "")
            if path:
                sources.append((name, path, level))
        return sources

    def _compute_signature(self) -> tuple:
        sig = []
        for name, path, level in self.registered_sources():
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                mtime = 0.0
            sig.append((name, path, level, mtime))
        return tuple(sig)

    def invalidate(self) -> None:
        """Force immediate reload on next check and prevent stale in-flight commits."""
        with self._lock:
            self._generation += 1
            self.last_check = 0.0
            self.signature = ()

    def _revoke_stale_authorizations_locked(self) -> None:
        """Fail closed on DB outage: strip 'authorized' entries so nobody passes via stale data."""
        kept_enc = []
        kept_names = []
        kept_levels = []
        for enc, name, level in zip(self.encodings, self.names, self.levels, strict=False):
            if level != "authorized":
                kept_enc.append(enc)
                kept_names.append(name)
                kept_levels.append(level)
        self.encodings = kept_enc
        self.names = kept_names
        self.levels = kept_levels
        self.registry_healthy = False

    def _reload_locked(self) -> bool:
        """Reload encodings strictly from SQLite under _reload_lock; rejects stale generations."""
        if not config.BIOMETRICS_ENABLED or face_recognition is None:
            with self._lock:
                self.encodings = []
                self.names = []
                self.levels = []
                self.signature = ()
                self.last_check = time.monotonic()
                self.registry_healthy = True
            return True

        for _attempt in range(3):
            with self._lock:
                start_gen = self._generation

            try:
                signature = self._compute_signature()
            except Exception as exc:
                logger.error("Biometric registry unavailable; revoking authorized cache: %s", exc)
                with self._lock:
                    self._revoke_stale_authorizations_locked()
                    self.last_check = time.monotonic()
                return False

            encodings: list[Any] = []
            names: list[str] = []
            levels: list[str] = []

            for name, path, level, _mtime in signature:
                try:
                    img = face_recognition.load_image_file(path)
                    locs = face_recognition.face_locations(
                        img,
                        number_of_times_to_upsample=config.FACE_ENROLL_UPSAMPLE,
                        model=config.FACE_DETECTION_MODEL,
                    )
                    if not locs:
                        continue
                    loc = max(
                        locs,
                        key=lambda box: max(0, box[2] - box[0]) * max(0, box[1] - box[3]),
                    )
                    encs = face_recognition.face_encodings(
                        img, [loc], num_jitters=config.FACE_ENCODING_JITTERS
                    )
                    if not encs:
                        continue
                    enc = encs[0]
                    if encodings:
                        dists = face_recognition.face_distance(encodings, enc)
                        duplicate = any(
                            names[i].casefold() != name.casefold()
                            and float(dist) <= config.FACE_DUPLICATE_DISTANCE
                            for i, dist in enumerate(dists)
                        )
                        if duplicate:
                            continue
                    encodings.append(enc)
                    names.append(name)
                    levels.append(level)
                except Exception as exc:
                    logger.error("Failed encoding face %s: %s", name, exc)

            with self._lock:
                if self._generation != start_gen:
                    # Registry was invalidated while encoding; retry with fresh state.
                    continue
                self.encodings = encodings
                self.names = names
                self.levels = levels
                self.signature = signature
                self.last_check = time.monotonic()
                self.registry_healthy = True
                return True

        # Continuous invalidation burst: fail closed until next refresh settles
        with self._lock:
            self._revoke_stale_authorizations_locked()
            self.last_check = 0.0
        return False

    def reload(self) -> bool:
        """Reload encodings strictly from SQLite; returns True if healthy."""
        with self._reload_lock:
            return self._reload_locked()

    def refresh_if_needed(self, force: bool = False) -> bool:
        if not config.BIOMETRICS_ENABLED or face_recognition is None:
            return True
        now = time.monotonic()
        with self._lock:
            if not force and (now - self.last_check) < config.FACE_RELOAD_INTERVAL_SEC:
                return self.registry_healthy
        with self._reload_lock:
            now = time.monotonic()
            with self._lock:
                if not force and (now - self.last_check) < config.FACE_RELOAD_INTERVAL_SEC:
                    return self.registry_healthy
                current_sig = self.signature
                is_healthy = self.registry_healthy
                start_gen = self._generation
            try:
                sig = self._compute_signature()
            except Exception as exc:
                logger.error("Biometric refresh failed; failing closed: %s", exc)
                with self._lock:
                    self._revoke_stale_authorizations_locked()
                    self.last_check = now
                return False
            if force or sig != current_sig or not is_healthy:
                return self._reload_locked()
            with self._lock:
                if self._generation == start_gen:
                    self.last_check = now
                    return True
            return self._reload_locked()

    def recognize(
        self, frame: Any
    ) -> list[tuple[int, int, int, int, str, tuple[int, int, int], str]]:
        """Recognize faces when biometrics are enabled; fail closed on registry outages."""
        if not config.BIOMETRICS_ENABLED or face_recognition is None or frame is None:
            return []
        healthy = self.refresh_if_needed()
        with self._lock:
            enc_list = list(self.encodings)
            name_list = list(self.names)
            level_list = list(self.levels)

        scale = max(0.1, min(1.0, float(config.FACE_DETECTION_SCALE or 0.5)))
        work = cv2.resize(frame, (0, 0), fx=scale, fy=scale) if scale != 1.0 else frame
        rgb = cv2.cvtColor(work, cv2.COLOR_BGR2RGB)
        locs = face_recognition.face_locations(
            rgb,
            number_of_times_to_upsample=config.FACE_DETECTION_UPSAMPLE,
            model=config.FACE_DETECTION_MODEL,
        )
        encs = face_recognition.face_encodings(rgb, locs, num_jitters=config.FACE_ENCODING_JITTERS)
        inv_scale = 1.0 / scale
        results = []
        for enc, loc in zip(encs, locs, strict=False):
            top, right, bottom, left = [int(v * inv_scale) for v in loc]
            name = "UNKNOWN"
            level = "unknown"
            color = (0, 0, 255)
            if enc_list:
                dists = face_recognition.face_distance(enc_list, enc)
                best = int(np.argmin(dists))
                best_dist = float(dists[best])
                best_name = name_list[best]
                other_dists = [
                    float(dist)
                    for dist, cand in zip(dists, name_list, strict=False)
                    if cand.casefold() != best_name.casefold()
                ]
                margin_ok = not other_dists or (
                    min(other_dists) - best_dist
                ) >= config.FACE_DISTANCE_MARGIN
                if best_dist <= config.FACE_TOLERANCE and margin_ok:
                    cand_level = level_list[best] if best < len(level_list) else "unknown"
                    # Never silently authorize if registry is unhealthy
                    if cand_level == "authorized" and not healthy:
                        name, level, color = "UNVERIFIED", "unknown", (0, 120, 255)
                    else:
                        name = best_name
                        level = cand_level
                        if level in WATCHLIST_LEVELS:
                            color = (0, 0, 255)
                        elif level == "watchlist":
                            color = (0, 180, 255)
                        else:
                            color = (0, 255, 80)
            results.append((top, right, bottom, left, name, color, level))
        return results
