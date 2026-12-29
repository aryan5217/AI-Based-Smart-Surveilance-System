"""Phase 4 tests: RBAC, zones/privacy masks, cameras, alerts, notifications, demo isolation."""

from __future__ import annotations

from datetime import datetime
import os
import time

import cv2
import numpy as np
import pytest


def _login_as(client, username: str, password: str) -> tuple[int, dict]:
    resp = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    return resp.status_code, resp.get_json() or {}


def _csrf_headers(token: str) -> dict[str, str]:
    return {"X-CSRF-Token": token}


# ── 1. RBAC, USER MANAGEMENT & SESSION REVOCATION ────────────


@pytest.mark.integration
def test_rbac_user_lifecycle_and_privilege_boundaries(reloaded_modules):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    app = reloaded_modules["app_module"].app

    db.upsert_camera_config(name="CAM-02 Rear", source="2", camera_type="webcam", enabled=True)
    cam1 = cfg.CAMERAS[0]["name"]

    snap1 = os.path.join(cfg.SNAPSHOTS_DIR, "snap_cam1.jpg")
    snap2 = os.path.join(cfg.SNAPSHOTS_DIR, "snap_cam2.jpg")
    cv2.imwrite(snap1, np.full((64, 64, 3), 200, dtype=np.uint8))
    cv2.imwrite(snap2, np.full((64, 64, 3), 100, dtype=np.uint8))

    foot1 = os.path.join(cfg.FOOTAGE_DIR, "cam1_clip.mp4")
    foot2 = os.path.join(cfg.FOOTAGE_DIR, "cam2_clip.mp4")
    with open(foot1, "wb") as fh:
        fh.write(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    with open(foot2, "wb") as fh:
        fh.write(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)

    f1_id = db.index_footage(
        cam1, "cam1_clip.mp4", "person", "2026-12-29 10:00:00", "2026-12-29 10:01:00", 1
    )
    f2_id = db.index_footage(
        "CAM-02 Rear", "cam2_clip.mp4", "person", "2026-12-29 10:00:00", "2026-12-29 10:01:00", 1
    )

    a1_id = db.insert_alert(
        cam1, "person", 88.0, "detection", "MEDIUM", snapshot_path="snap_cam1.jpg", footage_id=f1_id
    )
    a2_id = db.insert_alert(
        "CAM-02 Rear",
        "knife",
        94.0,
        "weapon",
        "CRITICAL",
        snapshot_path="snap_cam2.jpg",
        footage_id=f2_id,
    )

    admin_client = app.test_client()
    st, data = _login_as(admin_client, cfg.ADMIN_ID, cfg.ADMIN_PASSWORD)
    assert st == 200
    assert data["user"]["role"] == "admin"
    admin_csrf = data["csrf_token"]

    op_resp = admin_client.post(
        "/api/users",
        json={"username": "ops_jane", "password": "OperatorPass123!", "role": "operator"},
        headers=_csrf_headers(admin_csrf),
    )
    assert op_resp.status_code == 201
    assert "password_hash" not in op_resp.get_json()["user"]

    vw_resp = admin_client.post(
        "/api/users",
        json={
            "username": "view_bob",
            "password": "ViewerPass123!",
            "role": "viewer",
            "allowed_cameras": [cam1],
        },
        headers=_csrf_headers(admin_csrf),
    )
    assert vw_resp.status_code == 201
    viewer_id = vw_resp.get_json()["user"]["id"]

    # Viewer strict camera scoping & read-only enforcement
    viewer_client = app.test_client()
    vst, vdata = _login_as(viewer_client, "view_bob", "ViewerPass123!")
    assert vst == 200
    assert vdata["user"]["role"] == "viewer"
    v_csrf = vdata["csrf_token"]

    vcams = viewer_client.get("/api/cameras").get_json()["cameras"]
    assert [c["name"] for c in vcams] == [cam1]

    valerts = viewer_client.get("/api/alerts").get_json()["alerts"]
    assert [a["id"] for a in valerts] == [a1_id]

    assert viewer_client.get(f"/api/alerts/{a1_id}/snapshot").status_code == 200
    assert viewer_client.get(f"/api/alerts/{a2_id}/snapshot").status_code == 403
    assert viewer_client.get(f"/api/alerts/{a1_id}/history").status_code == 200
    assert viewer_client.get(f"/api/alerts/{a2_id}/history").status_code == 403

    assert viewer_client.get(f"/footage/id/{f1_id}").status_code == 200
    assert viewer_client.get(f"/footage/id/{f2_id}").status_code == 403
    assert viewer_client.get("/footage/cam2_clip.mp4").status_code == 403
    assert viewer_client.get(f"/footage/stream/{f2_id}").status_code == 403
    assert viewer_client.get("/api/stream/CAM-02%20Rear").status_code == 403

    # Viewer /api/system/health must only show permitted CAM-01 and omit notifications stats
    vh = viewer_client.get("/api/system/health").get_json()
    assert [c["name"] for c in vh["cameras"]["items"]] == [cam1]
    assert vh["cameras"]["total"] == 1
    assert "notifications" not in vh

    # Viewer /api/notifications/settings must redact sensitive destinations & ntfy_topic
    vnotif = viewer_client.get("/api/notifications/settings").get_json()["settings"]
    assert vnotif["ntfy_topic"] == ""
    assert vnotif["email_receiver"] == ""
    assert vnotif["telegram_chat_id"] == ""

    # Viewer forbidden from all write/admin/operator endpoints
    assert viewer_client.get("/api/users").status_code == 403
    assert viewer_client.get("/api/audit-logs").status_code == 403
    assert viewer_client.get("/api/faces").status_code == 403
    assert viewer_client.post("/api/demo/reset", headers=_csrf_headers(v_csrf)).status_code == 403
    assert (
        viewer_client.post("/api/demo/simulate-event", headers=_csrf_headers(v_csrf)).status_code
        == 403
    )
    assert viewer_client.patch(
        f"/api/cameras/{cam1}/state", json={"enabled": False}, headers=_csrf_headers(v_csrf)
    ).status_code == 403
    assert viewer_client.post(
        f"/api/alerts/acknowledge/{a1_id}", headers=_csrf_headers(v_csrf)
    ).status_code == 403
    assert viewer_client.patch(
        f"/api/alerts/{a1_id}/status", json={"status": "resolved"}, headers=_csrf_headers(v_csrf)
    ).status_code == 403
    assert viewer_client.post(
        "/api/zones",
        json={
            "camera_name": cam1,
            "name": "Z1",
            "zone_type": "roi",
            "points": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5]],
        },
        headers=_csrf_headers(v_csrf),
    ).status_code == 403
    assert viewer_client.patch(
        "/api/notifications/settings", json={"ntfy_enabled": True}, headers=_csrf_headers(v_csrf)
    ).status_code == 403

    # Operator permissions
    op_client = app.test_client()
    ost, odata = _login_as(op_client, "ops_jane", "OperatorPass123!")
    assert ost == 200
    o_csrf = odata["csrf_token"]

    assert op_client.patch(
        f"/api/cameras/{cam1}/state", json={"enabled": False}, headers=_csrf_headers(o_csrf)
    ).status_code == 200
    assert op_client.patch(
        f"/api/alerts/{a1_id}/status",
        json={"status": "acknowledged", "note": "Verified on camera"},
        headers=_csrf_headers(o_csrf),
    ).status_code == 200
    assert op_client.get("/api/users").status_code == 403
    assert op_client.post("/api/alerts/clear", headers=_csrf_headers(o_csrf)).status_code == 403
    assert (
        op_client.delete(f"/api/footage/{f1_id}", headers=_csrf_headers(o_csrf)).status_code == 403
    )
    assert op_client.get("/api/audit-logs").status_code == 403
    assert op_client.patch(
        "/api/notifications/settings", json={"cooldown_sec": 15}, headers=_csrf_headers(o_csrf)
    ).status_code == 403

    # Immediate session revocation on permission/status change
    upd = admin_client.patch(
        f"/api/users/{viewer_id}",
        json={"allowed_cameras": []},
        headers=_csrf_headers(admin_csrf),
    )
    assert upd.status_code == 200
    assert upd.get_json()["sessions_revoked"] is True
    assert viewer_client.get("/api/cameras").status_code == 401

    admin_client.patch(
        f"/api/users/{viewer_id}",
        json={"is_active": False},
        headers=_csrf_headers(admin_csrf),
    )
    re_st, _ = _login_as(viewer_client, "view_bob", "ViewerPass123!")
    assert re_st == 401

    # Admin can list and delete managed users
    ul = admin_client.get("/api/users")
    assert ul.status_code == 200
    assert ul.get_json()["count"] == 2
    del_u = admin_client.delete(f"/api/users/{viewer_id}", headers=_csrf_headers(admin_csrf))
    assert del_u.status_code == 200


@pytest.mark.integration
def test_sse_filters_events_by_viewer_camera_scope(reloaded_modules):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    app = reloaded_modules["app_module"].app
    from sentinel.events import event_bus

    cam1 = cfg.CAMERAS[0]["name"]
    db.upsert_camera_config(name="CAM-02 Secret", source="2", camera_type="webcam")
    db.create_user("view_sse", "ViewerPass123!", role="viewer", allowed_cameras=[cam1])

    client = app.test_client()
    st, _ = _login_as(client, "view_sse", "ViewerPass123!")
    assert st == 200

    resp = client.get("/api/events")
    assert resp.status_code == 200
    gen = resp.response

    first_chunk = next(gen).decode("utf-8")
    assert "event: connected" in first_chunk

    event_bus.publish("alert", {"id": 901, "camera_name": "CAM-02 Secret", "label": "knife"})
    event_bus.publish("alert", {"id": 902, "camera_name": cam1, "label": "person"})

    next_chunk = next(gen).decode("utf-8")
    resp.close()
    assert "CAM-02 Secret" not in next_chunk
    assert cam1 in next_chunk


# ── 2. DETECTION ZONES & PRIVACY MASK ENFORCEMENT ────────────


@pytest.mark.unit
def test_privacy_mask_blacks_out_pixels_and_zones_filter_detections():
    from sentinel.zones import (
        apply_privacy_masks,
        evaluate_detection_zones,
        validate_polygon,
    )

    with pytest.raises(ValueError):
        validate_polygon([[0.1, 0.1], [0.2, 0.2]])
    with pytest.raises(ValueError):
        validate_polygon([[0.0, 0.0], [1.5, 0.0], [0.5, 0.5]])

    zones = [
        {
            "name": "Window Mask",
            "zone_type": "privacy_mask",
            "enabled": True,
            "points": [[0.0, 0.0], [0.5, 0.0], [0.5, 0.5], [0.0, 0.5]],
        },
        {
            "name": "Vault Door",
            "zone_type": "restricted",
            "enabled": True,
            "points": [[0.6, 0.6], [1.0, 0.6], [1.0, 1.0], [0.6, 1.0]],
        },
        {
            "name": "Main Hall",
            "zone_type": "roi",
            "enabled": True,
            "points": [[0.1, 0.5], [0.9, 0.5], [0.9, 0.95], [0.1, 0.95]],
        },
    ]

    bright = np.full((200, 200, 3), 245, dtype=np.uint8)
    masked = apply_privacy_masks(bright, zones)
    assert masked is not bright
    assert tuple(int(v) for v in masked[40, 40]) == (14, 17, 22)
    assert tuple(int(v) for v in masked[150, 150]) == (245, 245, 245)

    keep, zname, restricted = evaluate_detection_zones((10, 10, 60, 60), bright.shape, zones)
    assert keep is False

    keep, zname, restricted = evaluate_detection_zones((140, 140, 180, 190), bright.shape, zones)
    assert keep is True
    assert zname == "Vault Door"
    assert restricted is True

    keep, zname, restricted = evaluate_detection_zones((40, 120, 80, 170), bright.shape, zones)
    assert keep is True
    assert zname == "Main Hall"
    assert restricted is False

    keep, zname, restricted = evaluate_detection_zones((140, 10, 180, 40), bright.shape, zones)
    assert keep is False


@pytest.mark.integration
def test_privacy_mask_applied_before_stream_and_recording(reloaded_modules):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    from sentinel.camera import CameraWorker, CooldownTracker
    from sentinel.detector import FaceRegistry, ModelManager
    from sentinel.events import EventBus
    from sentinel.notifier import NotificationWorker

    cam_name = cfg.CAMERAS[0]["name"]
    db.create_zone(
        camera_name=cam_name,
        name="Full Upper Privacy Mask",
        zone_type="privacy_mask",
        points=[[0.0, 0.0], [1.0, 0.0], [1.0, 0.5], [0.0, 0.5]],
        enabled=True,
    )

    class BrightFakeCap:
        def __init__(self):
            self.opened = True

        def isOpened(self):
            return self.opened

        def read(self):
            time.sleep(0.01)
            return True, np.full((180, 320, 3), 250, dtype=np.uint8)

        def release(self):
            self.opened = False

    worker = CameraWorker(
        {"id": 0, "name": cam_name, "type": "webcam", "enabled": True},
        model_manager=ModelManager(),
        face_registry=FaceRegistry(),
        notifier=NotificationWorker(max_queue_size=8),
        cooldowns=CooldownTracker(default_secs=60),
        bus=EventBus(),
        capture_factory=lambda _src: BrightFakeCap(),
    )
    worker.start()
    try:
        deadline = time.monotonic() + 3.0
        jpeg = None
        while time.monotonic() < deadline:
            jpeg = worker.get_latest_frame()
            if jpeg:
                break
            time.sleep(0.02)
    finally:
        worker.stop(timeout=3.0)

    assert jpeg is not None
    decoded = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None
    assert float(np.mean(decoded[60, 160])) < 35.0
    assert float(np.mean(decoded[130, 160])) > 200.0


# ── 3. ADVANCED CAMERA CONFIG, SSRF PROTECTION & SCHEDULES ───


@pytest.mark.integration
def test_camera_crud_ssrf_blocking_and_credential_redaction(reloaded_modules):
    cfg = reloaded_modules["config"]
    app = reloaded_modules["app_module"].app
    client = app.test_client()
    st, data = _login_as(client, cfg.ADMIN_ID, cfg.ADMIN_PASSWORD)
    assert st == 200
    csrf = data["csrf_token"]

    for bad_payload in (
        {"name": "Bad File", "type": "rtsp", "source": "file:///etc/passwd"},
        {"name": "Bad HTTP", "type": "rtsp", "source": "http://192.168.1.50/stream"},
        {"name": "Bad Meta", "type": "rtsp", "source": "rtsp://169.254.169.254:554/latest"},
        {"name": "Bad Loop", "type": "rtsp", "source": "rtsp://127.0.0.1:554/live"},
        {"name": "Bad CamIdx", "type": "webcam", "source": "99"},
    ):
        resp = client.post("/api/cameras", json=bad_payload, headers=_csrf_headers(csrf))
        assert resp.status_code == 400, f"Expected 400 for {bad_payload}"

    cam_pw_fixture = "TopSecretCamPass99"  # noqa: S105
    create_resp = client.post(
        "/api/cameras",
        json={
            "name": "CAM-02 Dock",
            "type": "rtsp",
            "source": f"rtsp://camadmin:{cam_pw_fixture}@192.168.10.42:554/stream1?token=abc",
            "enabled": False,
            "settings": {
                "person_conf": 0.4,
                "general_conf": 0.5,
                "motion_sensitivity": 0.75,
                "detection_categories": ["person", "vehicle"],
                "monitoring_schedule": {
                    "enabled": True,
                    "start": "08:00",
                    "end": "18:00",
                    "days": [0, 1, 2, 3, 4],
                },
            },
        },
        headers=_csrf_headers(csrf),
    )
    assert create_resp.status_code == 201
    body_text = create_resp.get_data(as_text=True)
    assert cam_pw_fixture not in body_text
    assert "camadmin" not in body_text
    assert "token=abc" not in body_text
    assert "rtsp://192.168.10.42:554/stream1" in body_text

    audit_text = client.get("/api/audit-logs").get_data(as_text=True)
    assert cam_pw_fixture not in audit_text

    upd = client.patch(
        "/api/cameras/CAM-02%20Dock",
        json={"settings": {"person_conf": 0.45}},
        headers=_csrf_headers(csrf),
    )
    assert upd.status_code == 200
    assert upd.get_json()["camera"]["settings"]["person_conf"] == 0.45

    # Test camera connection endpoint (bounded probe on invalid/unavailable webcam index)
    probe_resp = client.post(
        "/api/cameras/test",
        json={"type": "webcam", "source": "14"},
        headers=_csrf_headers(csrf),
    )
    assert probe_resp.status_code == 200
    assert "reachable" in probe_resp.get_json()

    # Zones CRUD via API
    z_create = client.post(
        "/api/zones",
        json={
            "camera_name": "CAM-02 Dock",
            "name": "Entry Gate",
            "zone_type": "restricted",
            "points": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.6], [0.1, 0.6]],
        },
        headers=_csrf_headers(csrf),
    )
    assert z_create.status_code == 201
    zone_id = z_create.get_json()["zone"]["id"]

    z_list = client.get("/api/zones?camera=CAM-02%20Dock")
    assert z_list.status_code == 200
    assert len(z_list.get_json()["zones"]) == 1

    z_upd = client.patch(
        f"/api/zones/{zone_id}",
        json={"enabled": False, "name": "Entry Gate Night"},
        headers=_csrf_headers(csrf),
    )
    assert z_upd.status_code == 200
    assert z_upd.get_json()["zone"]["enabled"] is False

    z_del = client.delete(f"/api/zones/{zone_id}", headers=_csrf_headers(csrf))
    assert z_del.status_code == 200

    del_resp = client.delete("/api/cameras/CAM-02%20Dock", headers=_csrf_headers(csrf))
    assert del_resp.status_code == 200


@pytest.mark.unit
def test_monitoring_schedule_daytime_and_overnight():
    from sentinel.zones import is_schedule_active

    day_sched = {"enabled": True, "start": "09:00", "end": "17:00", "days": [0, 1, 2, 3, 4]}
    assert is_schedule_active(day_sched, datetime(2026, 12, 28, 12, 0)) is True
    assert is_schedule_active(day_sched, datetime(2026, 12, 28, 20, 0)) is False
    assert is_schedule_active(day_sched, datetime(2026, 12, 27, 12, 0)) is False

    night_sched = {"enabled": True, "start": "22:00", "end": "06:00", "days": [0, 1, 2, 3, 4, 5, 6]}
    assert is_schedule_active(night_sched, datetime(2026, 12, 28, 23, 30)) is True
    assert is_schedule_active(night_sched, datetime(2026, 12, 28, 3, 15)) is True
    assert is_schedule_active(night_sched, datetime(2026, 12, 28, 14, 0)) is False


# ── 4. ALERT LIFECYCLE, NOTES, BULK ACK & CSV EXPORT ─────────


@pytest.mark.integration
def test_alert_lifecycle_notes_bulk_ack_and_csv_export(reloaded_modules):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    app = reloaded_modules["app_module"].app

    cam = cfg.CAMERAS[0]["name"]
    a1 = db.insert_alert(cam, "=CMD('calc')", 91.0, "detection", "HIGH")
    a2 = db.insert_alert(cam, "person", 80.0, "detection", "MEDIUM")

    client = app.test_client()
    _, login_data = _login_as(client, cfg.ADMIN_ID, cfg.ADMIN_PASSWORD)
    csrf = login_data["csrf_token"]

    res = client.patch(
        f"/api/alerts/{a1}/status",
        json={"status": "resolved", "note": "False positive reflection"},
        headers=_csrf_headers(csrf),
    )
    assert res.status_code == 200
    assert res.get_json()["alert"]["status"] == "resolved"
    assert res.get_json()["alert"]["source_kind"] == "human_reviewed"

    note_res = client.post(
        f"/api/alerts/{a1}/notes",
        json={"note": "Adjusted camera angle"},
        headers=_csrf_headers(csrf),
    )
    assert note_res.status_code == 201

    hist = client.get(f"/api/alerts/{a1}/history").get_json()["history"]
    assert len(hist) == 2

    bulk = client.post(
        "/api/alerts/bulk-acknowledge",
        json={"ids": [a2], "note": "Batch reviewed"},
        headers=_csrf_headers(csrf),
    )
    assert bulk.status_code == 200
    assert bulk.get_json()["updated"] == 1

    csv_resp = client.get("/api/alerts/export")
    assert csv_resp.status_code == 200
    csv_body = csv_resp.get_data(as_text=True)
    assert "'=CMD('calc')" in csv_body


# ── 5. NOTIFICATION SETTINGS, COOLDOWN & SAFE TEST ADAPTER ───


@pytest.mark.integration
def test_notification_settings_test_adapter_and_filtering(reloaded_modules, monkeypatch):
    cfg = reloaded_modules["config"]
    app = reloaded_modules["app_module"].app
    from sentinel import notifier as notifier_mod

    client = app.test_client()
    _, login_data = _login_as(client, cfg.ADMIN_ID, cfg.ADMIN_PASSWORD)
    csrf = login_data["csrf_token"]

    init_res = client.get("/api/notifications/settings")
    assert init_res.status_code == 200
    settings = init_res.get_json()["settings"]
    assert settings["email_enabled"] is False
    assert settings["telegram_enabled"] is False
    assert settings["ntfy_enabled"] is False
    assert settings["include_snapshot"] is False

    bad = client.patch(
        "/api/notifications/settings",
        json={"ntfy_url": "http://insecure.local"},
        headers=_csrf_headers(csrf),
    )
    assert bad.status_code == 400

    upd = client.patch(
        "/api/notifications/settings",
        json={
            "ntfy_enabled": True,
            "ntfy_url": "https://ntfy.sh",
            "ntfy_topic": "sentinel-test-topic",
            "min_severity": "HIGH",
            "cooldown_sec": 60,
        },
        headers=_csrf_headers(csrf),
    )
    assert upd.status_code == 200

    test_in_app = client.post(
        "/api/notifications/test",
        json={"channel": "in_app"},
        headers=_csrf_headers(csrf),
    )
    assert test_in_app.status_code == 200
    assert test_in_app.get_json()["ok"] is True

    sent_payloads: list[tuple[str, str]] = []
    monkeypatch.setattr(
        notifier_mod,
        "send_ntfy_sync",
        lambda subject, body, **kwargs: (sent_payloads.append((subject, body)), True)[1],
    )
    test_ntfy = client.post(
        "/api/notifications/test",
        json={"channel": "ntfy"},
        headers=_csrf_headers(csrf),
    )
    assert test_ntfy.status_code == 200
    assert test_ntfy.get_json()["ok"] is True
    assert len(sent_payloads) == 1

    worker = notifier_mod.NotificationWorker(max_queue_size=8)
    assert worker.send_alert("Motion", "Low sev", severity="LOW", alert_type="detection") is False
    assert worker.send_alert("Threat", "High sev", severity="HIGH", alert_type="weapon") is True
    assert worker.send_alert("Threat", "High sev", severity="HIGH", alert_type="weapon") is False

    # Test unconfigured email & telegram fail cleanly without leaking secrets
    t_email = client.post(
        "/api/notifications/test",
        json={"channel": "email"},
        headers=_csrf_headers(csrf),
    )
    assert t_email.status_code == 200
    assert t_email.get_json()["ok"] is False

    t_tg = client.post(
        "/api/notifications/test",
        json={"channel": "telegram"},
        headers=_csrf_headers(csrf),
    )
    assert t_tg.status_code == 200
    assert t_tg.get_json()["ok"] is False

    logs = client.get("/api/notifications/logs").get_json()["logs"]
    assert len(logs) >= 4


# ── 6. ISOLATED COLLEGE DEMONSTRATION MODE ───────────────────


@pytest.mark.integration
def test_demo_mode_is_completely_isolated_from_production(reloaded_modules, monkeypatch):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    app = reloaded_modules["app_module"].app
    from sentinel import notifier as notifier_mod

    def _forbid(*_args, **_kwargs):
        raise AssertionError("Demo mode must NEVER call external notifiers")

    monkeypatch.setattr(notifier_mod, "send_email_sync", _forbid)
    monkeypatch.setattr(notifier_mod, "send_ntfy_sync", _forbid)
    monkeypatch.setattr(notifier_mod, "send_telegram_sync", _forbid)

    prod_alerts_before = len(db.get_alerts(limit=100))
    prod_footage_before = len(db.get_footage_list(limit=100))

    client = app.test_client()
    _, login_data = _login_as(client, cfg.ADMIN_ID, cfg.ADMIN_PASSWORD)
    csrf = login_data["csrf_token"]

    overview = client.get("/api/demo/overview?role=viewer")
    assert overview.status_code == 200
    ov_data = overview.get_json()
    assert ov_data["isolated"] is True
    assert ov_data["simulated"] is True
    assert len(ov_data["cameras"]) == 1

    sim = client.post(
        "/api/demo/simulate-event",
        json={"label": "person", "severity": "HIGH"},
        headers=_csrf_headers(csrf),
    )
    assert sim.status_code == 201
    demo_alert_id = sim.get_json()["alert"]["id"]

    upd = client.patch(
        f"/api/demo/alerts/{demo_alert_id}/status",
        json={"status": "resolved", "note": "Classroom walkthrough"},
        headers=_csrf_headers(csrf),
    )
    assert upd.status_code == 200

    cam_name = ov_data["cameras"][0]["name"]
    stream_resp = client.get(f"/api/demo/stream/{cam_name}")
    assert stream_resp.status_code == 200
    first_frame = next(stream_resp.response)
    stream_resp.close()
    assert b"image/jpeg" in first_frame

    rec_id = ov_data["recordings"][0]["id"]
    vid_resp = client.get(f"/api/demo/footage/{rec_id}")
    assert vid_resp.status_code == 200

    reset = client.post("/api/demo/reset", headers=_csrf_headers(csrf))
    assert reset.status_code == 200

    assert len(db.get_alerts(limit=100)) == prod_alerts_before
    assert len(db.get_footage_list(limit=100)) == prod_footage_before


@pytest.mark.unit
def test_zone_overlays_and_camera_settings_validation():
    import config
    from sentinel.camera import CameraManager
    from sentinel.detector import ModelManager
    from sentinel.zones import draw_zone_overlays, validate_camera_settings

    # Verify default CameraManager() initializes a real ModelManager (regression for CRITICAL fix)
    mgr = CameraManager(cameras_cfg=[])
    assert isinstance(mgr.model_manager, ModelManager)

    # Verify redact_camera_source strips passwords containing '?'/'#' and query tokens
    assert (
        config.redact_camera_source("rtsp://u:p?x#y@192.168.1.9:554/live?auth=secret")
        == "rtsp://192.168.1.9:554/live"
    )

    frame = np.zeros((180, 320, 3), dtype=np.uint8)
    zones = [
        {
            "name": "Zone A",
            "zone_type": "roi",
            "enabled": True,
            "points": [[0.1, 0.1], [0.4, 0.1], [0.4, 0.4]],
        },
        {
            "name": "Zone B",
            "zone_type": "restricted",
            "enabled": True,
            "points": [[0.5, 0.5], [0.9, 0.5], [0.9, 0.9]],
        },
        {
            "name": "Mask C",
            "zone_type": "privacy_mask",
            "enabled": True,
            "points": [[0.6, 0.1], [0.9, 0.1], [0.9, 0.3]],
        },
    ]
    drawn = draw_zone_overlays(frame, zones)
    assert drawn is not None and int(np.sum(drawn)) > 0

    with pytest.raises(ValueError):
        validate_camera_settings({"person_conf": 2.0})
    with pytest.raises(ValueError):
        validate_camera_settings({"detection_categories": ["invalid_cat"]})
    with pytest.raises(ValueError):
        validate_camera_settings(
            {
                "monitoring_schedule": {
                    "enabled": True,
                    "start": "99:99",
                    "end": "10:00",
                    "days": [0],
                }
            }
        )


@pytest.mark.unit
def test_notification_test_adapters_and_db_authoritative_override(
    reloaded_modules, monkeypatch
):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    from sentinel import notifier

    # 1. Missing env credentials / destinations return structured test_failed results
    monkeypatch.setattr(cfg, "EMAIL_SENDER", "")
    monkeypatch.setattr(cfg, "EMAIL_PASSWORD", "")
    assert notifier.send_test_notification("email")["ok"] is False
    assert notifier.send_test_notification("ntfy")["ok"] is False
    monkeypatch.setattr(cfg, "TELEGRAM_BOT_TOKEN", "")
    assert notifier.send_test_notification("telegram")["ok"] is False

    # 2. Pre-UI env override works before DB customization
    worker = notifier.NotificationWorker(max_queue_size=8)
    monkeypatch.setattr(cfg, "EMAIL_ENABLED", True)
    assert worker.send_alert("Pre-UI Alert", "body", severity="HIGH") is True

    # 3. Configure destinations in DB + mocked adapter delivery (success & failure)
    db.update_notification_settings(
        {
            "email_enabled": False,
            "in_app_enabled": True,
            "email_receiver": "ops@example.local",
            "ntfy_url": "https://ntfy.sh",
            "ntfy_topic": "sentinel-ci-topic",
            "telegram_chat_id": "-100123456",
        }
    )
    # DB-authoritative override: once saved via UI, email_enabled=False overrides env True
    assert worker.send_alert("Post-UI Alert", "body", severity="HIGH") is False

    monkeypatch.setattr(cfg, "EMAIL_SENDER", "alerts@example.local")
    monkeypatch.setattr(cfg, "EMAIL_PASSWORD", "test-app-pass")  # noqa: S105
    monkeypatch.setattr(cfg, "TELEGRAM_BOT_TOKEN", "123456:TESTTOKEN")
    monkeypatch.setattr(notifier, "send_email_sync", lambda *a, **kw: True)
    monkeypatch.setattr(notifier, "send_ntfy_sync", lambda *a, **kw: True)
    monkeypatch.setattr(notifier, "send_telegram_sync", lambda *a, **kw: True)

    assert notifier.send_test_notification("email")["ok"] is True
    assert notifier.send_test_notification("ntfy")["ok"] is True
    assert notifier.send_test_notification("telegram")["ok"] is True

    def _boom(*_a, **_kw):
        raise RuntimeError("upstream timeout")

    monkeypatch.setattr(notifier, "send_email_sync", _boom)
    monkeypatch.setattr(notifier, "send_ntfy_sync", _boom)
    monkeypatch.setattr(notifier, "send_telegram_sync", _boom)
    assert notifier.send_test_notification("email")["ok"] is False
    assert notifier.send_test_notification("ntfy")["ok"] is False
    assert notifier.send_test_notification("telegram")["ok"] is False


@pytest.mark.unit
def test_zone_validators_and_webhook_ssrf_edges():
    from sentinel.zones import (
        test_camera_connection,
        validate_camera_name,
        validate_camera_source,
        validate_https_webhook_url,
        validate_polygon,
        validate_zone_name,
        validate_zone_type,
    )

    assert validate_zone_name("Main Gate") == "Main Gate"
    assert validate_zone_type("PRIVACY_MASK") == "privacy_mask"
    assert validate_camera_name("CAM-09 Roof") == "CAM-09 Roof"
    assert validate_camera_source("rtsps://192.168.1.25:322/h264", "rtsp", resolve_dns=False) == (
        "rtsps://192.168.1.25:322/h264",
        "rtsp",
    )
    assert (
        validate_https_webhook_url("https://ntfy.sh/sentinel", resolve_dns=False)
        == "https://ntfy.sh/sentinel"
    )

    for bad_zone in ("", "   ", "Bad<script>", "x" * 90):
        with pytest.raises(ValueError):
            validate_zone_name(bad_zone)
    with pytest.raises(ValueError):
        validate_zone_type("unknown_type")
    for bad_poly in (
        [[0.1, 0.1], [0.2, 0.2]],
        [[0.1, 0.1], [0.1, 0.1], [0.1, 0.1]],
        [[1.5, 0.1], [0.2, 0.2], [0.3, 0.3]],
        "not-a-list",
    ):
        with pytest.raises(ValueError):
            validate_polygon(bad_poly)
    for bad_src in (
        ("rtsp://224.0.0.1:554/stream", "rtsp"),
        ("rtsp://0.0.0.0:554/stream", "rtsp"),
        ("rtsp://localhost:554/stream", "rtsp"),
        ("rtsp://192.168.1.10:99999/stream", "rtsp"),
        ("ftp://192.168.1.10/stream", "rtsp"),
        ("bad-index", "webcam"),
        ("0", "invalid_type"),
    ):
        with pytest.raises(ValueError):
            validate_camera_source(bad_src[0], bad_src[1], resolve_dns=False)
    for bad_hook in (
        "http://ntfy.sh",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/latest",
        "https://10.0.0.1/internal",
        "https://user:pass@ntfy.sh/hook",
        "",
    ):
        with pytest.raises(ValueError):
            validate_https_webhook_url(bad_hook, resolve_dns=False)

    with pytest.raises(ValueError):
        test_camera_connection("file:///etc/passwd", "rtsp")
