"""Storage quota monitoring and automatic retention cleanup for footage and snapshots."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
import os
import shutil
import threading
import time
from typing import Any, Callable, Iterable

import config
import database as db

logger = logging.getLogger("sentinel.storage")

_VIDEO_EXTS = (".mp4", ".m4v", ".mov", ".webm")
_IMAGE_EXTS = (".jpg", ".jpeg", ".png")
_retention_lock = threading.Lock()
_usage_cache_lock = threading.Lock()
_usage_cache_key: tuple[str, str, str, float, int] | None = None
_usage_cache_ts: float = 0.0
_usage_cache_val: dict[str, Any] | None = None
_USAGE_CACHE_TTL_SEC = 10.0


def invalidate_storage_cache() -> None:
    global _usage_cache_val, _usage_cache_ts
    with _usage_cache_lock:
        _usage_cache_val = None
        _usage_cache_ts = 0.0


def _dir_size_and_count(directory: str, exts: tuple[str, ...]) -> tuple[int, int]:
    total_bytes = 0
    file_count = 0
    if not os.path.isdir(directory):
        return 0, 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.is_file(follow_symlinks=False):
                    continue
                if os.path.splitext(entry.name)[1].lower() not in exts:
                    continue
                try:
                    total_bytes += entry.stat(follow_symlinks=False).st_size
                    file_count += 1
                except OSError:
                    continue
    except OSError:
        return 0, 0
    return total_bytes, file_count


def get_storage_usage(*, force_refresh: bool = False) -> dict[str, Any]:
    """Return disk partition stats plus footage and snapshot quota usage (TTL-cached)."""
    global _usage_cache_key, _usage_cache_ts, _usage_cache_val
    cache_key = (
        os.path.abspath(config.DATA_DIR),
        os.path.abspath(config.FOOTAGE_DIR),
        os.path.abspath(config.SNAPSHOTS_DIR),
        float(config.MAX_FOOTAGE_DISK_GB),
        int(config.FOOTAGE_RETENTION_DAYS),
    )
    now = time.monotonic()
    if not force_refresh:
        with _usage_cache_lock:
            if (
                _usage_cache_val is not None
                and _usage_cache_key == cache_key
                and (now - _usage_cache_ts) < _USAGE_CACHE_TTL_SEC
            ):
                return dict(_usage_cache_val)

    os.makedirs(config.DATA_DIR, exist_ok=True)
    disk = shutil.disk_usage(config.DATA_DIR)
    footage_bytes, footage_count = _dir_size_and_count(config.FOOTAGE_DIR, _VIDEO_EXTS)
    snapshot_bytes, snapshot_count = _dir_size_and_count(config.SNAPSHOTS_DIR, _IMAGE_EXTS)
    quota_bytes = int(max(0.05, float(config.MAX_FOOTAGE_DISK_GB)) * (1024**3))
    quota_pct = round(min(100.0, (footage_bytes / quota_bytes) * 100.0), 1) if quota_bytes else 0.0
    result = {
        "disk_total_gb": round(disk.total / (1024**3), 2),
        "disk_used_gb": round(disk.used / (1024**3), 2),
        "disk_free_gb": round(disk.free / (1024**3), 2),
        "disk_used_pct": round((disk.used / disk.total) * 100.0, 1) if disk.total else 0.0,
        "footage_bytes": footage_bytes,
        "footage_mb": round(footage_bytes / (1024**2), 2),
        "footage_files": footage_count,
        "snapshot_bytes": snapshot_bytes,
        "snapshot_mb": round(snapshot_bytes / (1024**2), 2),
        "snapshot_files": snapshot_count,
        "quota_gb": round(float(config.MAX_FOOTAGE_DISK_GB), 2),
        "quota_used_pct": quota_pct,
        "retention_days": int(config.FOOTAGE_RETENTION_DAYS),
    }
    with _usage_cache_lock:
        _usage_cache_key = cache_key
        _usage_cache_ts = now
        _usage_cache_val = dict(result)
    return result


def _safe_within(base_dir: str, path: str, exts: tuple[str, ...]) -> str | None:
    real_base = os.path.realpath(base_dir)
    target = path if os.path.isabs(path) else os.path.join(real_base, path)
    if os.path.islink(target):
        return None
    real_target = os.path.realpath(target)
    try:
        if os.path.commonpath([real_base, real_target]) != real_base:
            return None
    except ValueError:
        return None
    if real_target == real_base:
        return None
    if os.path.splitext(real_target)[1].lower() not in exts:
        return None
    return real_target


def run_retention_sweep(
    active_files: Iterable[str] | Callable[[], Iterable[str]] | None = None,
    retention_days: int | None = None,
    max_footage_bytes: int | None = None,
    snapshot_retention_days: int | None = None,
    active_grace_sec: float = 0.0,
) -> dict[str, int]:
    """
    Serialized retention & quota sweep. Protects active recording files and cleans
    all matching SQLite footage rows without API pagination caps.
    """
    with _retention_lock:
        return _run_retention_sweep_locked(
            active_files=active_files,
            retention_days=retention_days,
            max_footage_bytes=max_footage_bytes,
            snapshot_retention_days=snapshot_retention_days,
            active_grace_sec=active_grace_sec,
        )


def _current_protected(
    active_files: Iterable[str] | Callable[[], Iterable[str]] | None,
) -> set[str]:
    if active_files is None:
        return set()
    items = active_files() if callable(active_files) else active_files
    return {os.path.realpath(p) for p in items if p}


def _run_retention_sweep_locked(
    active_files: Iterable[str] | Callable[[], Iterable[str]] | None = None,
    retention_days: int | None = None,
    max_footage_bytes: int | None = None,
    snapshot_retention_days: int | None = None,
    active_grace_sec: float = 0.0,
) -> dict[str, int]:
    protected = _current_protected(active_files)
    days_raw = retention_days if retention_days is not None else config.FOOTAGE_RETENTION_DAYS
    days = max(1, int(days_raw))
    snap_days = max(
        1,
        int(
            snapshot_retention_days
            if snapshot_retention_days is not None
            else config.SNAPSHOT_RETENTION_DAYS
        ),
    )
    quota_bytes = (
        int(max_footage_bytes)
        if max_footage_bytes is not None
        else int(max(0.05, float(config.MAX_FOOTAGE_DISK_GB)) * (1024**3))
    )

    now = datetime.now()
    now_ts = now.timestamp()
    footage_cutoff_ts = (now - timedelta(days=days)).timestamp()
    snapshot_cutoff_ts = (now - timedelta(days=snap_days)).timestamp()

    deleted_footage = 0
    deleted_snapshots = 0
    freed_bytes = 0

    # Read ALL footage rows (no 500-row API cap) so expired clips never leave DB orphans
    db_rows = db.get_all_footage_index()
    path_to_ids: dict[str, list[int]] = {}
    for row in db_rows:
        resolved = _safe_within(config.FOOTAGE_DIR, row.get("filepath") or "", _VIDEO_EXTS)
        if resolved:
            path_to_ids.setdefault(resolved, []).append(int(row["id"]))

    candidates: list[tuple[float, int, str]] = []
    if os.path.isdir(config.FOOTAGE_DIR):
        try:
            with os.scandir(config.FOOTAGE_DIR) as entries:
                for entry in entries:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    resolved = _safe_within(config.FOOTAGE_DIR, entry.path, _VIDEO_EXTS)
                    if not resolved or resolved in protected:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                        candidates.append((st.st_mtime, st.st_size, resolved))
                    except OSError:
                        continue
        except OSError as exc:
            logger.warning("Could not scan FOOTAGE_DIR: %s", exc)

    candidates.sort(key=lambda item: item[0])
    total_footage_bytes = sum(size for _, size, _ in candidates)

    for p in protected:
        if os.path.isfile(p):
            try:
                total_footage_bytes += os.path.getsize(p)
            except OSError:
                pass

    ids_to_prune: list[int] = []
    for mtime, size, resolved in candidates:
        expired = mtime < footage_cutoff_ts
        over_quota = total_footage_bytes > quota_bytes
        if not expired and not over_quota:
            continue
        if active_grace_sec > 0 and (now_ts - mtime) < active_grace_sec:
            continue
        # Re-check active recording callback immediately before unlinking
        if resolved in _current_protected(active_files):
            continue
        try:
            os.remove(resolved)
        except OSError as exc:
            logger.warning("Retention could not delete %s: %s", os.path.basename(resolved), exc)
            continue
        deleted_footage += 1
        freed_bytes += size
        total_footage_bytes = max(0, total_footage_bytes - size)
        ids_to_prune.extend(path_to_ids.get(resolved, []))

    if ids_to_prune:
        try:
            db.delete_footage_batch(ids_to_prune)
        except Exception as exc:
            logger.warning("Failed to batch-prune footage DB rows: %s", exc)
    invalidate_storage_cache()

    if os.path.isdir(config.SNAPSHOTS_DIR):
        try:
            with os.scandir(config.SNAPSHOTS_DIR) as entries:
                for entry in entries:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    resolved = _safe_within(config.SNAPSHOTS_DIR, entry.path, _IMAGE_EXTS)
                    if not resolved or resolved in protected:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if st.st_mtime < snapshot_cutoff_ts:
                            os.remove(resolved)
                            deleted_snapshots += 1
                            freed_bytes += st.st_size
                    except OSError:
                        continue
        except OSError as exc:
            logger.warning("Could not scan SNAPSHOTS_DIR: %s", exc)

    result = {
        "deleted_footage": deleted_footage,
        "deleted_snapshots": deleted_snapshots,
        "freed_bytes": freed_bytes,
    }
    if deleted_footage or deleted_snapshots:
        logger.info(
            "Retention sweep removed %d footage, %d snapshots (freed %.2f MB)",
            deleted_footage,
            deleted_snapshots,
            freed_bytes / (1024**2),
        )
    return result


class RetentionScheduler:
    """Background daemon that periodically enforces storage retention quotas."""

    def __init__(
        self,
        get_active_files: Callable[[], Iterable[str]] | None = None,
        interval_sec: int | None = None,
    ) -> None:
        self._get_active_files = get_active_files or (lambda: ())
        self._interval_sec = max(
            5, int(interval_sec or getattr(config, "RETENTION_CHECK_INTERVAL_SEC", 300))
        )
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="sentinel-retention", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.wait(self._interval_sec):
            try:
                run_retention_sweep(active_files=self._get_active_files)
            except Exception as exc:
                logger.error("Retention sweep failed: %s", exc)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
