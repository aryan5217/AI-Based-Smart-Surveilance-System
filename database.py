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
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                camera_name  TEXT    NOT NULL,
                label        TEXT    NOT NULL,
                confidence   REAL    DEFAULT 0,
                alert_type   TEXT    NOT NULL,
                severity     TEXT    NOT NULL,
                person_name  TEXT,
                plate_text   TEXT,
                footage_path TEXT,
                timestamp    TEXT    NOT NULL,
                acknowledged INTEGER DEFAULT 0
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
        footage_path.strip()[:260]
        if isinstance(footage_path, str) and footage_path.strip()
        else None
    )

    with db_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO alerts
              (camera_name, label, confidence, alert_type, severity,
               person_name, plate_text, footage_path, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
    limit = _limit(limit, 100)
    query = "SELECT * FROM alerts"
    conditions: list[str] = []
    params: list[Any] = []
    if severity:
        norm_sev = severity.strip().upper()
        if norm_sev in config.VALID_SEVERITIES:
            conditions.append("severity = ?")
            params.append(norm_sev)
        else:
            return []
    if unacknowledged_only:
        conditions.append("acknowledged = 0")
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    with db_connection() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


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
    limit = _limit(limit, 30)
    with db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM footage ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_footage_by_id(footage_id: int) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM footage WHERE id = ?", (footage_id,)).fetchone()
    return dict(row) if row else None


def delete_footage(footage_id: int) -> bool:
    with db_connection() as conn:
        cur = conn.execute("DELETE FROM footage WHERE id = ?", (footage_id,))
        return cur.rowcount > 0
