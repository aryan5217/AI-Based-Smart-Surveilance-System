"""Reliable video recording with startup-cached codec probe, dynamic FPS, and alert snapshots."""

from __future__ import annotations

from collections import deque
from datetime import datetime
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from typing import Any
import uuid

import cv2
import numpy as np

import config
import database as db

logger = logging.getLogger("sentinel.recorder")

_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_-]+")
_cached_codec_lock = threading.Lock()
_cached_codec: tuple[str, str, int] | None = None
_probe_failed_at: float = 0.0
_PROBE_RETRY_SEC = 30.0


def safe_stem(value: str, fallback: str = "cam") -> str:
    cleaned = _SAFE_STEM_RE.sub("_", (value or "").strip()).strip("_")
    return cleaned[:64] or fallback


def _video_writer_apis() -> list[int]:
    apis = [
        getattr(cv2, "CAP_MSMF", 0),
        getattr(cv2, "CAP_FFMPEG", 0),
        getattr(cv2, "CAP_ANY", 0),
    ]
    return list(dict.fromkeys(apis))


def _recording_codecs() -> list[tuple[str, str]]:
    seen: set[tuple[str, str]] = set()
    codecs: list[tuple[str, str]] = []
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


def probe_recording_codec(force_refresh: bool = False) -> tuple[str, str, int] | None:
    """Probe and cache the first working (codec, ext, api) once to avoid capture stalls."""
    global _cached_codec, _probe_failed_at
    with _cached_codec_lock:
        if _cached_codec is not None and not force_refresh:
            return _cached_codec
        if (
            not force_refresh
            and _probe_failed_at > 0.0
            and (time.monotonic() - _probe_failed_at) < _PROBE_RETRY_SEC
        ):
            return None

        test_frame = np.zeros((120, 160, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory(prefix="sentinel_codec_") as tmp_dir:
            for codec, ext in _recording_codecs():
                fourcc = cv2.VideoWriter_fourcc(*codec)
                for api in _video_writer_apis():
                    probe_path = os.path.join(tmp_dir, f"probe_{codec}{ext}")
                    writer = None
                    try:
                        try:
                            writer = cv2.VideoWriter(probe_path, api, fourcc, 15.0, (160, 120))
                        except TypeError:
                            writer = cv2.VideoWriter(probe_path, fourcc, 15.0, (160, 120))
                        if writer is not None and writer.isOpened():
                            writer.write(test_frame)
                            writer.release()
                            writer = None
                            if os.path.isfile(probe_path) and os.path.getsize(probe_path) > 0:
                                _cached_codec = (codec, ext, api)
                                _probe_failed_at = 0.0
                                logger.info(
                                    "Cached recording codec=%s ext=%s api=%s", codec, ext, api
                                )
                                return _cached_codec
                    except Exception as exc:
                        logger.debug("Codec probe skipped (%s/%s): %s", codec, api, exc)
                    finally:
                        if writer is not None:
                            writer.release()
        _probe_failed_at = time.monotonic()
        logger.error("No compatible OpenCV VideoWriter codec found during probe.")
        return None


def reset_codec_cache() -> None:
    global _cached_codec, _probe_failed_at
    with _cached_codec_lock:
        _cached_codec = None
        _probe_failed_at = 0.0


def save_alert_snapshot(frame: Any, cam_name: str, label: str) -> str | None:
    """Save a compressed JPEG snapshot strictly within SNAPSHOTS_DIR and return its basename."""
    if frame is None:
        return None
    real_base = os.path.realpath(config.SNAPSHOTS_DIR)
    os.makedirs(real_base, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
    nonce = uuid.uuid4().hex[:6]
    filename = f"{safe_stem(cam_name, 'cam')}_{safe_stem(label, 'event')}_{ts}_{nonce}.jpg"
    full_path = os.path.realpath(os.path.join(real_base, filename))
    try:
        if os.path.commonpath([real_base, full_path]) != real_base:
            return None
    except ValueError:
        return None
    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if not ok:
        return None
    try:
        with open(full_path, "wb") as fh:
            fh.write(encoded.tobytes())
        return filename
    except OSError as exc:
        logger.warning("Failed to save alert snapshot %s: %s", filename, exc)
        return None


class VideoRecorder:
    """Thread-safe segment recorder with dynamic FPS, cached codec, and safe DB indexing."""

    def __init__(
        self,
        cam_name: str,
        continuous: bool | None = None,
        record_on_detection: bool | None = None,
        segment_seconds: int | None = None,
    ) -> None:
        self.cam = cam_name
        self.safe_cam = safe_stem(cam_name, "cam")
        self.continuous = (
            bool(continuous)
            if continuous is not None
            else bool(getattr(config, "CONTINUOUS_RECORDING", False))
        )
        self.record_on_detection = (
            bool(record_on_detection)
            if record_on_detection is not None
            else bool(getattr(config, "RECORD_ON_DETECTION", True))
        )
        self.segment_seconds = max(
            1,
            int(
                segment_seconds
                if segment_seconds is not None
                else (getattr(config, "RECORD_SEGMENT_SECONDS", 120) or 120)
            ),
        )
        self._default_fps = float(max(1, int(getattr(config, "TARGET_FPS", 20) or 20)))
        self._measured_fps = self._default_fps
        self._frame_times: deque[float] = deque(maxlen=45)

        self._writer: Any = None
        self.path: str | None = None
        self.filename: str | None = None
        self.frame_size: tuple[int, int] | None = None
        self.codec: str | None = None
        self.started_at: str | None = None
        self.trigger: str = "auto"
        self.stop_at: float = 0.0
        self.segment_end_at: float = 0.0
        self.frames_written: int = 0
        self.last_footage_id: int | None = None
        self.last_filename: str | None = None
        self._stopped: bool = False
        self._privacy_version: int = 0

        prebuf_len = (
            max(1, int(self._default_fps * getattr(config, "RECORD_SECONDS_BEFORE", 0)))
            if (not self.continuous and self.record_on_detection)
            else 1
        )
        # Store JPEG-compressed bytes (~60-120 KB/frame vs ~2.6 MB raw BGR) to cut RAM ~25x
        self.prebuffer: deque[bytes] = deque(maxlen=prebuf_len)
        self._lock = threading.Lock()

    def _effective_fps(self) -> float:
        if len(self._frame_times) >= 5:
            elapsed = self._frame_times[-1] - self._frame_times[0]
            if elapsed > 0.1:
                measured = (len(self._frame_times) - 1) / elapsed
                self._measured_fps = round(max(5.0, min(60.0, measured)), 2)
        return self._measured_fps

    def active_filepath(self) -> str | None:
        with self._lock:
            return self.path if self._writer is not None else None

    def active_filename(self) -> str | None:
        with self._lock:
            return self.filename if self._writer is not None else self.last_filename

    def active_footage_ref(self) -> tuple[str | None, int | None]:
        """Return (filename, footage_id) without mixing active filename with a prior footage_id."""
        with self._lock:
            if self._writer is not None:
                return self.filename, None
            return self.last_filename, self.last_footage_id

    def is_recording(self) -> bool:
        with self._lock:
            return self._writer is not None

    def clear_prebuffer(self) -> None:
        """Flush buffered pre-event frames (e.g. immediately when privacy masks change)."""
        with self._lock:
            self.prebuffer.clear()

    def reset_for_privacy(self, new_version: int) -> None:
        """Atomically advance privacy version, clear prebuffer, and close any active clip."""
        with self._lock:
            if new_version > self._privacy_version:
                self._privacy_version = new_version
            self.prebuffer.clear()
            detached = self._detach_writer_locked()
        if detached is not None:
            self._finalize_writer(detached)

    def _open_writer_locked(self, frame: Any, tag: str, include_prebuffer: bool = True) -> Any:
        global _cached_codec, _probe_failed_at
        h, w = frame.shape[:2]
        w -= w % 2
        h -= h % 2
        if w <= 0 or h <= 0:
            return None

        safe_tag = safe_stem(tag, "auto")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
        real_base = os.path.realpath(config.FOOTAGE_DIR)
        os.makedirs(real_base, exist_ok=True)
        fps = self._effective_fps()

        cached = probe_recording_codec()
        if cached is None:
            with _cached_codec_lock:
                if _probe_failed_at > 0 and (time.monotonic() - _probe_failed_at) < 30.0:
                    return None
        candidates: list[tuple[str, str, int]] = []
        if cached is not None:
            candidates.append(cached)
        for codec, ext in _recording_codecs():
            for api in _video_writer_apis():
                triple = (codec, ext, api)
                if triple not in candidates:
                    candidates.append(triple)

        for codec, ext, api in candidates:
            nonce = uuid.uuid4().hex[:6]
            filename = f"{self.safe_cam}_{safe_tag}_{ts}_{nonce}{ext}"
            path = os.path.realpath(os.path.join(real_base, filename))
            try:
                if os.path.commonpath([real_base, path]) != real_base:
                    continue
            except ValueError:
                continue

            fourcc = cv2.VideoWriter_fourcc(*codec)
            writer = None
            succeeded = False
            try:
                try:
                    writer = cv2.VideoWriter(path, api, fourcc, fps, (w, h))
                except TypeError:
                    writer = cv2.VideoWriter(path, fourcc, fps, (w, h))
                if writer is not None and writer.isOpened():
                    self.path = path
                    self.filename = filename
                    self.frame_size = (w, h)
                    self.codec = codec
                    self.frames_written = 0
                    if include_prebuffer:
                        for buffered in self.prebuffer:
                            if isinstance(buffered, (bytes, bytearray)):
                                decoded = cv2.imdecode(
                                    np.frombuffer(buffered, dtype=np.uint8), cv2.IMREAD_COLOR
                                )
                                if decoded is None:
                                    continue
                                buf_frame = decoded
                            else:
                                buf_frame = buffered
                            resized = (
                                cv2.resize(buf_frame, (w, h))
                                if (buf_frame.shape[1], buf_frame.shape[0]) != (w, h)
                                else buf_frame
                            )
                            writer.write(resized)
                            self.frames_written += 1
                    succeeded = True
                    if cached != (codec, ext, api):
                        with _cached_codec_lock:
                            _cached_codec = (codec, ext, api)
                            _probe_failed_at = 0.0
                    logger.info(
                        "Recording started (%s @ %.1f FPS) -> %s", codec, fps, filename
                    )
                    return writer
            except Exception as exc:
                logger.warning("VideoWriter failed (%s/%s): %s", codec, api, exc)
            finally:
                if writer is not None and not succeeded:
                    writer.release()
                    self.path = None
                    self.filename = None
                    self.frame_size = None
                    self.codec = None
                    self.frames_written = 0
            try:
                if os.path.exists(path) and os.path.getsize(path) == 0:
                    os.remove(path)
            except OSError:
                pass

        logger.error("No compatible VideoWriter codec available for %s.", self.cam)
        return None

    def _detach_writer_locked(self) -> dict[str, Any] | None:
        if self._writer is None:
            return None
        state = {
            "writer": self._writer,
            "path": self.path,
            "filename": self.filename,
            "trigger": self.trigger,
            "started_at": self.started_at or "",
            "codec": self.codec,
            "frames_written": self.frames_written,
        }
        self._writer = None
        self.path = None
        self.filename = None
        self.frame_size = None
        self.codec = None
        self.started_at = None
        self.trigger = "auto"
        self.stop_at = 0.0
        self.segment_end_at = 0.0
        self.frames_written = 0
        return state

    def _finalize_writer(self, state: dict[str, Any] | None) -> int | None:
        """Release writer and index footage OUTSIDE self._lock to avoid stalling capture."""
        if state is None:
            return None
        writer = state["writer"]
        path = state["path"]
        filename = state["filename"]
        trigger = state["trigger"]
        started_at = state["started_at"]
        codec = state["codec"]
        frames_written = state["frames_written"]

        writer.release()
        try:
            raw_size = os.path.getsize(path) if path and os.path.exists(path) else 0
            size_kb = int(raw_size / 1024)
        except OSError:
            raw_size = 0
            size_kb = 0

        if raw_size == 0 or frames_written == 0:
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
            return None

        indexed_id: int | None = None
        try:
            indexed_id = db.index_footage(
                self.cam,
                filename or os.path.basename(path or ""),
                trigger,
                started_at,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                size_kb,
            )
        except sqlite3.Error as exc:
            logger.error("Failed to index recording %s: %s", filename, exc)
            with self._lock:
                self.last_footage_id = None
                self.last_filename = None
            return None

        with self._lock:
            self.last_footage_id = indexed_id
            self.last_filename = filename
        logger.info(
            "Saved recording %s (%d KB, %d frames, %s)",
            filename,
            size_kb,
            frames_written,
            codec,
        )
        return indexed_id

    def _start_writer_locked(
        self, frame: Any, tag: str, duration: float, include_prebuffer: bool = True
    ) -> bool:
        if self._stopped:
            return False
        self._writer = self._open_writer_locked(
            frame, tag, include_prebuffer=include_prebuffer
        )
        if self._writer is None:
            self.path = None
            self.filename = None
            self.frame_size = None
            self.codec = None
            self.segment_end_at = 0.0
            return False
        self.started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.trigger = tag or "auto"
        now = time.monotonic()
        self.stop_at = now + duration if (duration and not self.continuous) else 0.0
        self.segment_end_at = now + self.segment_seconds if self.continuous else 0.0
        return True

    def ensure_continuous(self, frame: Any, *, privacy_version: int | None = None) -> None:
        if not self.continuous:
            return
        with self._lock:
            if self._stopped or self._writer is not None:
                return
            if privacy_version is not None and privacy_version < self._privacy_version:
                return
            self._start_writer_locked(
                frame, "continuous", self.segment_seconds, include_prebuffer=False
            )

    def start(self, frame: Any, tag: str, *, privacy_version: int | None = None) -> None:
        if not (self.continuous or self.record_on_detection):
            return
        with self._lock:
            if self._stopped:
                return
            if privacy_version is not None and privacy_version < self._privacy_version:
                return
            if self._writer is not None:
                if tag and tag != "continuous" and self.trigger in ("auto", "continuous"):
                    self.trigger = tag
                if not self.continuous:
                    self.stop_at = time.monotonic() + config.RECORD_SECONDS_AFTER
                return
            self._start_writer_locked(
                frame,
                tag,
                config.RECORD_SECONDS_AFTER,
                include_prebuffer=True,
            )

    def write(self, frame: Any, *, privacy_version: int | None = None) -> None:
        now = time.monotonic()
        detached: dict[str, Any] | None = None
        should_rotate = False
        with self._lock:
            if self._stopped:
                return
            if privacy_version is not None and privacy_version < self._privacy_version:
                return
            self._frame_times.append(now)
            if self.frame_size is not None:
                w, h = self.frame_size
                rec_frame = (
                    cv2.resize(frame, (w, h))
                    if (frame.shape[1], frame.shape[0]) != (w, h)
                    else frame
                )
            else:
                h, w = frame.shape[:2]
                rec_frame = frame[: h - h % 2, : w - w % 2]

            if not self.continuous and self.record_on_detection:
                ok_enc, enc_buf = cv2.imencode(
                    ".jpg", rec_frame, [cv2.IMWRITE_JPEG_QUALITY, 80]
                )
                if ok_enc:
                    self.prebuffer.append(enc_buf.tobytes())

            if self._writer is None:
                return

            self._writer.write(rec_frame)
            self.frames_written += 1

            should_rotate = (
                self.continuous and self.segment_end_at > 0 and now >= self.segment_end_at
            )
            should_stop = (
                (not self.continuous) and self.stop_at > 0 and now >= self.stop_at
            )
            if should_rotate or should_stop:
                detached = self._detach_writer_locked()

        if detached is not None:
            self._finalize_writer(detached)
            if should_rotate:
                with self._lock:
                    if (
                        not self._stopped
                        and self._writer is None
                        and (
                            privacy_version is None
                            or privacy_version >= self._privacy_version
                        )
                    ):
                        self._start_writer_locked(
                            frame, "continuous", self.segment_seconds, include_prebuffer=False
                        )

    def close(self, permanent: bool = False) -> int | None:
        with self._lock:
            if permanent:
                self._stopped = True
            detached = self._detach_writer_locked()
        return self._finalize_writer(detached)
