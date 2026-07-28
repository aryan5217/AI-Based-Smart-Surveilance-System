"""
============================================================
  AI SMART SURVEILLANCE SYSTEM
  database.py — SQLite Database Layer
  Handles: alerts, face registry, plate logs, footage index
============================================================
"""

import sqlite3
import os
from datetime import datetime, timedelta
import config

DB_PATH = config.DB_PATH
MAX_ALERTS_IN_DB = config.MAX_ALERTS_IN_DB


def _parse_dt(value):
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y%m%d_%H%M%S"):
        try:
            return datetime.strptime(value, fmt)
        except (TypeError, ValueError):
            continue
    return None


def get_conn():
    """Return a thread-safe SQLite connection."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(
        DB_PATH,
        timeout=getattr(config, "DB_TIMEOUT_SEC", 30),
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row   # access columns by name
    conn.execute(f"PRAGMA busy_timeout={int(getattr(config, 'DB_TIMEOUT_SEC', 30) * 1000)}")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _limit(value, default):
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = default
    return max(1, min(value, getattr(config, "MAX_API_LIMIT", 500)))


def init_db():
    """Create all tables if they don't exist."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.OperationalError as e:
        print(f"[DB] WAL unavailable, using default journal mode: {e}")

    # ── Alerts table ──────────────────────────────────────────
    cur.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            camera_name TEXT    NOT NULL,
            label       TEXT    NOT NULL,
            confidence  REAL    DEFAULT 0,
            alert_type  TEXT    NOT NULL,   -- detection | face | plate | motion | weapon
            severity    TEXT    NOT NULL,   -- CRITICAL | HIGH | MEDIUM | LOW
            person_name TEXT,               -- NULL if unknown
            plate_text  TEXT,               -- NULL if not a plate alert
            footage_path TEXT,              -- path to saved clip
            timestamp   TEXT    NOT NULL,
            acknowledged INTEGER DEFAULT 0  -- 0=new, 1=seen
        )
    """)

    # ── Known faces registry ──────────────────────────────────
    cur.execute("""
        CREATE TABLE IF NOT EXISTS known_faces (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT    NOT NULL UNIQUE,
            image_path  TEXT    NOT NULL,
            added_on    TEXT    NOT NULL,
            access_level TEXT   DEFAULT 'authorized'  -- authorized | watchlist | criminal | banned | suspicious
        )
    """)

    # ── Plate log ─────────────────────────────────────────────
    cur.execute("""
        CREATE TABLE IF NOT EXISTS plate_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            plate_text  TEXT    NOT NULL,
            camera_name TEXT,
            timestamp   TEXT    NOT NULL,
            image_path  TEXT
        )
    """)

    # ── Footage index ─────────────────────────────────────────
    cur.execute("""
        CREATE TABLE IF NOT EXISTS footage (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            camera_name TEXT,
            filepath    TEXT    NOT NULL,
            trigger     TEXT,
            started_at  TEXT,
            ended_at    TEXT,
            size_kb     INTEGER DEFAULT 0
        )
    """)

    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_alerts_id ON alerts(id)",
        "CREATE INDEX IF NOT EXISTS idx_alerts_severity ON alerts(severity)",
        "CREATE INDEX IF NOT EXISTS idx_alerts_ack ON alerts(acknowledged)",
        "CREATE INDEX IF NOT EXISTS idx_alerts_time ON alerts(timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_faces_name ON known_faces(name)",
        "CREATE INDEX IF NOT EXISTS idx_footage_id ON footage(id)",
    ):
        try:
            cur.execute(stmt)
        except sqlite3.OperationalError as e:
            print(f"[DB] Optional index skipped: {e}")

    conn.commit()
    conn.close()
    print("[DB] Database initialized.")


# ── ALERT OPERATIONS ─────────────────────────────────────────

def insert_alert(camera_name, label, confidence, alert_type,
                 severity, person_name=None, plate_text=None, footage_path=None):
    conn = get_conn()
    try:
        try:
            confidence = round(float(confidence), 1)
        except (TypeError, ValueError):
            confidence = 0
        conn.execute("""
            INSERT INTO alerts
              (camera_name, label, confidence, alert_type, severity,
               person_name, plate_text, footage_path, timestamp)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, (camera_name or "CAM-01", label or "unknown", confidence,
              alert_type or "detection", severity or "LOW",
              person_name, plate_text, footage_path,
              datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()

        # Auto-purge oldest if over limit.
        count = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
        if count > MAX_ALERTS_IN_DB:
            conn.execute("""
                DELETE FROM alerts WHERE id IN
                (SELECT id FROM alerts ORDER BY id ASC LIMIT ?)
            """, (count - MAX_ALERTS_IN_DB,))
            conn.commit()
    finally:
        conn.close()


def get_alerts(limit=100, severity=None, unacknowledged_only=False):
    limit = _limit(limit, 100)
    conn = get_conn()
    query = "SELECT * FROM alerts"
    conditions = []
    params = []
    if severity:
        conditions.append("severity = ?")
        params.append(severity)
    if unacknowledged_only:
        conditions.append("acknowledged = 0")
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_stats():
    conn = get_conn()
    total     = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    critical  = conn.execute("SELECT COUNT(*) FROM alerts WHERE severity='CRITICAL'").fetchone()[0]
    high      = conn.execute("SELECT COUNT(*) FROM alerts WHERE severity='HIGH'").fetchone()[0]
    persons   = conn.execute("SELECT COUNT(*) FROM alerts WHERE label='person'").fetchone()[0]
    motion    = conn.execute("SELECT COUNT(*) FROM alerts WHERE alert_type='motion'").fetchone()[0]
    unacked   = conn.execute("SELECT COUNT(*) FROM alerts WHERE acknowledged=0").fetchone()[0]
    last_row  = conn.execute("SELECT timestamp FROM alerts ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    return {
        "total": total,
        "critical": critical,
        "high": high,
        "persons_detected": persons,
        "motion_events": motion,
        "unacknowledged": unacked,
        "last_alert": last_row[0] if last_row else "None"
    }


def get_analytics(days=14):
    days = max(1, min(int(days or 14), 60))
    today = datetime.now().date()
    start_date = today - timedelta(days=days - 1)
    day_keys = [
        (start_date + timedelta(days=i)).strftime("%Y-%m-%d")
        for i in range(days)
    ]
    detections = dict.fromkeys(day_keys, 0)
    harmful = dict.fromkeys(day_keys, 0)
    unknown_faces = dict.fromkeys(day_keys, 0)
    watchlist = dict.fromkeys(day_keys, 0)
    uptime_seconds = dict.fromkeys(day_keys, 0.0)

    conn = get_conn()
    alert_rows = conn.execute("""
        SELECT label, alert_type, severity, person_name, timestamp
        FROM alerts
        WHERE timestamp >= ?
    """, (f"{start_date.strftime('%Y-%m-%d')} 00:00:00",)).fetchall()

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
        if label in ("criminal", "banned", "suspicious"):
            watchlist[key] += 1

    footage_rows = conn.execute("""
        SELECT started_at, ended_at
        FROM footage
        WHERE ended_at >= ?
    """, (f"{start_date.strftime('%Y-%m-%d')} 00:00:00",)).fetchall()
    conn.close()

    for row in footage_rows:
        start = _parse_dt(row["started_at"])
        end = _parse_dt(row["ended_at"])
        if not start or not end or end <= start:
            continue
        cursor = max(start, datetime.combine(start_date, datetime.min.time()))
        while cursor < end:
            key = cursor.strftime("%Y-%m-%d")
            next_day = datetime.combine(cursor.date() + timedelta(days=1), datetime.min.time())
            segment_end = min(end, next_day)
            if key in uptime_seconds:
                uptime_seconds[key] += max(0, (segment_end - cursor).total_seconds())
            cursor = segment_end

    uptime_pct = {
        key: min(100, round((seconds / 86400) * 100, 1))
        for key, seconds in uptime_seconds.items()
    }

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
            "avg_camera_uptime": round(
                sum(uptime_pct.values()) / len(uptime_pct), 1
            ) if uptime_pct else 0,
        }
    }


def acknowledge_alert(alert_id):
    conn = get_conn()
    conn.execute("UPDATE alerts SET acknowledged=1 WHERE id=?", (alert_id,))
    conn.commit()
    conn.close()


def clear_alerts():
    conn = get_conn()
    conn.execute("DELETE FROM alerts")
    conn.commit()
    conn.close()


# ── FACE REGISTRY ────────────────────────────────────────────

def register_face(name, image_path, access_level="authorized"):
    conn = get_conn()
    try:
        conn.execute("""
            INSERT INTO known_faces (name, image_path, added_on, access_level)
            VALUES (?,?,?,?)
            ON CONFLICT(name) DO UPDATE SET
                image_path=excluded.image_path,
                access_level=excluded.access_level,
                added_on=excluded.added_on
        """, (name, image_path, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), access_level))
        conn.commit()
        print(f"[DB] Face registered/updated: {name}")
    finally:
        conn.close()


def get_known_faces():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM known_faces ORDER BY name COLLATE NOCASE").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_face_by_id(face_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM known_faces WHERE id=?", (face_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def update_face_access_level(face_id, access_level):
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE known_faces SET access_level=? WHERE id=?",
            (access_level, face_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_face(face_id):
    conn = get_conn()
    conn.execute("DELETE FROM known_faces WHERE id=?", (face_id,))
    conn.commit()
    conn.close()


# ── PLATE LOG ────────────────────────────────────────────────

def log_plate(plate_text, camera_name, image_path=None):
    conn = get_conn()
    conn.execute("""
        INSERT INTO plate_log (plate_text, camera_name, timestamp, image_path)
        VALUES (?,?,?,?)
    """, (plate_text, camera_name,
          datetime.now().strftime("%Y-%m-%d %H:%M:%S"), image_path))
    conn.commit()
    conn.close()


def get_plate_log(limit=50):
    limit = _limit(limit, 50)
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM plate_log ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── FOOTAGE INDEX ────────────────────────────────────────────

def index_footage(camera_name, filepath, trigger, started_at, ended_at, size_kb=0):
    conn = get_conn()
    conn.execute("""
        INSERT INTO footage (camera_name, filepath, trigger, started_at, ended_at, size_kb)
        VALUES (?,?,?,?,?,?)
    """, (camera_name, filepath, trigger, started_at, ended_at, size_kb))
    conn.commit()
    conn.close()


def get_footage_list(limit=30):
    limit = _limit(limit, 30)
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM footage ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_footage_by_id(footage_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM footage WHERE id=?", (footage_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def delete_footage(footage_id):
    conn = get_conn()
    conn.execute("DELETE FROM footage WHERE id=?", (footage_id,))
    conn.commit()
    conn.close()


# Initialize on import
init_db()
