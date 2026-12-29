"""Regression tests for pre-push security, RBAC, SSRF, CSP, and key-rotation remediations."""

from __future__ import annotations

import hashlib
import importlib
import socket
import sys
from unittest.mock import MagicMock

import pytest


def _reload_config():
    if "config" in sys.modules:
        del sys.modules["config"]
    return importlib.import_module("config")


@pytest.mark.unit
@pytest.mark.security
def test_database_rotate_camera_credentials_persists_key_file(reloaded_modules, tmp_path):
    """database.rotate_camera_credentials must forward persist_key_file=True cleanly."""
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    from sentinel import crypto

    key_file = tmp_path / ".credentials.key"
    cfg.CREDENTIALS_ENCRYPTION_KEY = ""
    cfg.CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS = ()
    cfg.CREDENTIALS_KEY_FILE = str(key_file)
    cfg.CREDENTIALS_AUTO_GENERATE_KEY = True

    old_key = crypto.generate_encryption_key()
    key_file.write_text(old_key, encoding="utf-8")

    rtsp_url = "rtsp://camuser:campass@192.168.40.10:554/stream1"
    db.upsert_camera_config(
        name="CAM-ROTATE",
        source=rtsp_url,
        camera_type="rtsp",
        only_create=True,
    )

    new_key = crypto.generate_encryption_key()
    rotated = db.rotate_camera_credentials(new_key, persist_key_file=True)
    assert rotated == 1
    assert key_file.read_text(encoding="utf-8").strip() == new_key

    # Verify decryption succeeds strictly from the persisted key file
    cfg.CREDENTIALS_ENCRYPTION_KEY = ""
    cfg.CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS = ()
    decrypted, cam_type = db.get_camera_runtime_source("CAM-ROTATE")
    assert cam_type == "rtsp"
    assert decrypted == rtsp_url


@pytest.mark.unit
@pytest.mark.security
def test_pathless_rtsp_redaction_strips_query_fragment_and_params(isolated_env):
    cfg = _reload_config()

    assert (
        cfg.redact_camera_source("rtsp://user:secret@192.168.1.10:554?token=abc123")
        == "rtsp://192.168.1.10:554"
    )
    assert (
        cfg.redact_camera_source("rtsp://user:secret@192.168.1.10:554#fragsecret")
        == "rtsp://192.168.1.10:554"
    )
    assert (
        cfg.redact_camera_source("rtsp://user:secret@192.168.1.10:554;auth=xyz")
        == "rtsp://192.168.1.10:554"
    )
    assert (
        cfg.redact_camera_source("rtsp://192.168.1.10:554?apikey=leaked")
        == "rtsp://192.168.1.10:554"
    )
    assert (
        cfg.redact_camera_source("rtsp://user:p?w#d@192.168.1.10:554?token=abc")
        == "rtsp://192.168.1.10:554"
    )
    assert (
        cfg.redact_camera_source("rtsp://user:pa/ss@192.168.1.10:554/stream")
        == "[redacted-url]"
    )
    assert (
        cfg.redact_camera_source("rtsp://user:pass@192.168.1.10:554?token=abc/SECRET")
        == "rtsp://192.168.1.10:554"
    )
    assert (
        cfg.redact_camera_source("rtsp://user:pass@192.168.1.10:554#frag/SECRET")
        == "rtsp://192.168.1.10:554"
    )
    assert (
        cfg.redact_camera_source("rtsp://user:pass@192.168.1.10:554;auth=a/SECRET")
        == "rtsp://192.168.1.10:554"
    )
    assert (
        cfg.redact_camera_source("rtsp://user:pass@192.168.1.10:554?foo=@bar")
        == "[redacted-url]"
    )


@pytest.mark.unit
@pytest.mark.security
def test_ssrf_blocks_ipv6_imds_obfuscated_ips_port_zero_and_dns_rebinding(
    reloaded_modules, monkeypatch
):
    from sentinel import camera as camera_mod
    from sentinel import notifier as notifier_mod
    from sentinel.zones import (
        pin_rtsp_url_to_ip,
        resolve_https_webhook_target,
        validate_camera_source,
        validate_https_webhook_url,
    )

    # AWS IPv6 IMDS (including zone ID), 6to4 loopback & obfuscated numeric IPv4 literals blocked
    for blocked in (
        "rtsp://[fd00:ec2::254]:554/stream",
        "rtsp://[fd00:ec2::254%25eth0]:554/stream",
        "rtsp://[fd00:ec2::254%eth0]:554/stream",
        "rtsp://[2002:7f00:0001::]:554/stream",
        "rtsp://127.1:554/stream",
        "rtsp://2130706433:554/stream",
        "rtsp://0x7f000001:554/stream",
        "rtsp://0177.0.0.1:554/stream",
    ):
        with pytest.raises(ValueError):
            validate_camera_source(blocked, "rtsp", resolve_dns=False)

    # Plain rtsp:// hostname is pinned to resolved IP; rtsps:// keeps hostname for TLS SNI
    assert (
        pin_rtsp_url_to_ip("rtsp://u:p@cam.lan:554/live?x=1", "192.168.1.50")
        == "rtsp://u:p@192.168.1.50:554/live?x=1"
    )
    assert (
        pin_rtsp_url_to_ip("rtsps://u:p@cam.lan:322/live", "192.168.1.50")
        == "rtsps://u:p@cam.lan:322/live"
    )

    # Webhook blocks port 0, IPv6 IMDS, and obfuscated IPs
    for bad_hook in (
        "https://example.com:0/hook",
        "https://[fd00:ec2::254]/latest",
        "https://127.1/hook",
        "https://2130706433/hook",
    ):
        with pytest.raises(ValueError):
            validate_https_webhook_url(bad_hook, resolve_dns=False)

    # DNS resolution returning loopback is rejected for webhook target
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))
        ],
    )
    with pytest.raises(ValueError, match="restricted"):
        resolve_https_webhook_target("https://rebind.example.test")

    # CameraWorker._open_capture blocks RTSP source when DNS resolves to loopback
    worker = camera_mod.CameraWorker(
        cam_cfg={
            "name": "CAM-REBIND",
            "id": "rtsp://rebind.example.test:554/live",
            "type": "rtsp",
        },
        model_manager=MagicMock(),
        face_registry=MagicMock(),
        notifier=MagicMock(),
        cooldowns=MagicMock(),
    )
    assert worker._open_capture() is None

    # Pinned HTTPS connection falls back across validated IPs and preserves SNI=hostname
    ipv6_pub = "2606:2800:220:1:248:1893:25c8:1946"
    public_ip = "93.184.216.34"
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kw: [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ipv6_pub, port, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (public_ip, port)),
        ],
    )
    url, host, port, pinned_ips = resolve_https_webhook_target("https://ntfy.example.test")
    assert url == "https://ntfy.example.test"
    assert host == "ntfy.example.test"
    assert port == 443
    assert pinned_ips == [ipv6_pub, public_ip]

    connect_targets: list[tuple[str, int]] = []
    sni_hosts: list[str] = []

    class _FakeSock:
        def close(self):
            pass

    def _fake_create_conn(addr, timeout=None):
        connect_targets.append(addr)
        if ":" in addr[0]:
            raise OSError("IPv6 unreachable on IPv4-only host")
        return _FakeSock()

    fake_ctx = MagicMock()
    fake_ctx.wrap_socket.side_effect = lambda sock, server_hostname=None: (
        sni_hosts.append(server_hostname),
        sock,
    )[1]
    monkeypatch.setattr(notifier_mod.socket, "create_connection", _fake_create_conn)
    pinned_conn = notifier_mod._PinnedHTTPSConnection(
        host, port, pinned_ips=pinned_ips, timeout=5, context=fake_ctx
    )
    pinned_conn.connect()
    assert connect_targets == [("2606:2800:220:1:248:1893:25c8:1946", 443), (public_ip, 443)]
    assert sni_hosts == ["ntfy.example.test"]


@pytest.mark.unit
@pytest.mark.security
def test_sync_configured_cameras_validates_rtsp_even_if_type_defaults_to_webcam(reloaded_modules):
    db = reloaded_modules["db"]
    db.sync_configured_cameras(
        [
            {"name": "CAM-SSRF-ENV", "id": "rtsp://127.0.0.1:554/live", "type": "webcam"},
            {"name": "CAM-LAN-ENV", "id": "rtsp://u:p@192.168.50.10:554/live", "type": "webcam"},
        ]
    )
    assert db.get_camera_by_name("CAM-SSRF-ENV") is None
    lan = db.get_camera_by_name("CAM-LAN-ENV")
    assert lan is not None
    assert lan["camera_type"] == "rtsp"
    assert lan["source"] == "rtsp://192.168.50.10:554/live"


@pytest.mark.unit
@pytest.mark.security
def test_non_loopback_bind_requires_https_or_explicit_insecure_opt_in(isolated_env, monkeypatch):
    monkeypatch.setenv("FLASK_HOST", "0.0.0.0")  # noqa: S104
    monkeypatch.setenv("ALLOW_NON_LOCAL_BIND", "true")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.delenv("ALLOW_INSECURE_NON_LOCAL_HTTP", raising=False)
    cfg = _reload_config()
    with pytest.raises(ValueError, match="SESSION_COOKIE_SECURE"):
        cfg.validate_security_config()

    monkeypatch.setenv("SESSION_COOKIE_SECURE", "true")
    cfg_https = _reload_config()
    cfg_https.validate_security_config()

    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("ALLOW_INSECURE_NON_LOCAL_HTTP", "true")
    cfg_optin = _reload_config()
    cfg_optin.validate_security_config()

    # Non-loopback STREAM_HOST also requires ALLOW_INSECURE_NON_LOCAL_HTTP=true
    monkeypatch.setenv("FLASK_HOST", "127.0.0.1")
    monkeypatch.setenv("STREAM_HOST", "0.0.0.0")  # noqa: S104
    monkeypatch.setenv("ALLOW_INSECURE_NON_LOCAL_HTTP", "false")
    cfg_stream = _reload_config()
    with pytest.raises(ValueError, match="STREAM_HOST"):
        cfg_stream.validate_security_config()


@pytest.mark.integration
@pytest.mark.security
def test_missing_frontend_dist_returns_503_with_strict_csp(reloaded_modules, tmp_path, monkeypatch):
    cfg = reloaded_modules["config"]
    app_mod = reloaded_modules["app_module"]
    monkeypatch.setattr(cfg, "BASE_DIR", str(tmp_path))

    test_app = app_mod.create_app()
    test_app.config["TESTING"] = True
    c = test_app.test_client()

    for path in ("/", "/live", "/settings"):
        resp = c.get(path)
        assert resp.status_code == 503
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "'unsafe-inline'" not in csp
        assert "fonts.googleapis.com" not in csp
        assert "script-src 'self'" in csp
        assert "<script" not in resp.get_data(as_text=True).lower()


@pytest.mark.integration
@pytest.mark.security
def test_camera_rename_and_delete_sync_viewer_permissions_and_revoke_sessions(
    authed_client, reloaded_modules
):
    c, csrf = authed_client
    db = reloaded_modules["db"]
    app_mod = reloaded_modules["app_module"]
    origin = reloaded_modules["paths"]["env"]["DASHBOARD_PUBLIC_URL"]
    headers = {"X-CSRF-Token": csrf, "Origin": origin}

    # Create two cameras
    r1 = c.post(
        "/api/cameras",
        json={"name": "CAM-OLD", "source": "0", "camera_type": "webcam"},
        headers=headers,
    )
    assert r1.status_code == 201
    r2 = c.post(
        "/api/cameras",
        json={"name": "CAM-KEEP", "source": "1", "camera_type": "webcam"},
        headers=headers,
    )
    assert r2.status_code == 201

    # Create viewer scoped to both cameras and log viewer in
    u_resp = c.post(
        "/api/users",
        json={
            "username": "viewer_sync",
            "password": "ViewerSync!Password2026",
            "role": "viewer",
            "allowed_cameras": ["CAM-OLD", "CAM-KEEP"],
        },
        headers=headers,
    )
    assert u_resp.status_code == 201
    uid = u_resp.get_json()["user"]["id"]

    viewer_client = app_mod.app.test_client()
    v_login = viewer_client.post(
        "/api/auth/login",
        json={"username": "viewer_sync", "password": "ViewerSync!Password2026"},
        headers={"Origin": origin},
    )
    assert v_login.status_code == 200

    # Rename CAM-OLD -> CAM-NEW: viewer scope updates and old session is revoked
    ren = c.patch(
        "/api/cameras/CAM-OLD",
        json={"name": "CAM-NEW", "camera_type": "webcam"},
        headers=headers,
    )
    assert ren.status_code == 200
    updated_user = db.get_user_by_id(uid)
    assert updated_user is not None
    assert updated_user["allowed_cameras"] == ["CAM-NEW", "CAM-KEEP"]
    assert viewer_client.get("/api/cameras").status_code == 401

    # Re-login viewer, confirm access to CAM-NEW, then delete CAM-NEW
    assert (
        viewer_client.post(
            "/api/auth/login",
            json={"username": "viewer_sync", "password": "ViewerSync!Password2026"},
            headers={"Origin": origin},
        ).status_code
        == 200
    )
    assert c.delete("/api/cameras/CAM-NEW", headers=headers).status_code == 200

    # Viewer scope scrubbed and active viewer session revoked
    after_del = db.get_user_by_id(uid)
    assert after_del is not None
    assert after_del["allowed_cameras"] == ["CAM-KEEP"]
    assert viewer_client.get("/api/cameras").status_code == 401

    # Recreating CAM-NEW must NOT re-grant access to viewer_sync
    assert (
        c.post(
            "/api/cameras",
            json={"name": "CAM-NEW", "source": "2", "camera_type": "webcam"},
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        viewer_client.post(
            "/api/auth/login",
            json={"username": "viewer_sync", "password": "ViewerSync!Password2026"},
            headers={"Origin": origin},
        ).status_code
        == 200
    )
    visible_names = [cam["name"] for cam in viewer_client.get("/api/cameras").get_json()["cameras"]]
    assert visible_names == ["CAM-KEEP"]


@pytest.mark.integration
@pytest.mark.security
def test_viewer_system_health_and_sse_scoping(authed_client, reloaded_modules):
    c, csrf = authed_client
    db = reloaded_modules["db"]
    app_mod = reloaded_modules["app_module"]
    origin = reloaded_modules["paths"]["env"]["DASHBOARD_PUBLIC_URL"]
    headers = {"X-CSRF-Token": csrf, "Origin": origin}

    # Add two cameras with distinct FPS and a footage item on CAM-SECRET
    assert (
        c.post(
            "/api/cameras",
            json={"name": "CAM-PUBLIC", "source": "0", "camera_type": "webcam"},
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        c.post(
            "/api/cameras",
            json={"name": "CAM-SECRET", "source": "1", "camera_type": "webcam"},
            headers=headers,
        ).status_code
        == 201
    )
    db.update_camera_status("CAM-PUBLIC", "online", fps=12.0, ai_fps=3.0)
    db.update_camera_status("CAM-SECRET", "online", fps=30.0, ai_fps=9.0)
    db.index_footage(
        "CAM-SECRET",
        "secret_clip.mp4",
        "motion",
        "2026-12-29 10:00:00",
        "2026-12-29 10:01:00",
        size_kb=512,
    )

    # Create viewer scoped only to CAM-PUBLIC
    assert (
        c.post(
            "/api/users",
            json={
                "username": "viewer_health",
                "password": "ViewerHealth!Pass2026",
                "role": "viewer",
                "allowed_cameras": ["CAM-PUBLIC"],
            },
            headers=headers,
        ).status_code
        == 201
    )
    vc = app_mod.app.test_client()
    assert (
        vc.post(
            "/api/auth/login",
            json={"username": "viewer_health", "password": "ViewerHealth!Pass2026"},
            headers={"Origin": origin},
        ).status_code
        == 200
    )

    health = vc.get("/api/system/health").get_json()
    assert "notifications" not in health
    assert health["cameras"]["total"] == 1
    assert [cam["name"] for cam in health["cameras"]["items"]] == ["CAM-PUBLIC"]
    assert health["engine"]["fps"] == 12.0
    assert health["engine"]["ai_fps"] == 3.0
    assert health["storage"]["footage_files"] == 0

    # Verify SSE strips global health metrics and blocks unscoped/other-camera events
    resp = vc.get("/api/events", buffered=False)
    it = resp.response
    first_chunk = next(it)
    assert b"event: connected" in first_chunk

    app_mod.event_bus.publish(
        "health",
        {"engine_status": "online", "fps": 42.0, "ai_fps": 6.0, "cameras_online": 2},
    )
    app_mod.event_bus.publish("alert", {"camera_name": "CAM-SECRET", "label": "person"})
    app_mod.event_bus.publish("alert", {"camera_name": "CAM-PUBLIC", "label": "person"})

    health_chunk = next(it)
    assert b"event: health" in health_chunk
    assert b'"engine_status":"online"' in health_chunk.replace(b" ", b"")
    assert b"cameras_online" not in health_chunk
    assert b"42.0" not in health_chunk

    alert_chunk = next(it)
    assert b"CAM-PUBLIC" in alert_chunk
    assert b"CAM-SECRET" not in alert_chunk
    resp.close()


@pytest.mark.unit
@pytest.mark.security
def test_csv_bom_and_yolo_sha256_integrity(reloaded_modules, tmp_path):
    from sentinel.detector import ModelManager
    from sentinel.routes_phase4 import _safe_csv_cell

    assert _safe_csv_cell("\ufeff=1+1").startswith("'")
    assert _safe_csv_cell(" \ufeff \ufeff+SUM(A1)").startswith("'")
    assert _safe_csv_cell("|cmd").startswith("'")

    cfg = reloaded_modules["config"]
    dummy_weights = tmp_path / "dummy.pt"
    dummy_weights.write_bytes(b"not-real-weights")
    cfg.YOLO_MODEL_PATH = str(dummy_weights)
    cfg.YOLO_MODEL_SHA256 = hashlib.sha256(b"different-content").hexdigest()

    mgr = ModelManager()
    assert mgr.load() is False
    assert mgr.status in ("error", "unavailable")
    if mgr.status == "error":
        assert "SHA-256" in (mgr.last_error or "")
