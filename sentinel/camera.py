"""Multi-camera capture manager with backend activation, auto-reconnect, and clean shutdown."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import inspect
import logging
import sqlite3
import threading
import time
from typing import Any, Callable

import cv2
import numpy as np

import config
import database as db
from sentinel.detector import Detection, FaceRegistry, ModelManager, WATCHLIST_LEVELS
from sentinel.events import EventBus, event_bus as default_event_bus
from sentinel.notifier import NotificationWorker
from sentinel.recorder import VideoRecorder, save_alert_snapshot
from sentinel.zones import (
    DEFAULT_CAMERA_SETTINGS,
    apply_privacy_masks,
    classify_detection_category,
    draw_zone_overlays,
    evaluate_detection_zones,
    is_schedule_active,
)

logger = logging.getLogger("sentinel.camera")


class CooldownTracker:
    """Thread-safe bounded alert deduplication cooldown tracker."""

    def __init__(self, default_secs: int | None = None, max_entries: int = 2000) -> None:
        self._default_secs = max(1, int(default_secs or config.ALERT_COOLDOWN_SEC))
        self._max_entries = max(100, int(max_entries))
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, secs: int | None = None) -> bool:
        interval = secs or self._default_secs
        now = time.monotonic()
        with self._lock:
            if len(self._seen) > self._max_entries:
                cutoff = now - max(interval * 2, 60)
                for k in [k for k, ts in self._seen.items() if ts < cutoff]:
                    self._seen.pop(k, None)
            if now - self._seen.get(key, -1e9) < interval:
                return False
            self._seen[key] = now
            return True


class FrameEnhancer:
    """Reuses CLAHE and grayscale conversion across night vision and motion detection."""

    def __init__(self) -> None:
        self._clahe = cv2.createCLAHE(3.0, (8, 8))
        self._prev_gray: Any = None

    def process(
        self, frame: Any, check_motion: bool = False, motion_sensitivity: float = 0.5
    ) -> tuple[Any, bool, bool]:
        raw_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        night = False
        out = frame
        if config.NIGHT_MODE_AUTO and float(np.mean(raw_gray)) < config.NIGHT_BRIGHTNESS_THRESH:
            l_ch, a_ch, b_ch = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2LAB))
            l_ch = self._clahe.apply(l_ch)
            out = cv2.cvtColor(cv2.merge((l_ch, a_ch, b_ch)), cv2.COLOR_LAB2BGR)
            night = True

        motion = False
        if check_motion:
            blurred = cv2.GaussianBlur(raw_gray, (15, 15), 0)
            if self._prev_gray is not None and self._prev_gray.shape == blurred.shape:
                diff = cv2.absdiff(self._prev_gray, blurred)
                _, thresh = cv2.threshold(diff, 25, 255, cv2.THRESH_BINARY)
                sens = max(0.1, min(1.0, float(motion_sensitivity)))
                area_thresh = max(400, int(config.MOTION_AREA_THRESHOLD * (1.5 - sens)))
                motion = cv2.countNonZero(thresh) > area_thresh
            self._prev_gray = blurred

        return out, night, motion


class CameraWorker:
    """Isolated per-camera capture, AI dispatch, recording, and reconnection worker."""

    def __init__(
        self,
        cam_cfg: dict[str, Any],
        model_manager: ModelManager,
        face_registry: FaceRegistry,
        notifier: NotificationWorker,
        cooldowns: CooldownTracker,
        bus: EventBus = default_event_bus,
        capture_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self.cam_name: str = str(cam_cfg["name"])
        self.source: Any = cam_cfg["id"]
        self.cam_type: str = str(cam_cfg.get("type", "webcam"))
        self.model_manager = model_manager
        try:
            params = inspect.signature(model_manager.detect).parameters
            self._detect_accepts_conf = "person_conf" in params and "general_conf" in params
        except (TypeError, ValueError, AttributeError):
            self._detect_accepts_conf = False
        self.face_registry = face_registry
        self.notifier = notifier
        self.cooldowns = cooldowns
        self.bus = bus
        self._capture_factory = capture_factory

        self._stop_event = threading.Event()
        self._enabled_event = threading.Event()
        if cam_cfg.get("enabled", True):
            self._enabled_event.set()

        self._state_lock = threading.Lock()
        self.status: str = "connecting" if self._enabled_event.is_set() else "deactivated"
        self.last_error: str | None = None
        self.fps: float = 0.0
        self.ai_fps: float = 0.0
        self.reconnect_attempts: int = 0
        self.latest_jpeg: bytes | None = None
        self._banner: dict[str, Any] = {}
        self._settings: dict[str, Any] = deepcopy(DEFAULT_CAMERA_SETTINGS)
        if isinstance(cam_cfg.get("settings"), dict):
            self._settings.update(deepcopy(cam_cfg["settings"]))
        self._privacy_version: int = 0
        self._zones_loaded: bool = True
        try:
            self._zones: list[dict[str, Any]] = deepcopy(
                db.list_zones(camera_name=self.cam_name)
            )
        except sqlite3.Error as exc:
            logger.error(
                "Failed to load zones for %s; failing closed until reload succeeds: %s",
                self.cam_name,
                exc,
            )
            self._zones = []
            self._zones_loaded = False

        # Async AI slot
        self._ai_lock = threading.Lock()
        self._ai_frame_in: Any = None
        self._det_cache: list[Detection] = []
        self._face_cache: list[tuple] = []

        self.recorder = VideoRecorder(self.cam_name)
        self.enhancer = FrameEnhancer()

        self._capture_thread: threading.Thread | None = None
        self._ai_thread: threading.Thread | None = None

    def start(self) -> None:
        if self._capture_thread and self._capture_thread.is_alive():
            return
        self._stop_event.clear()
        self._ai_thread = threading.Thread(
            target=self._ai_loop, name=f"ai-{self.cam_name}", daemon=True
        )
        self._capture_thread = threading.Thread(
            target=self._capture_loop, name=f"cam-{self.cam_name}", daemon=False
        )
        self._ai_thread.start()
        self._capture_thread.start()

    def stop(self, timeout: float = 6.0) -> None:
        self._stop_event.set()
        if self._capture_thread and self._capture_thread.is_alive():
            self._capture_thread.join(timeout=timeout)
        if self._ai_thread and self._ai_thread.is_alive():
            self._ai_thread.join(timeout=3.0)
        self.recorder.close(permanent=True)

    def is_enabled(self) -> bool:
        return self._enabled_event.is_set()

    def _clear_ai_state(self) -> None:
        with self._ai_lock:
            self._ai_frame_in = None
            self._det_cache = []
            self._face_cache = []
        with self._state_lock:
            self._banner = {}
            self.ai_fps = 0.0

    def set_enabled(self, enabled: bool, persist: bool = True) -> None:
        if enabled:
            self._enabled_event.set()
            self._set_status("connecting", None, persist=persist)
        else:
            self._enabled_event.clear()
            self._clear_ai_state()
            self._set_status("deactivated", None, persist=persist)

    def get_latest_frame(self) -> bytes | None:
        with self._state_lock:
            return self.latest_jpeg

    def reload_config(
        self,
        settings: dict[str, Any] | None = None,
        zones: list[dict[str, Any]] | None = None,
    ) -> None:
        zones_changed = False
        new_priv_ver = 0
        with self._state_lock:
            if isinstance(settings, dict):
                merged = deepcopy(DEFAULT_CAMERA_SETTINGS)
                merged.update(deepcopy(settings))
                self._settings = merged
            if zones is not None:
                next_zones = deepcopy(zones)
                if next_zones != self._zones or not self._zones_loaded:
                    zones_changed = True
                    self._privacy_version += 1
                new_priv_ver = self._privacy_version
                self._zones = next_zones
                self._zones_loaded = True
            if zones_changed:
                self.latest_jpeg = None
        if zones_changed:
            # Atomically advance recorder version, flush prebuffer, and close active clip
            self.recorder.reset_for_privacy(new_priv_ver)
            self._clear_ai_state()
            with self._state_lock:
                self.latest_jpeg = None

    def _snapshot_config(self) -> tuple[dict[str, Any], list[dict[str, Any]], int, bool]:
        with self._state_lock:
            return (
                deepcopy(self._settings),
                deepcopy(self._zones),
                self._privacy_version,
                self._zones_loaded,
            )

    def get_state(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "name": self.cam_name,
                "source": config.redact_camera_source(self.source),
                "type": self.cam_type,
                "enabled": self._enabled_event.is_set(),
                "status": self.status,
                "fps": round(self.fps, 1),
                "ai_fps": round(self.ai_fps, 2),
                "recording": self.recorder.is_recording(),
                "reconnect_attempts": self.reconnect_attempts,
                "last_error": self.last_error,
                "settings": deepcopy(self._settings),
                "zone_count": len(self._zones),
            }

    def _set_status(
        self, new_status: str, error: str | None = None, persist: bool = True
    ) -> None:
        changed = False
        with self._state_lock:
            if self.status != new_status or self.last_error != error:
                self.status = new_status
                self.last_error = error
                changed = True
            fps_snap = round(self.fps, 1)
            ai_fps_snap = round(self.ai_fps, 2)
        if changed:
            if persist:
                try:
                    db.update_camera_status(
                        self.cam_name,
                        new_status,
                        fps=fps_snap,
                        ai_fps=ai_fps_snap,
                        last_error=error,
                    )
                except sqlite3.Error as exc:
                    logger.warning(
                        "Failed to persist camera status for %s: %s", self.cam_name, exc
                    )
            self.bus.publish(
                "camera_status",
                {
                    "camera_name": self.cam_name,
                    "enabled": self._enabled_event.is_set(),
                    "status": new_status,
                    "fps": fps_snap,
                    "ai_fps": ai_fps_snap,
                    "last_error": error,
                },
            )

    def _open_capture(self) -> Any:
        if self._capture_factory is not None:
            cap = self._capture_factory(self.source)
            if cap is not None and cap.isOpened():
                return cap
            if cap is not None:
                cap.release()
            return None

        backends = getattr(config, "CAMERA_BACKENDS", ("MSMF", "ANY"))
        sources = [self.source]
        if isinstance(self.source, int) and getattr(config, "AUTO_CAMERA_FALLBACK", False):
            sources.extend(getattr(config, "CAMERA_FALLBACK_IDS", (0, 1, 2, 3)))
        sources = list(dict.fromkeys(sources))

        for src in sources:
            open_src: Any = src
            if isinstance(src, str):
                try:
                    from sentinel.zones import pin_rtsp_url_to_ip, resolve_camera_target

                    validated_url, _ctype, pinned_ips = resolve_camera_target(
                        src, "rtsp", resolve_dns=True, fail_on_dns_error=True
                    )
                    open_src = pin_rtsp_url_to_ip(
                        str(validated_url), pinned_ips[0] if pinned_ips else None
                    )
                except ValueError as exc:
                    logger.warning(
                        "[%s] Blocked RTSP open/reconnect after SSRF validation: %s",
                        self.cam_name,
                        exc,
                    )
                    return None
            for backend in backends:
                api = (
                    getattr(cv2, f"CAP_{backend}", cv2.CAP_ANY)
                    if backend != "ANY"
                    else cv2.CAP_ANY
                )
                cap = (
                    cv2.VideoCapture(open_src, api)
                    if (isinstance(open_src, int) and api != cv2.CAP_ANY)
                    else cv2.VideoCapture(open_src)
                )
                if not cap.isOpened():
                    cap.release()
                    continue
                if isinstance(src, int):
                    fourcc = getattr(config, "CAMERA_FOURCC", "")
                    if isinstance(fourcc, str) and len(fourcc) == 4:
                        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
                    cap.set(cv2.CAP_PROP_AUTOFOCUS, 1)
                else:
                    open_to = getattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC", None)
                    read_to = getattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC", None)
                    if open_to is not None:
                        cap.set(open_to, 5000)
                    if read_to is not None:
                        cap.set(read_to, 5000)
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, config.FRAME_WIDTH)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, config.FRAME_HEIGHT)
                cap.set(cv2.CAP_PROP_FPS, config.TARGET_FPS)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                ok, test_frame = cap.read()
                if ok and test_frame is not None:
                    return cap
                cap.release()
        return None

    def _record_alert(
        self,
        label: str,
        confidence: float,
        alert_type: str,
        severity: str,
        frame: Any = None,
        person_name: str | None = None,
        save_snap: bool = False,
        zone_name: str | None = None,
    ) -> int | None:
        snap_file = save_alert_snapshot(frame, self.cam_name, label) if save_snap else None
        footage_file, footage_id = self.recorder.active_footage_ref()
        try:
            alert_id = db.insert_alert(
                self.cam_name,
                label,
                confidence,
                alert_type,
                severity,
                person_name=person_name,
                footage_path=footage_file,
                snapshot_path=snap_file,
                footage_id=footage_id,
                zone_name=zone_name,
                source_kind="ai_detection",
            )
        except sqlite3.Error as exc:
            logger.error("Failed to insert alert (%s): %s", label, exc)
            return None

        self.bus.publish(
            "alert",
            {
                "id": alert_id,
                "camera_name": self.cam_name,
                "label": label,
                "confidence": round(float(confidence), 1),
                "alert_type": alert_type,
                "severity": severity,
                "person_name": person_name,
                "zone_name": zone_name,
                "status": "new",
                "source_kind": "ai_detection",
                "snapshot_path": snap_file,
                "footage_path": footage_file,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )
        return alert_id

    def _ai_loop(self) -> None:
        face_tick = 0
        while not self._stop_event.is_set():
            if not self._enabled_event.is_set():
                with self._ai_lock:
                    self._ai_frame_in = None
                self._stop_event.wait(0.05)
                continue
            with self._ai_lock:
                queued = self._ai_frame_in
                self._ai_frame_in = None
            if queued is None:
                self._stop_event.wait(0.01)
                continue
            if isinstance(queued, tuple) and len(queued) == 2:
                frame_priv_ver, frame = queued
            else:
                frame_priv_ver, frame = None, queued

            settings_snap, zones_snap, start_priv_ver, zones_ok = self._snapshot_config()
            if not zones_ok:
                continue
            if frame_priv_ver is not None and frame_priv_ver != start_priv_ver:
                continue
            t0 = time.perf_counter()
            try:
                if self._detect_accepts_conf:
                    raw_dets = self.model_manager.detect(
                        frame,
                        person_conf=settings_snap.get("person_conf"),
                        general_conf=settings_snap.get("general_conf"),
                    )
                else:
                    raw_dets = self.model_manager.detect(frame)
            except Exception as exc:
                logger.error("Inference error on %s: %s", self.cam_name, exc)
                self._stop_event.wait(0.1)
                continue

            elapsed = max(0.001, time.perf_counter() - t0)
            with self._state_lock:
                self.ai_fps = round(1.0 / elapsed, 2)
                cur_priv_ver = self._privacy_version
                cur_schedule = self._settings.get("monitoring_schedule")

            # Drop in-flight inference results if camera was disabled, schedule ended,
            # or privacy masks changed while YOLO was running.
            if (
                not self._enabled_event.is_set()
                or cur_priv_ver != start_priv_ver
                or (frame_priv_ver is not None and cur_priv_ver != frame_priv_ver)
                or not is_schedule_active(cur_schedule)
            ):
                continue

            raw_cats = settings_snap.get("detection_categories")
            allowed_cats = set(raw_cats) if isinstance(raw_cats, list) else None
            dets: list[Detection] = []
            for det in raw_dets:
                if not det.is_threat and allowed_cats is not None:
                    if classify_detection_category(det.label) not in allowed_cats:
                        continue
                keep, zone_name, is_restricted = evaluate_detection_zones(
                    (det.x1, det.y1, det.x2, det.y2), frame.shape, zones_snap
                )
                if not keep:
                    continue
                dets.append(det)

                effective_sev = det.severity
                if is_restricted and effective_sev not in ("CRITICAL", "HIGH"):
                    effective_sev = "HIGH"
                cooldown_key = (
                    f"y_{det.label}_{zone_name or 'all'}_{self.cam_name}"
                )
                if not self.cooldowns.allow(cooldown_key):
                    continue
                alert_kind = "weapon" if det.is_threat else "detection"
                self._record_alert(
                    det.label,
                    det.confidence * 100.0,
                    alert_kind,
                    effective_sev,
                    frame=frame,
                    save_snap=(
                        effective_sev in ("CRITICAL", "HIGH") or det.label == "person"
                    ),
                    zone_name=zone_name,
                )
                if det.is_threat or is_restricted:
                    banner_title = (
                        f"ALERT: {det.label.upper()}"
                        if det.is_threat
                        else f"RESTRICTED ZONE: {det.label.upper()}"
                    )
                    with self._state_lock:
                        self._banner = {
                            "text": banner_title,
                            "sub": (
                                f"{zone_name or self.cam_name} "
                                f"Conf:{det.confidence * 100:.0f}% "
                                f"{datetime.now().strftime('%H:%M:%S')}"
                            ),
                            "color": det.color if det.is_threat else (0, 120, 255),
                            "until": time.monotonic() + 7.0,
                        }
                    self.notifier.trigger_alarm(critical=det.is_threat)
                    zone_suffix = f" in zone '{zone_name}'" if zone_name else ""
                    msg = (
                        f"{'Threat' if det.is_threat else 'Restricted zone'} detected on "
                        f"{self.cam_name}{zone_suffix}: "
                        f"{det.label} ({det.confidence * 100:.1f}%)"
                    )
                    self.notifier.send_alert(
                        banner_title,
                        msg,
                        critical=det.is_threat,
                        snap=frame,
                        severity=effective_sev,
                        alert_type=alert_kind,
                    )

            face_tick += 1
            faces: list[tuple] = []
            face_due = (
                config.BIOMETRICS_ENABLED
                and face_tick % config.FACE_RECOGNITION_INTERVAL == 0
            )
            if face_due:
                try:
                    faces = self.face_registry.recognize(frame)
                except Exception as exc:
                    logger.error("Face recognition error on %s: %s", self.cam_name, exc)
                    faces = []
                # Re-verify privacy version & schedule after face recognition before alerts/snaps
                with self._state_lock:
                    post_face_priv = self._privacy_version
                    post_face_sched = self._settings.get("monitoring_schedule")
                if (
                    not self._enabled_event.is_set()
                    or post_face_priv != start_priv_ver
                    or not is_schedule_active(post_face_sched)
                ):
                    continue
                for (_t, _r, _b, _l, name, _col, level) in faces:
                    if not self.cooldowns.allow(f"f_{name}_{level}_{self.cam_name}"):
                        continue
                    norm_level = (level or "unknown").lower()
                    if name in ("UNKNOWN", "UNVERIFIED"):
                        sev, lbl = "HIGH", "intruder"
                    elif norm_level in WATCHLIST_LEVELS:
                        sev, lbl = "CRITICAL", norm_level
                    elif norm_level == "watchlist":
                        sev, lbl = "HIGH", "watchlist"
                    else:
                        sev, lbl = "MEDIUM", name
                    self._record_alert(
                        lbl,
                        100.0,
                        "face",
                        sev,
                        frame=frame,
                        person_name=name,
                        save_snap=(sev in ("CRITICAL", "HIGH")),
                    )
                    if sev in ("CRITICAL", "HIGH"):
                        is_crit = sev == "CRITICAL"
                        banner_col = (0, 0, 255) if is_crit else (0, 140, 255)
                        with self._state_lock:
                            self._banner = {
                                "text": f"{lbl.upper()}: {name}",
                                "sub": f"{self.cam_name} {datetime.now().strftime('%H:%M:%S')}",
                                "color": banner_col,
                                "until": time.monotonic() + 7.0,
                            }
                        self.notifier.trigger_alarm(critical=is_crit)
                        self.notifier.send_alert(
                            f"FACE ALERT ({sev}): {name}",
                            f"Face event ({lbl}) for {name} on {self.cam_name}",
                            critical=is_crit,
                            snap=frame,
                            severity=sev,
                            alert_type="face",
                        )

            with self._state_lock:
                final_priv_ver = self._privacy_version
            if final_priv_ver != start_priv_ver:
                continue
            with self._ai_lock:
                if self._enabled_event.is_set():
                    self._det_cache = dets
                    if face_due:
                        self._face_cache = faces

    def _draw_overlays(
        self,
        frame: Any,
        dets: list[Detection],
        faces: list[tuple],
        night: bool,
        motion: bool,
    ) -> Any:
        person_count = 0
        threat_active = False
        for det in dets:
            if det.label == config.PERSON_CLASS:
                person_count += 1
            if det.is_threat:
                threat_active = True
            cv2.rectangle(
                frame, (det.x1, det.y1), (det.x2, det.y2), det.color, 3 if det.is_threat else 2
            )
            tag = f"{det.label.upper()} {det.confidence * 100:.0f}%"
            (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
            cv2.rectangle(
                frame, (det.x1, max(0, det.y1 - th - 10)), (det.x1 + tw + 8, det.y1), det.color, -1
            )
            cv2.putText(
                frame,
                tag,
                (det.x1 + 4, max(12, det.y1 - 5)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 255, 255),
                1,
            )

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
                (165, 26),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.48,
                (0, 0, 255) if threat_active else (0, 120, 255),
                1,
            )
        cv2.putText(
            frame,
            f"{self.fps:.0f}FPS {datetime.now().strftime('%H:%M:%S')}",
            (max(8, w - 165), 26),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.48,
            (180, 180, 180),
            1,
        )
        cv2.rectangle(frame, (0, h - 22), (w, h), (0, 0, 0), -1)
        cv2.putText(
            frame, self.cam_name, (8, h - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (120, 160, 200), 1
        )

        with self._state_lock:
            banner = dict(self._banner)
        if banner and time.monotonic() <= banner.get("until", 0.0):
            bw, bh = 295, 58
            bx, by = max(8, w - bw - 10), 44
            cv2.rectangle(frame, (bx, by), (bx + bw, by + bh), banner["color"], -1)
            cv2.putText(
                frame,
                banner["text"],
                (bx + 10, by + 22),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.58,
                (255, 255, 255),
                2,
            )
            cv2.putText(
                frame,
                banner.get("sub", ""),
                (bx + 10, by + 44),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                (235, 235, 235),
                1,
            )
        return frame

    def _capture_loop(self) -> None:
        cap = None
        backoff = max(0.2, float(config.CAMERA_RECONNECT_DELAY))
        frame_n = 0
        fps_count = 0
        fps_tick = time.monotonic()
        last_ai_submit = 0.0

        try:
            while not self._stop_event.is_set():
                try:
                    if not self._enabled_event.is_set():
                        if cap is not None:
                            cap.release()
                            cap = None
                        self.recorder.close()
                        self._clear_ai_state()
                        with self._state_lock:
                            self.latest_jpeg = None
                            self.fps = 0.0
                        self._set_status("deactivated", None)
                        self._stop_event.wait(0.2)
                        continue

                    if cap is None:
                        self._set_status(
                            "reconnecting" if self.reconnect_attempts > 0 else "connecting",
                            None,
                        )
                        cap = self._open_capture()
                        if cap is None:
                            with self._state_lock:
                                self.reconnect_attempts += 1
                            if self._enabled_event.is_set():
                                self._set_status("offline", "Unable to open camera source")
                            self._stop_event.wait(backoff)
                            backoff = min(backoff * 1.5, 15.0)
                            continue
                        if not self._enabled_event.is_set():
                            cap.release()
                            cap = None
                            continue
                        backoff = max(0.2, float(config.CAMERA_RECONNECT_DELAY))
                        with self._state_lock:
                            self.reconnect_attempts = 0
                        self._set_status("online", None)

                    ok, frame = cap.read()
                    if not ok or frame is None:
                        logger.warning("Frame read failed on %s; reconnecting.", self.cam_name)
                        self.recorder.close()
                        self._clear_ai_state()
                        with self._state_lock:
                            self.latest_jpeg = None
                            self.reconnect_attempts += 1
                        cap.release()
                        cap = None
                        if self._enabled_event.is_set():
                            self._set_status("reconnecting", "Stream read interrupted")
                        self._stop_event.wait(backoff)
                        backoff = min(backoff * 1.5, 15.0)
                        continue

                    settings_snap, zones_snap, frame_priv_ver, zones_ok = self._snapshot_config()
                    if not zones_ok:
                        # Fail closed: never emit unmasked frames when zone DB read failed
                        try:
                            reloaded_zones = db.list_zones(camera_name=self.cam_name)
                            self.reload_config(zones=reloaded_zones)
                            settings_snap, zones_snap, frame_priv_ver, zones_ok = (
                                self._snapshot_config()
                            )
                        except sqlite3.Error:
                            self.recorder.close()
                            with self._state_lock:
                                self.latest_jpeg = None
                            self._set_status("offline", "Zone policy unavailable (fail-closed)")
                            self._stop_event.wait(1.0)
                            continue

                    reconnect_base = max(
                        0.2,
                        float(
                            settings_snap.get(
                                "reconnect_delay", config.CAMERA_RECONNECT_DELAY
                            )
                        ),
                    )
                    # CRITICAL PRIVACY INVARIANT: apply privacy masks BEFORE motion, AI,
                    # recording, snapshots, analytics, or MJPEG streaming.
                    frame = apply_privacy_masks(frame, zones_snap)

                    frame_n += 1
                    fps_count += 1
                    now = time.monotonic()
                    if now - fps_tick >= 1.0:
                        with self._state_lock:
                            self.fps = float(fps_count) / max(0.001, now - fps_tick)
                        fps_count = 0
                        fps_tick = now

                    monitoring_active = is_schedule_active(
                        settings_snap.get("monitoring_schedule")
                    )
                    recording_active = is_schedule_active(
                        settings_snap.get("recording_schedule")
                    )
                    allowed_cats = set(settings_snap.get("detection_categories") or [])
                    check_motion = (
                        monitoring_active
                        and ("motion" in allowed_cats)
                        and (frame_n % config.MOTION_CHECK_INTERVAL == 0)
                    )
                    frame, night, motion = self.enhancer.process(
                        frame,
                        check_motion=check_motion,
                        motion_sensitivity=float(settings_snap.get("motion_sensitivity", 0.5)),
                    )
                    # Abort frame publication if privacy masks changed mid-frame
                    with self._state_lock:
                        if self._privacy_version != frame_priv_ver:
                            continue

                    if motion and self.cooldowns.allow(f"m_{self.cam_name}"):
                        self._record_alert("motion", 100.0, "motion", "LOW", frame=frame)

                    ai_interval = 1.0 / max(1, int(config.AI_TARGET_FPS))
                    due_ai = (
                        monitoring_active
                        and frame_n % config.AI_SUBMIT_INTERVAL == 0
                        and (now - last_ai_submit) >= ai_interval
                    )
                    if due_ai:
                        with self._ai_lock:
                            if self._ai_frame_in is None:
                                self._ai_frame_in = (frame_priv_ver, frame.copy())
                                last_ai_submit = now

                    with self._ai_lock:
                        dets = list(self._det_cache) if monitoring_active else []
                        faces = list(self._face_cache) if monitoring_active else []

                    if recording_active:
                        for det in dets:
                            if det.is_threat:
                                self.recorder.start(
                                    frame, det.label, privacy_version=frame_priv_ver
                                )
                        for (_t, _r, _b, _l, name, _col, level) in faces:
                            if name in ("UNKNOWN", "UNVERIFIED") or level in WATCHLIST_LEVELS:
                                self.recorder.start(
                                    frame, "intruder", privacy_version=frame_priv_ver
                                )

                        if self.recorder.continuous:
                            self.recorder.ensure_continuous(
                                frame, privacy_version=frame_priv_ver
                            )
                            self.recorder.write(frame, privacy_version=frame_priv_ver)
                        elif self.recorder.record_on_detection:
                            self.recorder.write(frame, privacy_version=frame_priv_ver)
                    elif self.recorder.is_recording():
                        self.recorder.close()

                    frame = draw_zone_overlays(frame, zones_snap)
                    frame = self._draw_overlays(frame, dets, faces, night, motion)
                    backoff = reconnect_base
                    encode_res = (
                        cv2.resize(frame, (config.FRAME_WIDTH, config.FRAME_HEIGHT))
                        if frame.shape[1] > config.FRAME_WIDTH
                        else frame
                    )
                    enc_ok, jpeg = cv2.imencode(
                        ".jpg", encode_res, [cv2.IMWRITE_JPEG_QUALITY, config.STREAM_JPEG_QUALITY]
                    )
                    if enc_ok:
                        with self._state_lock:
                            if self._privacy_version == frame_priv_ver:
                                self.latest_jpeg = jpeg.tobytes()
                except Exception as exc:
                    logger.exception("Capture loop error on %s: %s", self.cam_name, exc)
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception as rel_exc:
                            logger.debug("Capture release error on %s: %s", self.cam_name, rel_exc)
                        cap = None
                    self.recorder.close()
                    self._clear_ai_state()
                    with self._state_lock:
                        self.latest_jpeg = None
                        self.reconnect_attempts += 1
                    if self._enabled_event.is_set():
                        self._set_status("reconnecting", "Capture loop error")
                    self._stop_event.wait(backoff)
                    backoff = min(backoff * 1.5, 15.0)
        finally:
            if cap is not None:
                cap.release()
            self.recorder.close()
            self._clear_ai_state()
            with self._state_lock:
                self.latest_jpeg = None
            self._set_status("offline", None)


class CameraManager:
    """Coordinates multiple CameraWorker instances with DB-backed enable/disable sync."""

    def __init__(
        self,
        cameras_cfg: list[dict[str, Any]] | None = None,
        model_manager: ModelManager | None = None,
        face_registry: FaceRegistry | None = None,
        notifier: NotificationWorker | None = None,
        bus: EventBus = default_event_bus,
        capture_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self.cameras_cfg = list(cameras_cfg if cameras_cfg is not None else config.CAMERAS)
        self.model_manager = model_manager or ModelManager()
        self.face_registry = face_registry or FaceRegistry()
        self.notifier = notifier or NotificationWorker()
        self.cooldowns = CooldownTracker()
        self.bus = bus
        self._capture_factory = capture_factory
        self._workers: dict[str, CameraWorker] = {}
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stopped = False
        self._sync_stop = threading.Event()
        self._sync_thread: threading.Thread | None = None

    def initialize(self) -> None:
        db.sync_configured_cameras(self.cameras_cfg)
        db_rows = db.get_cameras()
        with self._lock:
            for db_row in db_rows:
                name = str(db_row["name"])
                raw_src, cam_type = db.get_camera_runtime_source(name)
                if raw_src is None:
                    continue
                merged = {
                    "id": raw_src,
                    "name": name,
                    "type": cam_type,
                    "enabled": bool(db_row["enabled"]),
                    "settings": db_row.get("settings") or {},
                }
                self._workers[name] = CameraWorker(
                    merged,
                    model_manager=self.model_manager,
                    face_registry=self.face_registry,
                    notifier=self.notifier,
                    cooldowns=self.cooldowns,
                    bus=self.bus,
                    capture_factory=self._capture_factory,
                )

    def reload_camera_config(self, cam_name: str) -> None:
        """Hot-reload settings and zones for an existing worker."""
        with self._lifecycle_lock:
            try:
                row = db.get_camera_by_name(cam_name)
                zones = db.list_zones(camera_name=cam_name)
            except sqlite3.Error as exc:
                logger.error("Failed reloading camera config for %s: %s", cam_name, exc)
                return
            with self._lock:
                worker = self._workers.get(cam_name)
            if worker is not None and row is not None:
                worker.reload_config(settings=row.get("settings"), zones=zones)

    def add_or_update_camera(self, cam_name: str, old_name: str | None = None) -> None:
        """Live add, reconfigure, or rename a camera worker from DB state safely."""
        with self._lifecycle_lock:
            if self._stopped:
                return
            row = db.get_camera_by_name(cam_name)
            if row is None:
                return
            raw_src, cam_type = db.get_camera_runtime_source(cam_name)
            if raw_src is None:
                return
            zones = db.list_zones(camera_name=cam_name)

            displaced: list[CameraWorker] = []
            reused_worker: CameraWorker | None = None
            with self._lock:
                if old_name and old_name != cam_name:
                    old_w = self._workers.pop(old_name, None)
                    if old_w is not None:
                        displaced.append(old_w)
                existing = self._workers.get(cam_name)
                if (
                    existing is not None
                    and existing.source == raw_src
                    and existing.cam_type == cam_type
                ):
                    reused_worker = existing
                elif existing is not None:
                    displaced.append(self._workers.pop(cam_name))

            for old_w in displaced:
                old_w.stop(timeout=3.0)

            if reused_worker is not None:
                reused_worker.reload_config(settings=row.get("settings"), zones=zones)
                reused_worker.set_enabled(bool(row["enabled"]), persist=False)
                return

            worker = CameraWorker(
                {
                    "id": raw_src,
                    "name": cam_name,
                    "type": cam_type,
                    "enabled": bool(row["enabled"]),
                    "settings": row.get("settings") or {},
                },
                model_manager=self.model_manager,
                face_registry=self.face_registry,
                notifier=self.notifier,
                cooldowns=self.cooldowns,
                bus=self.bus,
                capture_factory=self._capture_factory,
            )
            should_start = False
            with self._lock:
                if not self._stopped:
                    self._workers[cam_name] = worker
                    should_start = (
                        self._sync_thread is not None and self._sync_thread.is_alive()
                    )
            if should_start:
                worker.start()

    def remove_camera(self, cam_name: str) -> None:
        with self._lifecycle_lock:
            with self._lock:
                worker = self._workers.pop(cam_name, None)
            if worker is not None:
                worker.stop(timeout=3.0)

    def start_all(self) -> None:
        with self._lifecycle_lock:
            self._stopped = False
            if not self._workers:
                self.initialize()
            with self._lock:
                workers = list(self._workers.values())
            for worker in workers:
                worker.start()
            if not (self._sync_thread and self._sync_thread.is_alive()):
                self._sync_stop.clear()
                self._sync_thread = threading.Thread(
                    target=self._db_sync_loop, name="sentinel-cam-sync", daemon=True
                )
                self._sync_thread.start()

    def _db_sync_loop(self) -> None:
        tick = 0
        while not self._sync_stop.wait(1.0):
            tick += 1
            self.sync_enabled_states_from_db(sync_zones=(tick % 3 == 0))

    def sync_enabled_states_from_db(self, sync_zones: bool = False) -> None:
        try:
            rows = db.get_cameras()
            all_zones = db.list_zones() if sync_zones else None
        except sqlite3.Error:
            return
        zones_by_cam: dict[str, list[dict[str, Any]]] = {}
        if all_zones is not None:
            for z in all_zones:
                zones_by_cam.setdefault(str(z["camera_name"]), []).append(z)
        updates: list[
            tuple[CameraWorker, bool, dict[str, Any] | None, list[dict[str, Any]] | None]
        ] = []
        with self._lock:
            for row in rows:
                worker = self._workers.get(row["name"])
                if worker is None:
                    continue
                desired = bool(row["enabled"])
                cam_zones = zones_by_cam.get(row["name"], []) if all_zones is not None else None
                if worker.is_enabled() != desired or sync_zones:
                    updates.append((worker, desired, row.get("settings"), cam_zones))
        for worker, desired, cam_settings, cam_zones in updates:
            if sync_zones:
                worker.reload_config(settings=cam_settings, zones=cam_zones)
            if worker.is_enabled() != desired:
                worker.set_enabled(desired, persist=False)

    def set_camera_enabled(self, cam_name: str, enabled: bool) -> bool:
        updated = db.set_camera_enabled(cam_name, enabled)
        with self._lock:
            worker = self._workers.get(cam_name)
        if worker is not None:
            worker.set_enabled(enabled)
            return True
        return updated

    def get_latest_frame(self, cam_name: str) -> bytes | None:
        with self._lock:
            worker = self._workers.get(cam_name)
        return worker.get_latest_frame() if worker is not None else None

    def has_camera(self, cam_name: str) -> bool:
        with self._lock:
            return cam_name in self._workers

    def active_recording_paths(self) -> list[str]:
        paths: list[str] = []
        with self._lock:
            workers = list(self._workers.values())
        for worker in workers:
            active = worker.recorder.active_filepath()
            if active:
                paths.append(active)
        return paths

    def camera_statuses(self) -> list[dict[str, Any]]:
        with self._lock:
            workers = list(self._workers.values())
        live_by_name = {w.cam_name: w.get_state() for w in workers}
        statuses = list(live_by_name.values())
        # Merge DB-only rows (e.g., cameras whose encrypted RTSP credentials failed decryption)
        # so admins can always inspect errors and update broken camera configs.
        try:
            for row in db.get_cameras():
                name = str(row.get("name") or "")
                if name and name not in live_by_name:
                    statuses.append(
                        {
                            "name": name,
                            "source": str(row.get("source") or ""),
                            "type": str(row.get("camera_type") or "webcam"),
                            "enabled": bool(row.get("enabled", False)),
                            "status": str(row.get("status") or "offline"),
                            "fps": 0.0,
                            "ai_fps": 0.0,
                            "recording": False,
                            "reconnect_attempts": 0,
                            "last_error": row.get("last_error"),
                            "settings": row.get("settings") or {},
                            "zone_count": 0,
                        }
                    )
        except sqlite3.Error:
            pass
        return statuses

    def stop_all(self) -> None:
        with self._lifecycle_lock:
            self._stopped = True
            self._sync_stop.set()
            if self._sync_thread and self._sync_thread.is_alive():
                self._sync_thread.join(timeout=2.0)
            with self._lock:
                workers = list(self._workers.values())
        for worker in workers:
            worker.stop()
