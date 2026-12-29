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
import json
import math
import os
import secrets
import sqlite3
import threading
from typing import Any, Iterator

import config
from sentinel import db_phase4 as _p4

DB_PATH = config.DB_PATH
MAX_ALERTS_IN_DB = config.MAX_ALERTS_IN_DB

_REVOCATION_LOCK = threading.Lock()
_REVOKED_SID_HASHES: set[str] = set()
_REVOCATION_EPOCH = 0


def get_revocation_epoch() -> int:
    with _REVOCATION_LOCK:
        return _REVOCATION_EPOCH


def mark_user_sessions_revoked() -> None:
    global _REVOCATION_EPOCH
    with _REVOCATION_LOCK:
        _REVOCATION_EPOCH += 1


def is_session_locally_revoked(sid: str | None, seen_epoch: int) -> bool:
    if not config.AUTH_REQUIRED:
        return False
    if not sid or not isinstance(sid, str):
        return True
    sid_hash = _hash_sid(sid)
    with _REVOCATION_LOCK:
        if _REVOCATION_EPOCH != seen_epoch:
            return True
        return sid_hash in _REVOKED_SID_HASHES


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

        _p4.init_phase4_schema(cur)


# ── SESSIONS ─────────────────────────────────────────────────

def create_session(
    admin_id: str,
    lifetime_minutes: int | None = None,
    *,
    role: str = "admin",
    user_id: int | None = None,
    allowed_cameras: list[str] | None = None,
) -> dict[str, Any]:
    """Create a revocable server-side session with role scope and CSRF token."""
    ttl = lifetime_minutes or getattr(config, "SESSION_LIFETIME_MINUTES", 60)
    now = _local_now()
    expires = now + timedelta(minutes=max(1, int(ttl)))
    sid = secrets.token_urlsafe(32)
    sid_hash = _hash_sid(sid)
    csrf_token = secrets.token_urlsafe(32)
    clean_role = role if role in _p4.VALID_ROLES else "viewer"
    clean_cams = list(allowed_cameras or [])

    with db_connection() as conn:
        # Opportunistically clean up expired sessions
        conn.execute("DELETE FROM sessions WHERE expires_at < ? OR revoked = 1", (_fmt_dt(now),))
        conn.execute(
            """
            INSERT INTO sessions (
                sid, admin_id, csrf_token, created_at, expires_at, revoked,
                role, user_id, allowed_cameras_json
            )
            VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                sid_hash,
                admin_id,
                csrf_token,
                _fmt_dt(now),
                _fmt_dt(expires),
                clean_role,
                user_id,
                json.dumps(clean_cams),
            ),
        )
    return {
        "sid": sid,
        "admin_id": admin_id,
        "role": clean_role,
        "user_id": user_id,
        "allowed_cameras": clean_cams,
        "csrf_token": csrf_token,
        "expires_at": _fmt_dt(expires),
    }


def get_active_session(sid: str | None) -> dict[str, Any] | None:
    """Return active non-revoked, non-expired session record (with live RBAC check) or None."""
    if not sid or not isinstance(sid, str):
        return None
    now_str = _fmt_dt(_local_now())
    sid_hash = _hash_sid(sid)
    with db_connection() as conn:
        row = conn.execute(
            """
            SELECT sid, admin_id, csrf_token, created_at, expires_at,
                   role, user_id, allowed_cameras_json
            FROM sessions
            WHERE sid = ? AND revoked = 0 AND expires_at > ?
            """,
            (sid_hash, now_str),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        user_id = data.get("user_id")
        if user_id is not None:
            user_row = conn.execute(
                "SELECT role, is_active, allowed_cameras_json FROM users WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            if not user_row or not bool(user_row["is_active"]):
                conn.execute("UPDATE sessions SET revoked = 1 WHERE sid = ?", (sid_hash,))
                return None
            data["role"] = str(user_row["role"])
            data["allowed_cameras_json"] = str(user_row["allowed_cameras_json"] or "[]")
    try:
        cams = json.loads(data.get("allowed_cameras_json") or "[]")
        if not isinstance(cams, list):
            cams = []
    except (TypeError, ValueError):
        cams = []
    raw_role = data.get("role")
    if raw_role in _p4.VALID_ROLES:
        data["role"] = str(raw_role)
    elif data.get("user_id") is None and not raw_role:
        # Backward compatibility for pre-Phase-4 env admin sessions
        data["role"] = "admin"
    else:
        data["role"] = "viewer"
    data["allowed_cameras"] = [str(c) for c in cams if isinstance(c, str)]
    data.pop("allowed_cameras_json", None)
    return data


def revoke_session(sid: str | None) -> None:
    """Revoke an existing server-side session immediately."""
    if not sid or not isinstance(sid, str):
        return
    sid_hash = _hash_sid(sid)
    with _REVOCATION_LOCK:
        if len(_REVOKED_SID_HASHES) > 2000:
            _REVOKED_SID_HASHES.clear()
        _REVOKED_SID_HASHES.add(sid_hash)
    with db_connection() as conn:
        conn.execute("UPDATE sessions SET revoked = 1 WHERE sid = ?", (sid_hash,))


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
    zone_name: str | None = None,
    source_kind: str = "ai_detection",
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
    clean_zone = (
        zone_name.strip()[:64] if isinstance(zone_name, str) and zone_name.strip() else None
    )
    clean_source_kind = (
        source_kind
        if source_kind in ("ai_detection", "human_reviewed", "system")
        else "ai_detection"
    )

    with db_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO alerts
              (camera_name, label, confidence, alert_type, severity,
               person_name, plate_text, footage_path, snapshot_path, footage_id,
               timestamp, status, zone_name, source_kind)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)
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
                clean_zone,
                clean_source_kind,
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
    status: str | None = None,
    allowed_cameras: list[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    limit = _limit(limit, 100)
    safe_offset = _safe_offset(offset)

    if allowed_cameras is not None and len(allowed_cameras) == 0:
        return [], 0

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

    norm_status: str | None = None
    if status and status.strip():
        norm_status = status.strip().lower()
        if norm_status not in _p4.VALID_ALERT_STATUSES:
            return [], 0

    cam_filter = camera_name.strip() if (camera_name and camera_name.strip()) else None
    if allowed_cameras is not None and cam_filter and cam_filter not in allowed_cameras:
        return [], 0

    from_filter = date_from.strip() if (date_from and date_from.strip()) else None
    to_filter: str | None = None
    if date_to and date_to.strip():
        to_val = date_to.strip()
        to_filter = f"{to_val} 23:59:59" if len(to_val) == 10 else to_val
    search_filter = (
        f"%{_escape_like(search.strip())}%" if (search and search.strip()) else None
    )
    unacked_flag = 1 if unacknowledged_only else 0

    allowed_json = json.dumps(allowed_cameras) if allowed_cameras is not None else None
    filter_params = (
        norm_sev,
        norm_sev,
        unacked_flag,
        norm_status,
        norm_status,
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
        allowed_json,
        allowed_json,
    )
    with db_connection() as conn:
        total = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM alerts
                WHERE (? IS NULL OR severity = ?)
                  AND (? = 0 OR acknowledged = 0)
                  AND (? IS NULL OR COALESCE(status, 'new') = ?)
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
                  AND (? IS NULL OR camera_name IN (SELECT value FROM json_each(?)))
                """,
                filter_params,
            ).fetchone()[0]
        )
        rows = conn.execute(
            """
            SELECT * FROM alerts
            WHERE (? IS NULL OR severity = ?)
              AND (? = 0 OR acknowledged = 0)
              AND (? IS NULL OR COALESCE(status, 'new') = ?)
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
              AND (? IS NULL OR camera_name IN (SELECT value FROM json_each(?)))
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


def get_stats(allowed_cameras: list[str] | None = None) -> dict[str, Any]:
    if allowed_cameras is not None and len(allowed_cameras) == 0:
        return {
            "total": 0,
            "critical": 0,
            "high": 0,
            "persons_detected": 0,
            "motion_events": 0,
            "unacknowledged": 0,
            "last_alert": "None",
        }
    allowed_json = json.dumps(allowed_cameras) if allowed_cameras is not None else None
    params = (allowed_json, allowed_json)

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
            WHERE (? IS NULL OR camera_name IN (SELECT value FROM json_each(?)))
            """,
            params,
        ).fetchone()
        last_row = conn.execute(
            """
            SELECT timestamp FROM alerts
            WHERE (? IS NULL OR camera_name IN (SELECT value FROM json_each(?)))
            ORDER BY id DESC LIMIT 1
            """,
            params,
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


def get_analytics(days: int = 14, allowed_cameras: list[str] | None = None) -> dict[str, Any]:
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

    if allowed_cameras is not None and len(allowed_cameras) == 0:
        return {
            "labels": day_keys,
            "detections_per_day": [0] * len(day_keys),
            "harmful_alerts": [0] * len(day_keys),
            "unknown_faces": [0] * len(day_keys),
            "watchlist_alerts": [0] * len(day_keys),
            "camera_uptime": [0.0] * len(day_keys),
            "totals": {
                "detections": 0,
                "harmful": 0,
                "unknown_faces": 0,
                "watchlist": 0,
                "avg_camera_uptime": 0.0,
            },
        }

    start_str = f"{start_date.strftime('%Y-%m-%d')} 00:00:00"
    allowed_json = json.dumps(allowed_cameras) if allowed_cameras is not None else None

    with db_connection() as conn:
        alert_rows = conn.execute(
            """
            SELECT label, alert_type, severity, person_name, timestamp
            FROM alerts
            WHERE timestamp >= ?
              AND (? IS NULL OR camera_name IN (SELECT value FROM json_each(?)))
            """,
            (start_str, allowed_json, allowed_json),
        ).fetchall()
        footage_rows = conn.execute(
            """
            SELECT camera_name, started_at, ended_at
            FROM footage
            WHERE ended_at >= ?
              AND (? IS NULL OR camera_name IN (SELECT value FROM json_each(?)))
            """,
            (start_str, allowed_json, allowed_json),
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


def acknowledge_alert(alert_id: int, actor: str | None = None) -> bool:
    now_str = _fmt_dt(_local_now())
    with db_connection() as conn:
        cur = conn.execute(
            """
            UPDATE alerts
            SET acknowledged = 1,
                status = CASE
                    WHEN COALESCE(status, 'new') = 'resolved' THEN 'resolved'
                    ELSE 'acknowledged'
                END,
                reviewed_by = COALESCE(?, reviewed_by),
                reviewed_at = ?,
                source_kind = 'human_reviewed'
            WHERE id = ?
            """,
            (actor[:120] if actor else None, now_str, alert_id),
        )
        if cur.rowcount > 0 and actor:
            conn.execute(
                """
                INSERT INTO alert_history (alert_id, actor, action, note, timestamp)
                VALUES (?, ?, 'status:acknowledged', NULL, ?)
                """,
                (alert_id, actor[:120], now_str),
            )
        return cur.rowcount > 0


def clear_alerts() -> int:
    with db_connection() as conn:
        conn.execute("DELETE FROM alert_history")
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
    allowed_cameras: list[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    limit = _limit(limit, 30)
    safe_offset = _safe_offset(offset)
    if allowed_cameras is not None and len(allowed_cameras) == 0:
        return [], 0

    cam_filter = camera_name.strip() if (camera_name and camera_name.strip()) else None
    if allowed_cameras is not None and cam_filter and cam_filter not in allowed_cameras:
        return [], 0

    trig_filter = trigger.strip() if (trigger and trigger.strip()) else None
    from_filter = date_from.strip() if (date_from and date_from.strip()) else None
    to_filter: str | None = None
    if date_to and date_to.strip():
        to_val = date_to.strip()
        to_filter = f"{to_val} 23:59:59" if len(to_val) == 10 else to_val
    search_filter = (
        f"%{_escape_like(search.strip())}%" if (search and search.strip()) else None
    )

    allowed_json = json.dumps(allowed_cameras) if allowed_cameras is not None else None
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
        allowed_json,
        allowed_json,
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
                  AND (? IS NULL OR camera_name IN (SELECT value FROM json_each(?)))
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
              AND (? IS NULL OR camera_name IN (SELECT value FROM json_each(?)))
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


def delete_footage_batch(footage_ids: list[int]) -> int:
    clean_ids = [int(i) for i in footage_ids]
    if not clean_ids:
        return 0
    with db_connection() as conn:
        cur = conn.execute(
            "DELETE FROM footage WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(clean_ids),),
        )
        return cur.rowcount


def get_scoped_footage_stats(allowed_cameras: list[str]) -> tuple[int, int]:
    """Return exact (file_count, total_kb) for a viewer's allowed cameras without row caps."""
    if not allowed_cameras:
        return 0, 0
    allowed_json = json.dumps([str(c) for c in allowed_cameras])
    with db_connection() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt, COALESCE(SUM(size_kb), 0) AS total_kb
            FROM footage
            WHERE camera_name IN (SELECT value FROM json_each(?))
            """,
            (allowed_json,),
        ).fetchone()
    if not row:
        return 0, 0
    return int(row["cnt"] or 0), int(row["total_kb"] or 0)


def viewer_can_access_footage_file(filename: str, allowed_cameras: list[str]) -> bool:
    """Direct indexed RBAC check for /footage/<filename> with no 500-row cap."""
    clean_base = os.path.basename(str(filename or "").strip())
    if not clean_base or not allowed_cameras:
        return False
    allowed_json = json.dumps([str(c) for c in allowed_cameras])
    with db_connection() as conn:
        row = conn.execute(
            """
            SELECT 1 FROM footage
            WHERE (filepath = ? OR filepath LIKE ? ESCAPE '\\')
              AND camera_name IN (SELECT value FROM json_each(?))
            LIMIT 1
            """,
            (clean_base, f"%/{_escape_like(clean_base)}", allowed_json),
        ).fetchone()
    return row is not None


# ── CAMERAS & ENGINE HEARTBEATS ──────────────────────────────

def sync_configured_cameras(cameras_cfg: list[dict[str, Any]]) -> None:
    from sentinel.crypto import encrypt_camera_source
    from sentinel.zones import validate_camera_source

    now_str = _fmt_dt(_local_now())
    with db_connection() as conn:
        existing_names = {
            str(r["name"]) for r in conn.execute("SELECT name FROM cameras").fetchall()
        }
        for cam in cameras_cfg:
            name = str(cam.get("name") or "").strip()
            if not name or name in existing_names:
                continue
            raw_source = str(cam.get("id", "0"))
            cam_type = str(cam.get("type", "webcam"))
            if cam_type.strip().lower() == "rtsp" or "://" in raw_source:
                try:
                    raw_source, cam_type = validate_camera_source(
                        raw_source, "rtsp", resolve_dns=False
                    )
                except ValueError:
                    continue
            source = config.redact_camera_source(raw_source)
            stored_raw = encrypt_camera_source(raw_source, cam_type)
            conn.execute(
                """
                INSERT INTO cameras (
                    name, source, source_raw, camera_type, enabled, status, updated_at
                )
                VALUES (?, ?, ?, ?, 1, 'offline', ?)
                ON CONFLICT(name) DO NOTHING
                """,
                (name, source, stored_raw, cam_type, now_str),
            )
            existing_names.add(name)


def get_cameras() -> list[dict[str, Any]]:
    with db_connection() as conn:
        rows = conn.execute("SELECT * FROM cameras ORDER BY id ASC").fetchall()
    return [_p4.parse_camera_row(r) for r in rows]


def get_camera_by_name(name: str) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM cameras WHERE name = ?", (name,)).fetchone()
    if not row:
        return None
    return _p4.parse_camera_row(row)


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


# ── PHASE 4 FACADE EXPORTS ───────────────────────────────────

VALID_ROLES = _p4.VALID_ROLES
VALID_ALERT_STATUSES = _p4.VALID_ALERT_STATUSES


def list_users() -> list[dict[str, Any]]:
    return _p4.list_users(db_connection)


def get_user_by_id(user_id: int) -> dict[str, Any] | None:
    return _p4.get_user_by_id(db_connection, user_id)


def create_user(
    username: str,
    password: str,
    role: str = "viewer",
    is_active: bool = True,
    allowed_cameras: list[str] | None = None,
) -> dict[str, Any]:
    return _p4.create_user(
        db_connection,
        username=username,
        password=password,
        role=role,
        is_active=is_active,
        allowed_cameras=allowed_cameras,
    )


def update_user(
    user_id: int,
    *,
    role: str | None = None,
    is_active: bool | None = None,
    allowed_cameras: list[str] | None = None,
    password: str | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    user, should_revoke = _p4.update_user(
        db_connection,
        user_id,
        role=role,
        is_active=is_active,
        allowed_cameras=allowed_cameras,
        password=password,
    )
    if should_revoke:
        mark_user_sessions_revoked()
    return user, should_revoke


def delete_user(user_id: int) -> bool:
    deleted = _p4.delete_user(db_connection, user_id)
    if deleted:
        mark_user_sessions_revoked()
    return deleted


def authenticate_user(username: str, password: str) -> dict[str, Any] | None:
    return _p4.authenticate_user(db_connection, username, password)


def revoke_user_sessions(*, user_id: int | None = None, username: str | None = None) -> int:
    count = _p4.revoke_user_sessions(db_connection, user_id=user_id, username=username)
    if count > 0:
        mark_user_sessions_revoked()
    return count


def get_camera_runtime_source(name: str) -> tuple[int | str | None, str]:
    return _p4.get_camera_runtime_source(db_connection, name)


def upsert_camera_config(
    *,
    name: str,
    source: Any,
    camera_type: str = "webcam",
    settings: dict[str, Any] | None = None,
    enabled: bool = True,
    existing_name: str | None = None,
    only_create: bool = False,
    preserve_existing_source: bool = False,
) -> dict[str, Any]:
    result = _p4.upsert_camera_config(
        db_connection,
        name=name,
        source=source,
        camera_type=camera_type,
        settings=settings,
        enabled=enabled,
        existing_name=existing_name,
        only_create=only_create,
        preserve_existing_source=preserve_existing_source,
    )
    if existing_name and existing_name != result.get("name"):
        mark_user_sessions_revoked()
    return result


def delete_camera_config(name: str) -> bool:
    deleted = _p4.delete_camera_config(db_connection, name)
    if deleted:
        mark_user_sessions_revoked()
    return deleted


def list_zones(
    camera_name: str | None = None,
    allowed_cameras: list[str] | None = None,
) -> list[dict[str, Any]]:
    return _p4.list_zones(db_connection, camera_name=camera_name, allowed_cameras=allowed_cameras)


def get_zone(zone_id: int) -> dict[str, Any] | None:
    return _p4.get_zone(db_connection, zone_id)


def create_zone(
    *,
    camera_name: str,
    name: str,
    zone_type: str,
    points: Any,
    enabled: bool = True,
) -> dict[str, Any]:
    return _p4.create_zone(
        db_connection,
        camera_name=camera_name,
        name=name,
        zone_type=zone_type,
        points=points,
        enabled=enabled,
    )


def update_zone(
    zone_id: int,
    *,
    name: str | None = None,
    zone_type: str | None = None,
    points: Any = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    return _p4.update_zone(
        db_connection,
        zone_id,
        name=name,
        zone_type=zone_type,
        points=points,
        enabled=enabled,
    )


def delete_zone(zone_id: int) -> tuple[bool, str | None]:
    return _p4.delete_zone(db_connection, zone_id)


def update_alert_status(
    alert_id: int,
    status: str,
    actor: str,
    note: str | None = None,
) -> dict[str, Any] | None:
    return _p4.update_alert_status(db_connection, alert_id, status, actor, note=note)


def add_alert_note(alert_id: int, actor: str, note: str) -> dict[str, Any] | None:
    return _p4.add_alert_note(db_connection, alert_id, actor, note)


def bulk_acknowledge_alerts(
    alert_ids: list[int],
    actor: str,
    note: str | None = None,
) -> int:
    return _p4.bulk_acknowledge_alerts(db_connection, alert_ids, actor, note=note)


def get_alert_history(alert_id: int) -> list[dict[str, Any]]:
    return _p4.get_alert_history(db_connection, alert_id)


def get_notification_settings() -> dict[str, Any]:
    return _p4.get_notification_settings(db_connection)


def update_notification_settings(payload: dict[str, Any]) -> dict[str, Any]:
    return _p4.update_notification_settings(db_connection, payload)


def record_notification_log(
    *,
    channel: str,
    subject: str,
    severity: str,
    status: str,
    detail: str | None = None,
) -> int:
    return _p4.record_notification_log(
        db_connection,
        channel=channel,
        subject=subject,
        severity=severity,
        status=status,
        detail=detail,
    )


def rotate_camera_credentials(new_key: str, *, persist_key_file: bool = False) -> int:
    from sentinel.crypto import rotate_camera_credentials as _rotate

    return _rotate(db_connection, new_key, persist_key_file=persist_key_file)


def get_notification_logs(limit: int = 50) -> list[dict[str, Any]]:
    return _p4.get_notification_logs(db_connection, limit=limit)
