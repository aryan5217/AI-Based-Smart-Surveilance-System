"""Phase 1 tests for SQLite lifecycle, eviction safety, sessions, and audit logs."""

from __future__ import annotations

import sqlite3

import pytest


@pytest.mark.unit
def test_database_context_manager_closes_connection_on_exception(reloaded_modules, monkeypatch):
    db = reloaded_modules["db"]
    closed = {"count": 0}
    real_get_conn = db.get_conn

    class TrackingConnection:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, item):
            return getattr(self._inner, item)

        def close(self):
            closed["count"] += 1
            return self._inner.close()

    monkeypatch.setattr(db, "get_conn", lambda: TrackingConnection(real_get_conn()))

    with pytest.raises(sqlite3.OperationalError):
        with db.db_connection() as conn:
            conn.execute("SELECT * FROM table_that_does_not_exist")

    assert closed["count"] == 1


@pytest.mark.unit
@pytest.mark.security
def test_alert_eviction_preserves_critical_and_high_alerts(reloaded_modules, monkeypatch):
    db = reloaded_modules["db"]
    monkeypatch.setattr(db, "MAX_ALERTS_IN_DB", 5)

    db.insert_alert("CAM-01", "knife", 95.0, "weapon", "CRITICAL")
    db.insert_alert("CAM-01", "intruder", 88.0, "face", "HIGH")

    for _ in range(8):
        db.insert_alert("CAM-01", "motion", 100.0, "motion", "LOW")

    alerts = db.get_alerts(limit=50)
    assert len(alerts) == 5
    severities = [a["severity"] for a in alerts]
    assert "CRITICAL" in severities
    assert "HIGH" in severities


@pytest.mark.unit
def test_acknowledge_returns_false_for_missing_alert(reloaded_modules):
    db = reloaded_modules["db"]
    assert db.acknowledge_alert(999999) is False

    db.insert_alert("CAM-01", "person", 81.5, "detection", "MEDIUM")
    alerts = db.get_alerts(limit=10)
    assert db.acknowledge_alert(alerts[0]["id"]) is True


@pytest.mark.unit
@pytest.mark.security
def test_server_side_session_create_verify_and_revoke(reloaded_modules):
    db = reloaded_modules["db"]
    session_row = db.create_session("SentinelAdmin", lifetime_minutes=30)
    sid = session_row["sid"]

    active = db.get_active_session(sid)
    assert active is not None
    assert active["admin_id"] == "SentinelAdmin"
    assert active["csrf_token"] == session_row["csrf_token"]

    db.revoke_session(sid)
    assert db.get_active_session(sid) is None


@pytest.mark.unit
@pytest.mark.security
def test_audit_log_records_and_retrieves_events(reloaded_modules):
    db = reloaded_modules["db"]
    db.record_audit_event(
        actor="SentinelAdmin",
        ip_address="127.0.0.1",
        action="login",
        resource="/api/auth/login",
        outcome="success",
        detail="Admin logged in",
    )
    logs = db.get_audit_logs(limit=10)
    assert len(logs) >= 1
    assert logs[0]["action"] == "login"
    assert logs[0]["outcome"] == "success"


@pytest.mark.unit
def test_stats_and_analytics_merge_overlapping_intervals(reloaded_modules):
    from datetime import datetime

    db = reloaded_modules["db"]
    today = datetime.now().strftime("%Y-%m-%d")

    db.insert_alert("CAM-01", "knife", 92.0, "weapon", "CRITICAL")
    db.insert_alert("CAM-01", "person", 85.0, "detection", "MEDIUM")
    db.insert_alert("CAM-01", "intruder", 100.0, "face", "HIGH", person_name="UNKNOWN")
    db.insert_alert("CAM-01", "watchlist", 100.0, "face", "HIGH", person_name="Watch One")
    db.insert_alert("CAM-01", "motion", 100.0, "motion", "LOW")

    stats = db.get_stats()
    assert stats["total"] == 5
    assert stats["critical"] == 1
    assert stats["high"] == 2
    assert stats["persons_detected"] == 1
    assert stats["motion_events"] == 1
    assert stats["unacknowledged"] == 5

    # Two overlapping 6-hour clips on same camera should count as 8h total, not 12h!
    db.index_footage("CAM-01", "clip1.mp4", "continuous", f"{today} 00:00:00", f"{today} 06:00:00")
    db.index_footage("CAM-01", "clip2.mp4", "person", f"{today} 02:00:00", f"{today} 08:00:00")

    analytics = db.get_analytics(days=7)
    assert analytics["totals"]["detections"] == 5
    assert analytics["totals"]["harmful"] == 3
    assert analytics["totals"]["unknown_faces"] == 1
    assert analytics["totals"]["watchlist"] == 1
    # 8h / 24h = 33.3%
    assert analytics["camera_uptime"][-1] == pytest.approx(33.3, abs=0.2)

    assert db.clear_alerts() == 5
    assert db.get_stats()["total"] == 0


@pytest.mark.unit
def test_face_registry_crud_and_case_insensitive_upsert(reloaded_modules):
    db = reloaded_modules["db"]
    fid1, old1 = db.register_face("Alice", "img1.png", "authorized")
    assert fid1 > 0
    assert old1 is None

    fid2, old2 = db.register_face("alice", "img2.png", "watchlist")
    assert fid2 == fid1
    assert old2 == "img1.png"

    assert db.update_face_access_level(fid1, "banned") is True
    face = db.get_face_by_id(fid1)
    assert face is not None
    assert face["access_level"] == "banned"

    with pytest.raises(ValueError, match="access_level"):
        db.update_face_access_level(fid1, "not_a_level")

    assert db.delete_face(fid1) is True
    assert db.get_face_by_id(fid1) is None
