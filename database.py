"""
============================================================
  SENTINEL AI — SURVEILLANCE SYSTEM
  database.py — SQLite Database Layer
  Handles: alerts, face registry, footage index, sessions, audit logs
============================================================
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import hashlib
import math
import os
import secrets
import sqlite3
from typing import Any, Iterator

import config

DB_PATH = config.DB_PATH
MAX_ALERTS_IN_DB = config.MAX_ALERTS_IN_DB


def _local_now() -> datetime:
    return datetime.now()


def _hash_sid(sid: str) -> str:
    return hashlib.sha256(sid.encode("utf-8")).hexdigest()


def _fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y%m%d_%H%M%S"):
        try:
            return datetime.strptime(value, fmt)
        except (TypeError, ValueError):
            continue
    return None


def get_conn() -> sqlite3.Connection:
    """Return a configured SQLite connection with safe directory creation."""
    parent_dir = os.path.dirname(os.path.abspath(DB_PATH))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    timeout_sec = getattr(config, "DB_TIMEOUT_SEC", 30)
    conn = sqlite3.connect(DB_PATH, timeout=timeout_sec)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={int(timeout_sec * 1000)}")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.OperationalError:
            pass
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def db_connection() -> Iterator[sqlite3.Connection]:
    """Transaction-safe SQLite connection context manager that never leaks handles."""
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _limit(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(1, min(parsed, getattr(config, "MAX_API_LIMIT", 500)))


def _safe_offset(value: Any) -> int:
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(parsed, 1_000_000))


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def init_db() -> None:
    """Create all required tables and indexes if they do not exist."""
    with db_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.OperationalError:
            pass

        # Alerts table
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS alerts (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                camera_name   TEXT    NOT NULL,
                label         TEXT    NOT NULL,
                confidence    REAL    DEFAULT 0,
                alert_type    TEXT    NOT NULL,
                severity      TEXT    NOT NULL,
                person_name   TEXT,
                plate_text    TEXT,
                footage_path  TEXT,
                snapshot_path TEXT,
                footage_id    INTEGER,
                timestamp     TEXT    NOT NULL,
                acknowledged  INTEGER DEFAULT 0
            )
            """
        )

        # Safe additive column migrations for pre-existing databases
        existing_alert_cols = {
            row["name"] for row in cur.execute("PRAGMA table_info(alerts)").fetchall()
        }
        if "snapshot_path" not in existing_alert_cols:
            cur.execute("ALTER TABLE alerts ADD COLUMN snapshot_path TEXT")
        if "footage_id" not in existing_alert_cols:
            cur.execute("ALTER TABLE alerts ADD COLUMN footage_id INTEGER")

        # Cameras registry (persisted backend enable/disable + live telemetry)
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS cameras (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                name          TEXT    NOT NULL UNIQUE,
                source        TEXT    NOT NULL,
                camera_type   TEXT    DEFAULT 'webcam',
                enabled       INTEGER DEFAULT 1,
                status        TEXT    DEFAULT 'offline',
                fps           REAL    DEFAULT 0,
                ai_fps        REAL    DEFAULT 0,
                last_frame_at TEXT,
                last_error    TEXT,
                updated_at    TEXT    NOT NULL
            )
            """
        )

        # Engine / component heartbeat table
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS system_heartbeat (
                component   TEXT PRIMARY KEY,
                status      TEXT NOT NULL,
                pid         INTEGER,
                fps         REAL DEFAULT 0,
                ai_fps      REAL DEFAULT 0,
                models_json TEXT,
                updated_at  TEXT NOT NULL
            )
            """
        )

        # Known faces registry
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS known_faces (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                name         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
                image_path   TEXT    NOT NULL,
                added_on     TEXT    NOT NULL,
                access_level TEXT    DEFAULT 'authorized'
            )
            """
        )

        # Footage index
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS footage (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                camera_name TEXT,
                filepath    TEXT    NOT NULL,
                trigger     TEXT,
                started_at  TEXT,
                ended_at    TEXT,
                size_kb     INTEGER DEFAULT 0
            )
            """
        )

        # Server-side revocable admin sessions
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                sid        TEXT PRIMARY KEY,
                admin_id   TEXT NOT NULL,
                csrf_token TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                revoked    INTEGER DEFAULT 0
            )
            """
        )

        # Security audit log
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_log (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp  TEXT NOT NULL,
                actor      TEXT,
                ip_address TEXT,
                action     TEXT NOT NULL,
                resource   TEXT,
                outcome    TEXT NOT NULL,
                detail     TEXT
            )
            """
        )

        for stmt in (
            "CREATE INDEX IF NOT EXISTS idx_alerts_severity ON alerts(severity)",
            "CREATE INDEX IF NOT EXISTS idx_alerts_ack ON alerts(acknowledged)",
            "CREATE INDEX IF NOT EXISTS idx_alerts_time ON alerts(timestamp)",
            "CREATE INDEX IF NOT EXISTS idx_alerts_type_label ON alerts(alert_type, label)",
            "CREATE INDEX IF NOT EXISTS idx_faces_name ON known_faces(name COLLATE NOCASE)",
            "CREATE INDEX IF NOT EXISTS idx_footage_ended ON footage(ended_at)",
            "CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at)",
            "CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_log(timestamp)",
        ):
            try:
                cur.execute(stmt)
            except sqlite3.OperationalError:
                pass


# ── SESSIONS ─────────────────────────────────────────────────

def create_session(admin_id: str, lifetime_minutes: int | None = None) -> dict[str, str]:
    """Create a revocable server-side session with an associated CSRF token."""
    ttl = lifetime_minutes or getattr(config, "SESSION_LIFETIME_MINUTES", 60)
    now = _local_now()
    expires = now + timedelta(minutes=max(1, int(ttl)))
    sid = secrets.token_urlsafe(32)
    sid_hash = _hash_sid(sid)
    csrf_token = secrets.token_urlsafe(32)

    with db_connection() as conn:
        # Opportunistically clean up expired sessions
        conn.execute("DELETE FROM sessions WHERE expires_at < ? OR revoked = 1", (_fmt_dt(now),))
        conn.execute(
            """
            INSERT INTO sessions (sid, admin_id, csrf_token, created_at, expires_at, revoked)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (sid_hash, admin_id, csrf_token, _fmt_dt(now), _fmt_dt(expires)),
        )
    return {
        "sid": sid,
        "admin_id": admin_id,
        "csrf_token": csrf_token,
        "expires_at": _fmt_dt(expires),
    }


def get_active_session(sid: str | None) -> dict[str, Any] | None:
    """Return active non-revoked, non-expired session record or None."""
    if not sid or not isinstance(sid, str):
        return None
    now_str = _fmt_dt(_local_now())
    sid_hash = _hash_sid(sid)
    with db_connection() as conn:
        row = conn.execute(
            """
            SELECT sid, admin_id, csrf_token, created_at, expires_at
            FROM sessions
            WHERE sid = ? AND revoked = 0 AND expires_at > ?
            """,
            (sid_hash, now_str),
        ).fetchone()
    return dict(row) if row else None


def revoke_session(sid: str | None) -> None:
    """Revoke an existing server-side session immediately."""
    if not sid or not isinstance(sid, str):
        return
    with db_connection() as conn:
        conn.execute("UPDATE sessions SET revoked = 1 WHERE sid = ?", (_hash_sid(sid),))


# ── SECURITY AUDIT LOG ───────────────────────────────────────

def record_audit_event(
    action: str,
    outcome: str,
    actor: str | None = None,
    ip_address: str | None = None,
    resource: str | None = None,
    detail: str | None = None,
) -> None:
    """Persist a structured security audit event with bounded retention."""
    max_rows = getattr(config, "MAX_AUDIT_LOG_ROWS", 20000)
    with db_connection() as conn:
        conn.execute(
            """
            INSERT INTO audit_log (timestamp, actor, ip_address, action, resource, outcome, detail)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _fmt_dt(_local_now()),
                (actor or "")[:120] or None,
                (ip_address or "")[:64] or None,
                (action or "unknown")[:80],
                (resource or "")[:200] or None,
                (outcome or "info")[:40],
                (detail or "")[:400] or None,
            ),
        )
        total = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        if total > max_rows:
            conn.execute(
                """
                DELETE FROM audit_log WHERE id IN (
                    SELECT id FROM audit_log ORDER BY id ASC LIMIT ?
                )
                """,
                (total - max_rows,),
            )


def get_audit_logs(limit: int = 100) -> list[dict[str, Any]]:
    limit = _limit(limit, 100)
    with db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


# ── ALERT OPERATIONS ─────────────────────────────────────────

def insert_alert(
    camera_name: str,
    label: str,
    confidence: float,
    alert_type: str,
    severity: str,
    person_name: str | None = None,
    plate_text: str | None = None,
    footage_path: str | None = None,
    snapshot_path: str | None = None,
    footage_id: int | None = None,
) -> int:
    try:
        parsed_conf = float(confidence)
        if not math.isfinite(parsed_conf):
            parsed_conf = 0.0
        conf_val = round(max(0.0, min(100.0, parsed_conf)), 1)
    except (TypeError, ValueError):
        conf_val = 0.0

    norm_sev = (severity or "LOW").strip().upper()
    if norm_sev not in config.VALID_SEVERITIES:
        norm_sev = "LOW"

    norm_type = (alert_type or "detection").strip().lower()
    if norm_type not in config.VALID_ALERT_TYPES:
        norm_type = "detection"

    clean_person = (
        person_name.strip()[:120]
        if isinstance(person_name, str) and person_name.strip()
        else None
    )
    clean_plate = (
        plate_text.strip()[:40]
        if isinstance(plate_text, str) and plate_text.strip()
        else None
    )
    clean_footage = (
        os.path.basename(footage_path.strip())[:260]
        if isinstance(footage_path, str) and footage_path.strip()
        else None
    )
    clean_snapshot = (
        os.path.basename(snapshot_path.strip())[:200]
        if isinstance(snapshot_path, str) and snapshot_path.strip()
        else None
    )
    clean_footage_id = int(footage_id) if footage_id is not None else None

    with db_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO alerts
              (camera_name, label, confidence, alert_type, severity,
               person_name, plate_text, footage_path, snapshot_path, footage_id, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (camera_name or "CAM-01").strip()[:120],
                (label or "unknown").strip()[:80],
                conf_val,
                norm_type,
                norm_sev,
                clean_person,
                clean_plate,
                clean_footage,
                clean_snapshot,
                clean_footage_id,
                _fmt_dt(_local_now()),
            ),
        )
        new_id = int(cur.lastrowid or 0)

        # Protect CRITICAL and HIGH alerts from eviction by LOW/MEDIUM floods inside the same txn.
        count = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
        if count > MAX_ALERTS_IN_DB:
            excess = count - MAX_ALERTS_IN_DB
            conn.execute(
                """
                DELETE FROM alerts WHERE id IN (
                    SELECT id FROM alerts
                    ORDER BY
                        CASE severity
                            WHEN 'LOW' THEN 0
                            WHEN 'MEDIUM' THEN 1
                            WHEN 'HIGH' THEN 2
                            WHEN 'CRITICAL' THEN 3
                            ELSE 0
                        END ASC,
                        id ASC
                    LIMIT ?
                )
                """,
                (excess,),
            )
    return new_id


def get_alerts(
    limit: int = 100,
    severity: str | None = None,
    unacknowledged_only: bool = False,
) -> list[dict[str, Any]]:
    rows, _total = query_alerts(
        limit=limit,
        offset=0,
        severity=severity,
        unacknowledged_only=unacknowledged_only,
    )
    return rows


def query_alerts(
    limit: int = 100,
    offset: int = 0,
    severity: str | None = None,
    unacknowledged_only: bool = False,
    search: str | None = None,
    camera_name: str | None = None,
    alert_type: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    limit = _limit(limit, 100)
    safe_offset = _safe_offset(offset)

    norm_sev: str | None = None
    if severity and severity.strip():
        norm_sev = severity.strip().upper()
        if norm_sev not in config.VALID_SEVERITIES:
            return [], 0

    norm_type: str | None = None
    if alert_type and alert_type.strip():
        norm_type = alert_type.strip().lower()
        if norm_type not in config.VALID_ALERT_TYPES:
            return [], 0

    cam_filter = camera_name.strip() if (camera_name and camera_name.strip()) else None
    from_filter = date_from.strip() if (date_from and date_from.strip()) else None
    to_filter: str | None = None
    if date_to and date_to.strip():
        to_val = date_to.strip()
        to_filter = f"{to_val} 23:59:59" if len(to_val) == 10 else to_val
    search_filter = (
        f"%{_escape_like(search.strip())}%" if (search and search.strip()) else None
    )
    unacked_flag = 1 if unacknowledged_only else 0

    filter_params = (
        norm_sev,
        norm_sev,
        unacked_flag,
        cam_filter,
        cam_filter,
        norm_type,
        norm_type,
        from_filter,
        from_filter,
        to_filter,
        to_filter,
        search_filter,
        search_filter,
        search_filter,
        search_filter,
    )
    with db_connection() as conn:
        total = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM alerts
                WHERE (? IS NULL OR severity = ?)
                  AND (? = 0 OR acknowledged = 0)
                  AND (? IS NULL OR camera_name = ?)
                  AND (? IS NULL OR alert_type = ?)
                  AND (? IS NULL OR timestamp >= ?)
                  AND (? IS NULL OR timestamp <= ?)
                  AND (
                      ? IS NULL
                      OR label LIKE ? ESCAPE '\\' COLLATE NOCASE
                      OR camera_name LIKE ? ESCAPE '\\' COLLATE NOCASE
                      OR COALESCE(person_name, '') LIKE ? ESCAPE '\\' COLLATE NOCASE
                  )
                """,
                filter_params,
            ).fetchone()[0]
        )
        rows = conn.execute(
            """
            SELECT * FROM alerts
            WHERE (? IS NULL OR severity = ?)
              AND (? = 0 OR acknowledged = 0)
              AND (? IS NULL OR camera_name = ?)
              AND (? IS NULL OR alert_type = ?)
              AND (? IS NULL OR timestamp >= ?)
              AND (? IS NULL OR timestamp <= ?)
              AND (
                  ? IS NULL
                  OR label LIKE ? ESCAPE '\\' COLLATE NOCASE
                  OR camera_name LIKE ? ESCAPE '\\' COLLATE NOCASE
                  OR COALESCE(person_name, '') LIKE ? ESCAPE '\\' COLLATE NOCASE
              )
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            (*filter_params, limit, safe_offset),
        ).fetchall()
    return [dict(r) for r in rows], total


def get_alert_by_id(alert_id: int) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
    return dict(row) if row else None


def get_stats() -> dict[str, Any]:
    with db_connection() as conn:
        agg = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN severity = 'CRITICAL' THEN 1 ELSE 0 END), 0) AS critical,
                COALESCE(SUM(CASE WHEN severity = 'HIGH' THEN 1 ELSE 0 END), 0) AS high,
                COALESCE(SUM(CASE WHEN label = 'person' THEN 1 ELSE 0 END), 0) AS persons,
                COALESCE(SUM(CASE WHEN alert_type = 'motion' THEN 1 ELSE 0 END), 0) AS motion,
                COALESCE(SUM(CASE WHEN acknowledged = 0 THEN 1 ELSE 0 END), 0) AS unacked
            FROM alerts
            """
        ).fetchone()
        last_row = conn.execute(
            "SELECT timestamp FROM alerts ORDER BY id DESC LIMIT 1"
        ).fetchone()

    return {
        "total": int(agg["total"]),
        "critical": int(agg["critical"]),
        "high": int(agg["high"]),
        "persons_detected": int(agg["persons"]),
        "motion_events": int(agg["motion"]),
        "unacknowledged": int(agg["unacked"]),
        "last_alert": last_row[0] if last_row else "None",
    }


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> float:
    if not intervals:
        return 0.0
    ordered = sorted(intervals, key=lambda pair: pair[0])
    total = 0.0
    cur_start, cur_end = ordered[0]
    for start, end in ordered[1:]:
        if start <= cur_end:
            if end > cur_end:
                cur_end = end
        else:
            total += (cur_end - cur_start).total_seconds()
            cur_start, cur_end = start, end
    total += (cur_end - cur_start).total_seconds()
    return total


def get_analytics(days: int = 14) -> dict[str, Any]:
    try:
        parsed_days = int(days) if days is not None else 14
    except (TypeError, ValueError):
        parsed_days = 14
    days = max(1, min(parsed_days if parsed_days > 0 else 14, 60))

    today = _local_now().date()
    start_date = today - timedelta(days=days - 1)
    day_keys = [(start_date + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]
    detections = dict.fromkeys(day_keys, 0)
    harmful = dict.fromkeys(day_keys, 0)
    unknown_faces = dict.fromkeys(day_keys, 0)
    watchlist = dict.fromkeys(day_keys, 0)
    day_cam_intervals: dict[str, dict[str, list[tuple[datetime, datetime]]]] = {
        k: {} for k in day_keys
    }

    start_str = f"{start_date.strftime('%Y-%m-%d')} 00:00:00"
    with db_connection() as conn:
        alert_rows = conn.execute(
            """
            SELECT label, alert_type, severity, person_name, timestamp
            FROM alerts
            WHERE timestamp >= ?
            """,
            (start_str,),
        ).fetchall()
        footage_rows = conn.execute(
            """
            SELECT camera_name, started_at, ended_at
            FROM footage
            WHERE ended_at >= ?
            """,
            (start_str,),
        ).fetchall()

    for row in alert_rows:
        dt = _parse_dt(row["timestamp"])
        if not dt:
            continue
        key = dt.strftime("%Y-%m-%d")
        if key not in detections:
            continue
        detections[key] += 1
        severity = (row["severity"] or "").upper()
        label = (row["label"] or "").lower()
        person_name = (row["person_name"] or "").upper()
        if severity in ("CRITICAL", "HIGH"):
            harmful[key] += 1
        if row["alert_type"] == "face" and (person_name == "UNKNOWN" or label == "intruder"):
            unknown_faces[key] += 1
        if label in ("criminal", "banned", "suspicious", "watchlist"):
            watchlist[key] += 1

    cameras_seen: set[str] = set()
    for row in footage_rows:
        start = _parse_dt(row["started_at"])
        end = _parse_dt(row["ended_at"])
        if not start or not end or end <= start:
            continue
        cam = (row["camera_name"] or "CAM-01").strip()
        cameras_seen.add(cam)
        cursor = max(start, datetime.combine(start_date, datetime.min.time()))
        while cursor < end:
            key = cursor.strftime("%Y-%m-%d")
            next_day = datetime.combine(cursor.date() + timedelta(days=1), datetime.min.time())
            segment_end = min(end, next_day)
            if key in day_cam_intervals and segment_end > cursor:
                day_cam_intervals[key].setdefault(cam, []).append((cursor, segment_end))
            cursor = segment_end

    camera_count = max(len(config.CAMERAS), len(cameras_seen), 1)
    uptime_pct: dict[str, float] = {}
    for key in day_keys:
        merged_seconds = sum(
            _merge_intervals(intervals) for intervals in day_cam_intervals[key].values()
        )
        uptime_pct[key] = min(100.0, round((merged_seconds / (86400.0 * camera_count)) * 100, 1))

    return {
        "labels": day_keys,
        "detections_per_day": [detections[k] for k in day_keys],
        "harmful_alerts": [harmful[k] for k in day_keys],
        "unknown_faces": [unknown_faces[k] for k in day_keys],
        "watchlist_alerts": [watchlist[k] for k in day_keys],
        "camera_uptime": [uptime_pct[k] for k in day_keys],
        "totals": {
            "detections": sum(detections.values()),
            "harmful": sum(harmful.values()),
            "unknown_faces": sum(unknown_faces.values()),
            "watchlist": sum(watchlist.values()),
            "avg_camera_uptime": (
                round(sum(uptime_pct.values()) / len(uptime_pct), 1) if uptime_pct else 0.0
            ),
        },
    }


def acknowledge_alert(alert_id: int) -> bool:
    with db_connection() as conn:
        cur = conn.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))
        return cur.rowcount > 0


def clear_alerts() -> int:
    with db_connection() as conn:
        cur = conn.execute("DELETE FROM alerts")
        return cur.rowcount


# ── FACE REGISTRY ────────────────────────────────────────────

def register_face(
    name: str,
    image_path: str,
    access_level: str = "authorized",
) -> tuple[int, str | None]:
    """Insert or update a face record case-insensitively; return (face_id, old_image_path)."""
    norm_level = (access_level or "").strip().lower()
    if norm_level not in config.FACE_ACCESS_LEVELS:
        raise ValueError(f"Invalid access_level: {access_level!r}")

    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Face name is required")

    now_str = _fmt_dt(_local_now())
    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id, image_path FROM known_faces WHERE name = ? COLLATE NOCASE",
            (clean_name,),
        ).fetchone()
        if existing:
            face_id = int(existing["id"])
            old_path = existing["image_path"]
            conn.execute(
                """
                UPDATE known_faces
                SET name = ?, image_path = ?, access_level = ?, added_on = ?
                WHERE id = ?
                """,
                (clean_name, image_path, norm_level, now_str, face_id),
            )
            return face_id, old_path

        cur = conn.execute(
            """
            INSERT INTO known_faces (name, image_path, added_on, access_level)
            VALUES (?, ?, ?, ?)
            """,
            (clean_name, image_path, now_str, norm_level),
        )
        return int(cur.lastrowid or 0), None


def get_known_faces(limit: int | None = None) -> list[dict[str, Any]]:
    with db_connection() as conn:
        if limit is not None:
            safe_limit = _limit(limit, 200)
            rows = conn.execute(
                "SELECT * FROM known_faces ORDER BY name COLLATE NOCASE LIMIT ?",
                (safe_limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM known_faces ORDER BY name COLLATE NOCASE"
            ).fetchall()
    return [dict(r) for r in rows]


def get_face_by_id(face_id: int) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM known_faces WHERE id = ?", (face_id,)).fetchone()
    return dict(row) if row else None


def update_face_access_level(face_id: int, access_level: str) -> bool:
    norm_level = (access_level or "").strip().lower()
    if norm_level not in config.FACE_ACCESS_LEVELS:
        raise ValueError(f"Invalid access_level: {access_level!r}")
    with db_connection() as conn:
        cur = conn.execute(
            "UPDATE known_faces SET access_level = ? WHERE id = ?",
            (norm_level, face_id),
        )
        return cur.rowcount > 0


def delete_face(face_id: int) -> bool:
    with db_connection() as conn:
        cur = conn.execute("DELETE FROM known_faces WHERE id = ?", (face_id,))
        return cur.rowcount > 0


# ── FOOTAGE INDEX ────────────────────────────────────────────

def index_footage(
    camera_name: str,
    filepath: str,
    trigger: str,
    started_at: str,
    ended_at: str,
    size_kb: int = 0,
) -> int:
    with db_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO footage (camera_name, filepath, trigger, started_at, ended_at, size_kb)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (camera_name, filepath, trigger, started_at, ended_at, max(0, int(size_kb or 0))),
        )
        return int(cur.lastrowid or 0)


def get_footage_list(limit: int = 30) -> list[dict[str, Any]]:
    rows, _total = query_footage(limit=limit, offset=0)
    return rows


def get_all_footage_index() -> list[dict[str, Any]]:
    """Return id and filepath for all indexed footage rows (used by retention sweeps)."""
    with db_connection() as conn:
        rows = conn.execute("SELECT id, filepath FROM footage ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


def query_footage(
    limit: int = 30,
    offset: int = 0,
    camera_name: str | None = None,
    trigger: str | None = None,
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    limit = _limit(limit, 30)
    safe_offset = _safe_offset(offset)
    cam_filter = camera_name.strip() if (camera_name and camera_name.strip()) else None
    trig_filter = trigger.strip() if (trigger and trigger.strip()) else None
    from_filter = date_from.strip() if (date_from and date_from.strip()) else None
    to_filter: str | None = None
    if date_to and date_to.strip():
        to_val = date_to.strip()
        to_filter = f"{to_val} 23:59:59" if len(to_val) == 10 else to_val
    search_filter = (
        f"%{_escape_like(search.strip())}%" if (search and search.strip()) else None
    )

    filter_params = (
        cam_filter,
        cam_filter,
        trig_filter,
        trig_filter,
        from_filter,
        from_filter,
        to_filter,
        to_filter,
        search_filter,
        search_filter,
        search_filter,
    )
    with db_connection() as conn:
        total = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM footage
                WHERE (? IS NULL OR camera_name = ?)
                  AND (? IS NULL OR LOWER(trigger) = LOWER(?))
                  AND (? IS NULL OR started_at >= ?)
                  AND (? IS NULL OR started_at <= ?)
                  AND (
                      ? IS NULL
                      OR COALESCE(camera_name, '') LIKE ? ESCAPE '\\' COLLATE NOCASE
                      OR COALESCE(trigger, '') LIKE ? ESCAPE '\\' COLLATE NOCASE
                  )
                """,
                filter_params,
            ).fetchone()[0]
        )
        rows = conn.execute(
            """
            SELECT * FROM footage
            WHERE (? IS NULL OR camera_name = ?)
              AND (? IS NULL OR LOWER(trigger) = LOWER(?))
              AND (? IS NULL OR started_at >= ?)
              AND (? IS NULL OR started_at <= ?)
              AND (
                  ? IS NULL
                  OR COALESCE(camera_name, '') LIKE ? ESCAPE '\\' COLLATE NOCASE
                  OR COALESCE(trigger, '') LIKE ? ESCAPE '\\' COLLATE NOCASE
              )
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            (*filter_params, limit, safe_offset),
        ).fetchall()
    return [dict(r) for r in rows], total


def get_footage_by_id(footage_id: int) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM footage WHERE id = ?", (footage_id,)).fetchone()
    return dict(row) if row else None


def delete_footage(footage_id: int) -> bool:
    with db_connection() as conn:
        cur = conn.execute("DELETE FROM footage WHERE id = ?", (footage_id,))
        return cur.rowcount > 0


# ── CAMERAS & ENGINE HEARTBEATS ──────────────────────────────

def sync_configured_cameras(cameras_cfg: list[dict[str, Any]]) -> None:
    now_str = _fmt_dt(_local_now())
    with db_connection() as conn:
        for cam in cameras_cfg:
            name = str(cam.get("name") or "").strip()
            if not name:
                continue
            source = config.redact_camera_source(cam.get("id", "0"))
            cam_type = str(cam.get("type", "webcam"))
            conn.execute(
                """
                INSERT INTO cameras (name, source, camera_type, enabled, status, updated_at)
                VALUES (?, ?, ?, 1, 'offline', ?)
                ON CONFLICT(name) DO UPDATE SET
                    source = excluded.source,
                    camera_type = excluded.camera_type,
                    updated_at = excluded.updated_at
                """,
                (name, source, cam_type, now_str),
            )


def get_cameras() -> list[dict[str, Any]]:
    with db_connection() as conn:
        rows = conn.execute("SELECT * FROM cameras ORDER BY id ASC").fetchall()
    return [{**dict(r), "enabled": bool(r["enabled"])} for r in rows]


def get_camera_by_name(name: str) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM cameras WHERE name = ?", (name,)).fetchone()
    if not row:
        return None
    return {**dict(row), "enabled": bool(row["enabled"])}


def set_camera_enabled(name: str, enabled: bool) -> bool:
    now_str = _fmt_dt(_local_now())
    new_status = "connecting" if enabled else "deactivated"
    with db_connection() as conn:
        cur = conn.execute(
            """
            UPDATE cameras
            SET enabled = ?, status = ?, updated_at = ?
            WHERE name = ?
            """,
            (1 if enabled else 0, new_status, now_str, name),
        )
        return cur.rowcount > 0


def update_camera_status(
    name: str,
    status: str,
    fps: float = 0.0,
    ai_fps: float = 0.0,
    last_error: str | None = None,
) -> None:
    now_str = _fmt_dt(_local_now())
    norm_status = status[:40]
    last_frame = now_str if norm_status == "online" else None
    with db_connection() as conn:
        conn.execute(
            """
            UPDATE cameras
            SET status = ?,
                fps = ?,
                ai_fps = ?,
                last_frame_at = COALESCE(?, last_frame_at),
                last_error = ?,
                updated_at = ?
            WHERE name = ?
              AND (enabled = 1 OR ? IN ('deactivated', 'offline'))
            """,
            (
                norm_status,
                float(fps),
                float(ai_fps),
                last_frame,
                last_error,
                now_str,
                name,
                norm_status,
            ),
        )


def upsert_heartbeat(
    component: str,
    status: str,
    pid: int | None = None,
    fps: float = 0.0,
    ai_fps: float = 0.0,
    models_json: str | None = None,
) -> None:
    now_str = _fmt_dt(_local_now())
    with db_connection() as conn:
        conn.execute(
            """
            INSERT INTO system_heartbeat
                (component, status, pid, fps, ai_fps, models_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(component) DO UPDATE SET
                status = excluded.status,
                pid = excluded.pid,
                fps = excluded.fps,
                ai_fps = excluded.ai_fps,
                models_json = excluded.models_json,
                updated_at = excluded.updated_at
            """,
            (component[:60], status[:40], pid, float(fps), float(ai_fps), models_json, now_str),
        )


def get_heartbeats() -> list[dict[str, Any]]:
    with db_connection() as conn:
        rows = conn.execute("SELECT * FROM system_heartbeat ORDER BY component ASC").fetchall()
    return [dict(r) for r in rows]
