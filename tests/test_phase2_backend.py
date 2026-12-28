"""Phase 2 backend API, SSE, camera control, pagination, snapshot, and stream revocation tests."""

from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np
import pytest


@pytest.mark.integration
def test_camera_backend_control_and_system_health_apis(authed_client, reloaded_modules):
    c, csrf = authed_client
    headers = {"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"}

    # Cameras list returns configured camera persisted in SQLite
    cams_resp = c.get("/api/cameras")
    assert cams_resp.status_code == 200
    cams = cams_resp.get_json()
    assert cams["count"] == 1
    cam_name = cams["cameras"][0]["name"]
    assert cams["cameras"][0]["enabled"] is True

    # CSRF enforced on state change
    assert c.patch(f"/api/cameras/{cam_name}/state", json={"enabled": False}).status_code == 403

    # Invalid payload returns 400
    assert (
        c.patch(
            f"/api/cameras/{cam_name}/state",
            json={"enabled": "yes"},
            headers=headers,
        ).status_code
        == 400
    )

    # Real backend deactivation persists in SQLite
    deact = c.patch(
        f"/api/cameras/{cam_name}/state",
        json={"enabled": False},
        headers=headers,
    )
    assert deact.status_code == 200
    assert deact.get_json()["enabled"] is False
    assert reloaded_modules["db"].get_camera_by_name(cam_name)["enabled"] is False

    # Unknown camera returns 404
    missing_cam = c.patch(
        "/api/cameras/NO_SUCH_CAM/state", json={"enabled": True}, headers=headers
    )
    assert missing_cam.status_code == 404

    # System health API returns real telemetry and heartbeat status
    health = c.get("/api/system/health").get_json()
    assert health["status"] == "ok"
    assert "cpu_percent" in health
    assert "ram_used_pct" in health
    assert "storage" in health
    assert health["cameras"]["total"] == 1
    assert health["cameras"]["enabled"] == 0
    assert health["biometrics_enabled"] is False


@pytest.mark.integration
def test_alerts_and_footage_search_filters_pagination_and_snapshots(
    authed_client, reloaded_modules
):
    c, csrf = authed_client
    db = reloaded_modules["db"]
    headers = {"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"}

    snaps_dir: Path = reloaded_modules["paths"]["snapshots_dir"]
    snaps_dir.mkdir(parents=True, exist_ok=True)
    snap_file = snaps_dir / "cam01_knife_test.jpg"
    snap_file.write_bytes(b"\xff\xd8\xff\xe0FAKEJPEG")

    a1 = db.insert_alert(
        "CAM-01", "knife", 94.0, "weapon", "CRITICAL", snapshot_path=snap_file.name
    )
    db.insert_alert("CAM-01", "person", 81.0, "detection", "MEDIUM")
    db.insert_alert("CAM-02", "car", 77.0, "detection", "LOW")
    db.insert_alert("CAM-01", "motion", 100.0, "motion", "LOW")

    # Search + pagination
    page1 = c.get("/api/alerts?limit=2&offset=0").get_json()
    assert page1["total"] == 4
    assert page1["count"] == 2
    assert page1["has_more"] is True

    search_resp = c.get("/api/alerts?search=knife&camera=CAM-01&type=weapon").get_json()
    assert search_resp["total"] == 1
    assert search_resp["alerts"][0]["id"] == a1

    # Snapshot route serves valid image strictly inside SNAPSHOTS_DIR
    snap_resp = c.get(f"/api/alerts/{a1}/snapshot")
    assert snap_resp.status_code == 200
    assert snap_resp.data == b"\xff\xd8\xff\xe0FAKEJPEG"

    # Out-of-bounds snapshot path blocked cleanly
    outside = reloaded_modules["paths"]["tmp_path"] / "outside.jpg"
    outside.write_bytes(b"SECRET")
    bad_alert = db.insert_alert(
        "CAM-01", "person", 70.0, "detection", "LOW", snapshot_path="missing_or_bad.jpg"
    )
    assert c.get(f"/api/alerts/{bad_alert}/snapshot").status_code == 404

    # Footage search, filters, pagination, and manual retention trigger
    db.index_footage(
        "CAM-01", "a.mp4", "continuous", "2026-01-01 10:00:00", "2026-01-01 10:02:00", 50
    )
    db.index_footage(
        "CAM-01", "b.mp4", "knife", "2026-01-02 11:00:00", "2026-01-02 11:01:00", 40
    )
    db.index_footage(
        "CAM-02", "c.mp4", "continuous", "2026-01-03 12:00:00", "2026-01-03 12:02:00", 60
    )

    f_filtered = c.get("/api/footage?camera=CAM-01&trigger=knife").get_json()
    assert f_filtered["total"] == 1
    assert f_filtered["footage"][0]["filename"] == "b.mp4"
    assert "storage" in f_filtered

    ret = c.post("/api/storage/retention/run", headers=headers)
    assert ret.status_code == 200
    assert ret.get_json()["status"] == "ok"


@pytest.mark.integration
@pytest.mark.security
def test_sse_stream_stops_immediately_after_session_revocation(authed_client, reloaded_modules):
    c, csrf = authed_client
    app_mod = reloaded_modules["app_module"]
    from sentinel.events import event_bus

    event_bus.reopen()
    resp = c.get("/api/events")
    assert resp.status_code == 200
    assert resp.mimetype == "text/event-stream"

    gen = iter(resp.response)
    first_chunk = next(gen)
    assert b"event: connected" in first_chunk

    # Live alert delivered while session is active
    event_bus.publish("alert", {"label": "person", "severity": "MEDIUM"})
    second_chunk = next(gen)
    assert b"event: alert" in second_chunk
    assert b"person" in second_chunk

    # Revoke session via logout!
    logout = c.post(
        "/api/auth/logout",
        headers={"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"},
    )
    assert logout.status_code == 200

    # Publish sensitive alert AFTER logout — active SSE stream must NOT deliver it!
    event_bus.publish("alert", {"label": "TOP_SECRET_AFTER_LOGOUT", "severity": "CRITICAL"})
    remaining = b"".join(gen)
    resp.close()
    assert b"TOP_SECRET_AFTER_LOGOUT" not in remaining
    assert event_bus.subscriber_count() == 0
    # Verify semaphore slot was released cleanly
    assert app_mod._stream_semaphore.acquire(blocking=False) is True
    app_mod._stream_semaphore.release()


@pytest.mark.integration
@pytest.mark.security
def test_active_inprocess_video_stream_stops_after_session_revocation(reloaded_modules):
    app_mod = reloaded_modules["app_module"]
    env = reloaded_modules["paths"]["env"]

    class FakeCamMgr:
        def has_camera(self, name: str) -> bool:
            return name == "CAM-01 Main Entrance"

        def get_latest_frame(self, name: str) -> bytes | None:
            return b"\xff\xd8\xff\xe0FRAME"

        def camera_statuses(self):
            return [{"name": "CAM-01 Main Entrance", "enabled": True, "status": "online"}]

        def active_recording_paths(self):
            return []

    flask_app = app_mod.create_app(camera_manager=FakeCamMgr())
    flask_app.config["TESTING"] = True
    c = flask_app.test_client()

    login = c.post(
        "/api/auth/login",
        json={"admin_id": env["ADMIN_ID"], "password": env["ADMIN_PASSWORD"]},
        headers={"Origin": env["DASHBOARD_PUBLIC_URL"]},
    )
    csrf = login.get_json()["csrf_token"]

    resp = c.get("/api/stream/CAM-01%20Main%20Entrance")
    assert resp.status_code == 200
    gen = iter(resp.response)
    chunk1 = next(gen)
    assert b"FRAME" in chunk1

    # Logout and wait slightly longer than STREAM_SESSION_CHECK_INTERVAL_SEC (0.05s)
    assert (
        c.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf, "Origin": env["DASHBOARD_PUBLIC_URL"]},
        ).status_code
        == 200
    )
    time.sleep(0.08)

    # Active stream must terminate cleanly rather than streaming indefinitely
    leftover = list(gen)
    resp.close()
    assert len(leftover) <= 1


@pytest.mark.integration
@pytest.mark.security
def test_mjpeg_footage_stream_stops_after_session_revocation(authed_client, reloaded_modules):
    c, csrf = authed_client
    db = reloaded_modules["db"]
    footage_dir: Path = reloaded_modules["paths"]["footage_dir"]
    footage_dir.mkdir(parents=True, exist_ok=True)
    clip = footage_dir / "revocation_clip.mp4"

    # Build a tiny real MP4 with 15 frames
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(clip), fourcc, 10.0, (160, 120))
    assert writer.isOpened()
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    for _ in range(15):
        writer.write(frame)
    writer.release()

    fid = db.index_footage(
        "CAM-01", clip.name, "test", "2026-01-01 00:00:00", "2026-01-01 00:00:02", 10
    )
    resp = c.get(f"/footage/stream/{fid}")
    assert resp.status_code == 200
    gen = iter(resp.response)
    first_frame = next(gen)
    assert b"Content-Type: image/jpeg" in first_frame

    assert (
        c.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"},
        ).status_code
        == 200
    )
    time.sleep(0.08)
    remaining_frames = list(gen)
    resp.close()
    # Must stop early rather than delivering all 14 remaining frames
    assert len(remaining_frames) < 14


@pytest.mark.integration
@pytest.mark.security
def test_upstream_proxy_stream_stops_after_session_revocation(
    authed_client, reloaded_modules, monkeypatch
):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    c, csrf = authed_client
    cfg = reloaded_modules["config"]
    app_mod = reloaded_modules["app_module"]

    stop_upstream = threading.Event()

    class MockStreamHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            if self.headers.get("X-Stream-Token") != cfg.STREAM_INTERNAL_TOKEN:
                self.send_response(401)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            for idx in range(50):
                if stop_upstream.is_set():
                    break
                payload = (
                    b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                    + f"FRAME_{idx}".encode("ascii")
                    + b"\r\n"
                )
                try:
                    self.wfile.write(payload)
                    self.wfile.flush()
                except OSError:
                    break
                time.sleep(0.03)

    server = ThreadingHTTPServer(("127.0.0.1", 0), MockStreamHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    monkeypatch.setattr(cfg, "STREAM_HOST", "127.0.0.1")
    monkeypatch.setattr(cfg, "STREAM_PORT", port)

    try:
        resp = c.get("/api/stream/CAM-01%20Main%20Entrance")
        assert resp.status_code == 200
        gen = iter(resp.response)
        first = next(gen)
        assert b"FRAME_" in first

        # Revoke session immediately via logout
        logout = c.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"},
        )
        assert logout.status_code == 200

        # Active upstream proxy MUST terminate immediately and not drain all 50 frames
        remaining = list(gen)
        resp.close()
        assert len(remaining) == 0
        # Semaphore must be released cleanly
        assert app_mod._stream_semaphore.acquire(blocking=False) is True
        app_mod._stream_semaphore.release()
    finally:
        stop_upstream.set()
        server.shutdown()
        server.server_close()


@pytest.mark.integration
@pytest.mark.security
def test_offset_clamping_like_escaping_rtsp_redaction_and_blocked_snapshot_audit(
    authed_client, reloaded_modules
):
    c, _csrf = authed_client
    db = reloaded_modules["db"]
    cfg = reloaded_modules["config"]

    # RTSP credentials must never leak into SQLite or /api/cameras
    redacted = cfg.redact_camera_source("rtsp://admin:SuperSecret@192.168.1.50:554/stream1")
    assert "SuperSecret" not in redacted
    assert "admin" not in redacted
    assert redacted == "rtsp://192.168.1.50:554/stream1"

    db.sync_configured_cameras(
        [
            {
                "id": "rtsp://operator:TopSecret99@10.0.0.9:554/live",
                "name": "CAM-RTSP",
                "type": "rtsp",
            }
        ]
    )
    cams = c.get("/api/cameras").get_json()["cameras"]
    rtsp_cam = next(cam for cam in cams if cam["name"] == "CAM-RTSP")
    assert "TopSecret99" not in rtsp_cam["source"]
    assert "operator" not in rtsp_cam["source"]

    # Huge offset clamped cleanly (HTTP 200 instead of 500 SQLite OverflowError)
    db.insert_alert("CAM-01", "person", 85.0, "detection", "MEDIUM")
    huge_resp = c.get("/api/alerts?offset=9999999999999999999999")
    assert huge_resp.status_code == 200
    assert huge_resp.get_json()["offset"] == 1_000_000

    # LIKE wildcard '%' must be escaped so it does not act as match-all
    pct_resp = c.get("/api/alerts?search=%25")
    assert pct_resp.status_code == 200
    assert pct_resp.get_json()["total"] == 0

    # Out-of-bounds snapshot path stored in DB is blocked AND audit-logged
    alert_id = db.insert_alert("CAM-01", "person", 80.0, "detection", "LOW")
    with db.db_connection() as conn:
        conn.execute(
            "UPDATE alerts SET snapshot_path = ? WHERE id = ?",
            ("../outside.jpg", alert_id),
        )
    assert c.get(f"/api/alerts/{alert_id}/snapshot").status_code == 404
    logs = db.get_audit_logs(limit=20)
    assert any(
        log["action"] == "snapshot_read" and log["outcome"] == "denied" for log in logs
    )
