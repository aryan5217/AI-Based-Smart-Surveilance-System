"""Strictly isolated college demonstration mode with synthetic feeds and resettable DB."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import logging
import os
import sqlite3
import threading
import time
import urllib.parse
from typing import Any, Iterator

import cv2
import numpy as np

import config

logger = logging.getLogger("sentinel.demo")

DEMO_CAMERAS: list[dict[str, Any]] = [
    {
        "name": "DEMO-01 Campus Lobby (Simulated)",
        "source": "synthetic://campus-lobby",
        "type": "simulated",
        "enabled": True,
        "status": "online",
        "fps": 15.0,
        "ai_fps": 2.4,
        "is_simulated": True,
    },
    {
        "name": "DEMO-02 Parking Courtyard (Simulated)",
        "source": "synthetic://parking-courtyard",
        "type": "simulated",
        "enabled": True,
        "status": "online",
        "fps": 15.0,
        "ai_fps": 2.1,
        "is_simulated": True,
    },
]

DEMO_ROLE_PROFILES: list[dict[str, Any]] = [
    {
        "username": "demo-admin",
        "role": "admin",
        "label": "Administrator (Demo)",
        "permissions": "Full demo configuration, simulated alerts, recordings, and reset.",
        "allowed_cameras": [c["name"] for c in DEMO_CAMERAS],
    },
    {
        "username": "demo-operator",
        "role": "operator",
        "label": "Security Operator (Demo)",
        "permissions": "Monitor simulated feeds, acknowledge and resolve simulated incidents.",
        "allowed_cameras": [c["name"] for c in DEMO_CAMERAS],
    },
    {
        "username": "demo-viewer",
        "role": "viewer",
        "label": "Viewer (Demo)",
        "permissions": "Read-only access scoped to DEMO-01 Campus Lobby (Simulated).",
        "allowed_cameras": [DEMO_CAMERAS[0]["name"]],
    },
]

_demo_lock = threading.Lock()


def demo_root_dir() -> str:
    return os.path.join(config.DATA_DIR, "demo")


def demo_db_path() -> str:
    return os.path.join(demo_root_dir(), "demo_sentinel.db")


def demo_footage_dir() -> str:
    return os.path.join(demo_root_dir(), "footage")


def demo_snapshots_dir() -> str:
    return os.path.join(demo_root_dir(), "snapshots")


@contextmanager
def _demo_conn() -> Iterator[sqlite3.Connection]:
    os.makedirs(demo_root_dir(), exist_ok=True)
    conn = sqlite3.connect(demo_db_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass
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


def _init_demo_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS demo_alerts (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            camera_name  TEXT NOT NULL,
            label        TEXT NOT NULL,
            confidence   REAL NOT NULL,
            alert_type   TEXT NOT NULL,
            severity     TEXT NOT NULL,
            status       TEXT NOT NULL DEFAULT 'new',
            note         TEXT,
            timestamp    TEXT NOT NULL,
            is_simulated INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS demo_footage (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            camera_name  TEXT NOT NULL,
            filename     TEXT NOT NULL,
            trigger      TEXT NOT NULL,
            started_at   TEXT NOT NULL,
            ended_at     TEXT NOT NULL,
            size_kb      INTEGER NOT NULL DEFAULT 0,
            is_simulated INTEGER NOT NULL DEFAULT 1
        )
        """
    )


def render_synthetic_frame(cam_name: str, tick: int) -> Any:
    """Render an unmistakably labeled synthetic surveillance frame (never real AI)."""
    w, h = 640, 360
    frame = np.full((h, w, 3), (24, 28, 34), dtype=np.uint8)
    # Subtle corridor grid lines
    for gx in range(0, w, 64):
        cv2.line(frame, (gx, 46), (gx, h - 32), (34, 40, 48), 1)
    for gy in range(46, h - 32, 48):
        cv2.line(frame, (0, gy), (w, gy), (34, 40, 48), 1)

    # Moving synthetic target box
    phase = (tick * 9) % (w - 160)
    x1 = 40 + phase
    y1 = 110 + int(18 * np.sin(tick * 0.15))
    x2 = x1 + 96
    y2 = y1 + 148
    cv2.rectangle(frame, (x1, y1), (x2, y2), (210, 155, 65), 2)
    cv2.rectangle(frame, (x1, y1 - 22), (x1 + 165, y1), (210, 155, 65), -1)
    cv2.putText(
        frame,
        "SIMULATED PERSON 91%",
        (x1 + 6, y1 - 6),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.42,
        (18, 22, 28),
        1,
    )

    # Top banner explicitly stating SIMULATED DEMO FEED
    cv2.rectangle(frame, (0, 0), (w, 42), (32, 36, 44), -1)
    cv2.putText(
        frame,
        "SIMULATED DEMO FEED - NOT REAL AI DETECTION",
        (12, 27),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (95, 190, 250),
        2,
    )
    cv2.rectangle(frame, (0, h - 28), (w, h), (18, 21, 26), -1)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cv2.putText(
        frame,
        f"{cam_name} | 15.0 FPS | {ts}",
        (12, h - 9),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.44,
        (180, 192, 205),
        1,
    )
    return frame


def _ensure_sample_clip(filename: str, cam_name: str) -> int:
    os.makedirs(demo_footage_dir(), exist_ok=True)
    path = os.path.join(demo_footage_dir(), filename)
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (640, 360))
        try:
            if writer.isOpened():
                for idx in range(18):
                    writer.write(render_synthetic_frame(cam_name, idx))
        finally:
            writer.release()
        try:
            if os.path.isfile(path) and os.path.getsize(path) == 0:
                os.remove(path)
        except OSError:
            pass
    try:
        size = os.path.getsize(path)
        return max(1, int(size / 1024)) if size > 0 else 0
    except OSError:
        return 0


def ensure_demo_seeded() -> None:
    with _demo_lock:
        with _demo_conn() as conn:
            _init_demo_schema(conn)
            count = int(conn.execute("SELECT COUNT(*) FROM demo_alerts").fetchone()[0])
            if count == 0:
                _seed_demo_rows(conn)


def _seed_demo_rows(conn: sqlite3.Connection) -> None:
    now = datetime.now()
    samples = [
        (DEMO_CAMERAS[0]["name"], "simulated_person", 91.4, "detection", "MEDIUM", "new", 0),
        (
            DEMO_CAMERAS[0]["name"],
            "simulated_restricted_zone",
            88.0,
            "detection",
            "HIGH",
            "acknowledged",
            1,
        ),
        (DEMO_CAMERAS[1]["name"], "simulated_vehicle", 84.5, "detection", "LOW", "resolved", 2),
        (DEMO_CAMERAS[1]["name"], "simulated_motion", 100.0, "motion", "LOW", "new", 0),
    ]
    for cam, label, conf, atype, sev, status, days_ago in samples:
        ts = (now - timedelta(days=days_ago, minutes=12)).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """
            INSERT INTO demo_alerts (
                camera_name, label, confidence, alert_type,
                severity, status, note, timestamp, is_simulated
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                cam,
                label,
                conf,
                atype,
                sev,
                status,
                "Seeded synthetic demo incident" if status != "new" else None,
                ts,
            ),
        )

    clip_name = "demo_campus_lobby_sample.mp4"
    size_kb = _ensure_sample_clip(clip_name, DEMO_CAMERAS[0]["name"])
    conn.execute(
        """
        INSERT INTO demo_footage (
            camera_name, filename, trigger, started_at,
            ended_at, size_kb, is_simulated
        ) VALUES (?, ?, ?, ?, ?, ?, 1)
        """,
        (
            DEMO_CAMERAS[0]["name"],
            clip_name,
            "simulated_person",
            (now - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S"),
            (now - timedelta(minutes=14)).strftime("%Y-%m-%d %H:%M:%S"),
            size_kb,
        ),
    )


def reset_demo_state() -> dict[str, Any]:
    """Reset isolated demo SQLite tables and regenerate synthetic sample clip cleanly."""
    with _demo_lock:
        with _demo_conn() as conn:
            _init_demo_schema(conn)
            conn.execute("DELETE FROM demo_alerts")
            conn.execute("DELETE FROM demo_footage")
            _seed_demo_rows(conn)
    return get_demo_overview()


def simulate_demo_event(
    camera_name: str | None = None,
    label: str = "simulated_person",
    severity: str = "HIGH",
) -> dict[str, Any]:
    """Insert a clearly labeled simulated event into the isolated demo DB only."""
    ensure_demo_seeded()
    valid_names = {c["name"] for c in DEMO_CAMERAS}
    cam = camera_name if camera_name in valid_names else DEMO_CAMERAS[0]["name"]
    norm_sev = (severity or "HIGH").strip().upper()
    if norm_sev not in config.VALID_SEVERITIES:
        norm_sev = "HIGH"
    safe_label = (label or "simulated_person").strip()[:64]
    if not safe_label.lower().startswith("simulated_"):
        safe_label = f"simulated_{safe_label}"
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _demo_lock:
        with _demo_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO demo_alerts
                  (camera_name, label, confidence, alert_type, severity,
                   status, timestamp, is_simulated)
                VALUES (?, ?, ?, ?, ?, 'new', ?, 1)
                """,
                (cam, safe_label, 92.5, "detection", norm_sev, ts),
            )
            new_id = int(cur.lastrowid or 0)
            total = int(conn.execute("SELECT COUNT(*) FROM demo_alerts").fetchone()[0])
            if total > 200:
                conn.execute(
                    """
                    DELETE FROM demo_alerts WHERE id IN (
                        SELECT id FROM demo_alerts ORDER BY id ASC LIMIT ?
                    )
                    """,
                    (total - 200,),
                )
            row = conn.execute("SELECT * FROM demo_alerts WHERE id = ?", (new_id,)).fetchone()
    return {**dict(row), "simulated": True, "is_simulated": True}


def update_demo_alert_status(
    alert_id: int, status: str, note: str | None = None
) -> dict[str, Any] | None:
    ensure_demo_seeded()
    norm = (status or "").strip().lower()
    if norm not in ("new", "acknowledged", "resolved"):
        raise ValueError("Invalid status.")
    with _demo_lock:
        with _demo_conn() as conn:
            cur = conn.execute(
                "UPDATE demo_alerts SET status = ?, note = COALESCE(?, note) WHERE id = ?",
                (norm, (note or "").strip()[:300] or None, alert_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM demo_alerts WHERE id = ?", (alert_id,)).fetchone()
    return {**dict(row), "is_simulated": True}


def get_demo_overview(role_view: str | None = None) -> dict[str, Any]:
    ensure_demo_seeded()
    profiles = [{**p, "key": p["role"]} for p in DEMO_ROLE_PROFILES]
    profile = next((p for p in profiles if p["role"] == role_view), profiles[0])
    allowed = list(profile["allowed_cameras"])
    allowed_json = json.dumps(allowed)
    with _demo_lock:
        with _demo_conn() as conn:
            alerts = [
                {**dict(r), "simulated": True, "is_simulated": True}
                for r in conn.execute(
                    """
                    SELECT * FROM demo_alerts
                    WHERE camera_name IN (SELECT value FROM json_each(?))
                    ORDER BY id DESC LIMIT 50
                    """,
                    (allowed_json,),
                ).fetchall()
            ]
            recordings = [
                {
                    **dict(r),
                    "simulated": True,
                    "is_simulated": True,
                    "video_url": f"/api/demo/footage/{r['id']}",
                }
                for r in conn.execute(
                    """
                    SELECT * FROM demo_footage
                    WHERE camera_name IN (SELECT value FROM json_each(?))
                    ORDER BY id DESC LIMIT 20
                    """,
                    (allowed_json,),
                ).fetchall()
            ]

    today = datetime.now().date()
    days = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(6, -1, -1)]
    det_map = dict.fromkeys(days, 0)
    harm_map = dict.fromkeys(days, 0)
    for alert in alerts:
        day_key = str(alert["timestamp"])[:10]
        if day_key in det_map:
            det_map[day_key] += 1
            if alert["severity"] in ("CRITICAL", "HIGH"):
                harm_map[day_key] += 1

    cameras = [
        {
            **c,
            "simulated": True,
            "label": c["name"],
            "stream_url": f"/api/demo/stream/{urllib.parse.quote(c['name'], safe='')}",
        }
        for c in DEMO_CAMERAS
        if c["name"] in allowed
    ]
    open_alerts = sum(1 for a in alerts if a.get("status") != "resolved")

    return {
        "mode": "isolated_demo",
        "isolated": True,
        "simulated": True,
        "is_simulated": True,
        "notice": (
            "All cameras, alerts, recordings, and analytics are synthetic and stored in an "
            "isolated demo database. Production data, real cameras, external notifications, "
            "and biometrics are never accessed."
        ),
        "active_role": profile,
        "role_profiles": profiles,
        "cameras": cameras,
        "alerts": alerts,
        "recordings": recordings,
        "analytics": {
            "labels": days,
            "detections_per_day": [det_map[d] for d in days],
            "high_severity_per_day": [harm_map[d] for d in days],
            "totals": {
                "total_alerts": len(alerts),
                "open_alerts": open_alerts,
                "cameras_online": len(cameras),
            },
        },
    }


def resolve_demo_footage_path(footage_id: int) -> str | None:
    ensure_demo_seeded()
    with _demo_conn() as conn:
        row = conn.execute(
            "SELECT filename FROM demo_footage WHERE id = ?", (footage_id,)
        ).fetchone()
    if not row:
        return None
    real_base = os.path.realpath(demo_footage_dir())
    target = os.path.realpath(os.path.join(real_base, os.path.basename(row["filename"])))
    try:
        if os.path.commonpath([real_base, target]) != real_base:
            return None
    except ValueError:
        return None
    return target if os.path.isfile(target) else None


def iter_demo_mjpeg(cam_name: str, is_active_fn, fps: float = 5.0) -> Iterator[bytes]:
    """Yield bounded synthetic MJPEG frames clearly marked as simulated."""
    tick = 0
    delay = max(0.05, 1.0 / max(1.0, float(fps)))
    while is_active_fn():
        frame = render_synthetic_frame(cam_name, tick)
        tick += 1
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if ok:
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                + buf.tobytes()
                + b"\r\n"
            )
        time.sleep(delay)
