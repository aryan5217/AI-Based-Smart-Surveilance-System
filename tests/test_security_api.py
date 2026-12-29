"""Phase 1 security, authorization, XSS, CSRF, path containment, and Range streaming tests."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image


def _make_png_bytes(width: int = 32, height: int = 32) -> bytes:
    img = Image.new("RGB", (width, height), color=(12, 34, 56))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.integration
@pytest.mark.security
def test_unauthenticated_endpoints_blocked_and_no_info_leak(client):
    # Protected endpoints must reject unauthenticated callers
    for method, path in (
        ("GET", "/api/alerts"),
        ("GET", "/api/stats"),
        ("GET", "/api/analytics"),
        ("GET", "/api/footage"),
        ("GET", "/api/faces"),
        ("GET", "/api/audit-logs"),
        ("GET", "/api/stream/CAM-01%20Main%20Entrance"),
    ):
        resp = client.open(path, method=method)
        assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"

    # Dead ALPR endpoint must not be publicly accessible (blocked by auth -> 401; 404 when authed)
    assert client.get("/api/plates").status_code == 401

    # /api/alert must NOT allow unauthenticated injection
    resp = client.post("/api/alert", json={"label": "knife", "severity": "CRITICAL"})
    assert resp.status_code in (401, 403, 404)

    # /api/config must not leak camera_name or stream_url before login
    cfg_resp = client.get("/api/config")
    assert cfg_resp.status_code == 200
    cfg_data = cfg_resp.get_json()
    assert cfg_data["authenticated"] is False
    assert "camera_name" not in cfg_data
    assert "stream_url" not in cfg_data

    # /api/health must return minimal info when unauthenticated
    health_resp = client.get("/api/health")
    assert health_resp.status_code == 200
    assert health_resp.get_json() == {"status": "ok"}


@pytest.mark.integration
@pytest.mark.security
def test_security_headers_and_cors_restricted(client):
    resp = client.get("/api/config", headers={"Origin": "https://evil.example.com"})
    assert resp.headers.get("Access-Control-Allow-Origin") != "https://evil.example.com"
    assert resp.headers.get("Access-Control-Allow-Origin") != "*"
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("Referrer-Policy") == "no-referrer"
    assert "Content-Security-Policy" in resp.headers
    assert "no-store" in resp.headers.get("Cache-Control", "")


@pytest.mark.integration
@pytest.mark.security
def test_login_rate_limiting_and_session_revocation_on_logout(reloaded_modules):
    flask_app = reloaded_modules["app_module"].app
    flask_app.config["TESTING"] = True
    c = flask_app.test_client()
    env = reloaded_modules["paths"]["env"]

    # Exceed login rate limit
    for _ in range(5):
        r = c.post(
            "/api/auth/login",
            json={"admin_id": env["ADMIN_ID"], "password": "wrong-password"},
            headers={"Origin": env["DASHBOARD_PUBLIC_URL"]},
        )
        assert r.status_code == 401

    locked = c.post(
        "/api/auth/login",
        json={"admin_id": env["ADMIN_ID"], "password": env["ADMIN_PASSWORD"]},
        headers={"Origin": env["DASHBOARD_PUBLIC_URL"]},
    )
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers

    # Reset rate limiter and test logout invalidates captured cookie
    reloaded_modules["app_module"]._login_limiter.reset()
    ok = c.post(
        "/api/auth/login",
        json={"admin_id": env["ADMIN_ID"], "password": env["ADMIN_PASSWORD"]},
        headers={"Origin": env["DASHBOARD_PUBLIC_URL"]},
    )
    assert ok.status_code == 200
    csrf = ok.get_json()["csrf_token"]
    cookie_header = ok.headers.get("Set-Cookie")
    assert cookie_header

    logout_resp = c.post(
        "/api/auth/logout",
        headers={"X-CSRF-Token": csrf, "Origin": env["DASHBOARD_PUBLIC_URL"]},
    )
    assert logout_resp.status_code == 200

    # Replay captured session cookie on a fresh client — must be rejected!
    replay_client = flask_app.test_client()
    raw_cookie = cookie_header.split(";", 1)[0]
    name, val = raw_cookie.split("=", 1)
    replay_client.set_cookie(name, val)
    assert replay_client.get("/api/stats").status_code == 401


@pytest.mark.integration
@pytest.mark.security
def test_csrf_enforced_on_state_changing_endpoints(authed_client, reloaded_modules):
    c, csrf = authed_client
    db = reloaded_modules["db"]
    db.insert_alert("CAM-01", "person", 90.0, "detection", "MEDIUM")
    alert_id = db.get_alerts(limit=1)[0]["id"]

    # Missing CSRF token must fail with 403
    assert c.post(f"/api/alerts/acknowledge/{alert_id}").status_code == 403
    assert c.post("/api/alerts/clear").status_code == 403

    # Valid CSRF token succeeds
    ok = c.post(
        f"/api/alerts/acknowledge/{alert_id}",
        headers={"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"},
    )
    assert ok.status_code == 200


@pytest.mark.integration
@pytest.mark.security
def test_reflected_xss_fixed_on_missing_footage(authed_client):
    c, _ = authed_client
    resp = c.get("/footage/<script>alert(1)</script>.mp4")
    assert resp.status_code == 404
    assert resp.is_json
    assert "<script>" not in resp.get_data(as_text=True)


@pytest.mark.integration
@pytest.mark.security
def test_path_containment_blocks_outside_read_and_delete(authed_client, reloaded_modules):
    c, csrf = authed_client
    db = reloaded_modules["db"]
    outside_file: Path = reloaded_modules["paths"]["tmp_path"] / "secret_outside.mp4"
    outside_file.write_bytes(b"SENSITIVE_DATA")

    # Insert malicious DB row pointing outside FOOTAGE_DIR
    db.index_footage(
        "CAM-01", str(outside_file), "test", "2026-01-01 00:00:00", "2026-01-01 00:01:00", 1
    )
    footage_id = db.get_footage_list(limit=1)[0]["id"]

    # Stream & delete must NOT access or delete the outside file
    assert c.get(f"/footage/id/{footage_id}").status_code == 404
    del_resp = c.delete(
        f"/api/footage/{footage_id}",
        headers={"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"},
    )
    assert del_resp.status_code in (200, 403, 404)
    assert outside_file.exists(), "Outside file was deleted — path traversal vulnerability!"

    # Direct traversal attempt in URL
    assert c.get("/footage/..%2Fsecret_outside.mp4").status_code == 404


@pytest.mark.integration
@pytest.mark.security
def test_chunked_video_range_streaming(authed_client, reloaded_modules):
    c, _ = authed_client
    db = reloaded_modules["db"]
    footage_dir: Path = reloaded_modules["paths"]["footage_dir"]
    footage_dir.mkdir(parents=True, exist_ok=True)
    clip = footage_dir / "sample_clip.mp4"
    payload = b"0123456789ABCDEF" * 1024
    clip.write_bytes(payload)

    db.index_footage(
        "CAM-01", clip.name, "test", "2026-01-01 00:00:00", "2026-01-01 00:01:00", 16
    )
    footage_id = db.get_footage_list(limit=1)[0]["id"]

    resp = c.get(f"/footage/id/{footage_id}", headers={"Range": "bytes=0-15"})
    assert resp.status_code == 206
    assert resp.data == b"0123456789ABCDEF"
    assert resp.headers["Content-Range"] == f"bytes 0-15/{len(payload)}"

    # Malformed Range header must be rejected safely
    bad = c.get(f"/footage/id/{footage_id}", headers={"Range": "bytes=99999999-100000000"})
    assert bad.status_code == 416


@pytest.mark.integration
@pytest.mark.security
def test_biometric_registration_disabled_by_default_and_strict_when_enabled(
    authed_client, reloaded_modules, monkeypatch
):
    c, csrf = authed_client
    headers = {"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"}

    # Disabled by default -> 403
    resp = c.post(
        "/api/faces/register",
        data={
            "name": "Alice",
            "access_level": "authorized",
            "image": (io.BytesIO(_make_png_bytes()), "alice.png"),
        },
        content_type="multipart/form-data",
        headers=headers,
    )
    assert resp.status_code == 403

    # When explicitly enabled, invalid access_level must fail closed (400), never downgrade!
    monkeypatch.setattr(reloaded_modules["config"], "BIOMETRICS_ENABLED", True)
    bad_level = c.post(
        "/api/faces/register",
        data={
            "name": "Suspect",
            "access_level": "INVALID_TIER",
            "image": (io.BytesIO(_make_png_bytes()), "suspect.png"),
        },
        content_type="multipart/form-data",
        headers=headers,
    )
    assert bad_level.status_code == 400

    # Non-image bytes disguised as .png must be rejected
    fake_img = c.post(
        "/api/faces/register",
        data={
            "name": "FakeImg",
            "access_level": "watchlist",
            "image": (io.BytesIO(b"not a real png"), "fake.png"),
        },
        content_type="multipart/form-data",
        headers=headers,
    )
    assert fake_img.status_code == 400

    # Valid upload uses UUID filename and does not leak absolute disk path
    ok = c.post(
        "/api/faces/register",
        data={
            "name": "Bob Valid",
            "access_level": "CRIMINAL",
            "image": (io.BytesIO(_make_png_bytes()), "bob.png"),
        },
        content_type="multipart/form-data",
        headers=headers,
    )
    assert ok.status_code == 201
    body = ok.get_json()
    assert body["access_level"] == "criminal"
    assert "path" not in body


@pytest.mark.integration
@pytest.mark.security
def test_dashboard_html_has_sentinel_branding_and_no_raw_xss_patterns(client):
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Sentinel AI" in html
    assert "OmniEye" not in html
    csp = resp.headers.get("Content-Security-Policy", "")
    # When serving the Vite React production build, unsafe-inline must be absent from CSP
    if 'id="root"' in html:
        assert "'unsafe-inline'" not in csp
        assert "script-src 'self'" in csp
        assert "style-src 'self'" in csp
        assert "<script>" not in html.lower()
        # SPA client routes also serve index.html while /api/* stays JSON 404
        assert client.get("/live").status_code == 200
        assert client.get("/alerts").status_code == 200
        assert client.get("/api/does-not-exist").status_code == 401
    else:
        assert "X-CSRF-Token" in html
        assert "escapeHtml" in html


@pytest.mark.integration
@pytest.mark.security
def test_authenticated_endpoints_alpr_removed_and_internal_alert_token(
    authed_client, reloaded_modules, monkeypatch
):
    c, csrf = authed_client
    headers = {"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"}

    # Dead ALPR endpoint returns 404 even when authenticated
    assert c.get("/api/plates").status_code == 404

    # Authenticated health/config/stats/analytics/audit-logs succeed
    health = c.get("/api/health").get_json()
    assert health["app_name"] == "Sentinel AI"
    assert health["biometrics_enabled"] is False

    cfg = c.get("/api/config").get_json()
    assert cfg["authenticated"] is True
    assert cfg["stream_url"].startswith("/api/stream/")
    assert cfg["csrf_token"] == csrf

    assert c.get("/api/auth/status").get_json()["authenticated"] is True
    assert c.get("/api/stats").status_code == 200
    assert c.get("/api/analytics?days=7").status_code == 200
    assert c.get("/api/audit-logs").status_code == 200

    # Cross-origin POST rejected
    bad_origin = c.post(
        "/api/alerts/clear",
        headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example.com"},
    )
    assert bad_origin.status_code == 403

    # Internal /api/alert works ONLY when ENGINE_API_TOKEN is configured & matches
    monkeypatch.setattr(reloaded_modules["config"], "ENGINE_API_TOKEN", "engine-secret-123")
    assert c.post("/api/alert", json={"label": "knife", "severity": "CRITICAL"}).status_code == 401
    ok_ingest = c.post(
        "/api/alert",
        json={"label": "knife", "severity": "CRITICAL", "type": "weapon", "confidence": 91.5},
        headers={"X-Engine-Token": "engine-secret-123"},
    )
    assert ok_ingest.status_code == 201
    alerts_resp = c.get("/api/alerts?severity=CRITICAL&unacknowledged=true").get_json()
    assert alerts_resp["count"] == 1
    assert c.post("/api/alerts/clear", headers=headers).status_code == 200


@pytest.mark.integration
@pytest.mark.security
def test_face_lifecycle_and_stream_proxy_errors(authed_client, reloaded_modules, monkeypatch):
    c, csrf = authed_client
    headers = {"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"}
    monkeypatch.setattr(reloaded_modules["config"], "BIOMETRICS_ENABLED", True)

    # Register valid face, update access level, replace image, and delete cleanly
    r1 = c.post(
        "/api/faces/register",
        data={
            "name": "Operator Jane",
            "access_level": "authorized",
            "image": (io.BytesIO(_make_png_bytes()), "jane.png"),
        },
        content_type="multipart/form-data",
        headers=headers,
    )
    assert r1.status_code == 201
    fid = r1.get_json()["id"]

    # List faces should not leak filesystem image_path
    listed = c.get("/api/faces").get_json()
    assert listed["count"] == 1
    assert "image_path" not in listed["faces"][0]

    # Update access level
    upd = c.patch(
        f"/api/faces/{fid}/access-level",
        json={"access_level": "watchlist"},
        headers=headers,
    )
    assert upd.status_code == 200
    assert upd.get_json()["access_level"] == "watchlist"

    # Re-register replaces old disk image cleanly
    r2 = c.post(
        "/api/faces/register",
        data={
            "name": "Operator Jane",
            "access_level": "suspicious",
            "image": (io.BytesIO(_make_png_bytes()), "jane2.jpg"),
        },
        content_type="multipart/form-data",
        headers=headers,
    )
    assert r2.status_code == 201
    faces_files = list(reloaded_modules["paths"]["faces_dir"].iterdir())
    assert len(faces_files) == 1

    # Delete face removes file + DB row
    d_resp = c.delete(f"/api/faces/{fid}", headers=headers)
    assert d_resp.status_code == 200
    assert d_resp.get_json()["image_deleted"] is True
    assert list(reloaded_modules["paths"]["faces_dir"].iterdir()) == []

    # Stream proxy rejects unknown camera (404) and returns 503 when engine isn't running
    assert c.get("/api/stream/UnknownCam").status_code == 404
    assert c.get("/api/stream/CAM-01%20Main%20Entrance").status_code == 503


@pytest.mark.integration
@pytest.mark.security
def test_footage_list_omits_filepath_and_handles_malformed_json_and_non_ascii_tokens(
    authed_client, reloaded_modules
):
    c, csrf = authed_client
    db = reloaded_modules["db"]
    footage_dir = reloaded_modules["paths"]["footage_dir"]
    footage_dir.mkdir(parents=True, exist_ok=True)
    clip = footage_dir / "valid_clip.mp4"
    clip.write_bytes(b"FAKE_MP4_DATA")

    db.index_footage(
        "CAM-01", str(clip), "person", "2026-01-01 00:00:00", "2026-01-01 00:00:10", 1
    )
    listed = c.get("/api/footage").get_json()
    assert listed["count"] == 1
    assert listed["footage"][0]["filename"] == "valid_clip.mp4"
    assert "filepath" not in listed["footage"][0]

    # Non-dict JSON body on login must return 400, not 500
    assert c.post("/api/auth/login", json=["not", "a", "dict"]).status_code == 400

    # Non-ASCII CSRF token must return 403, not 500
    assert (
        c.post(
            "/api/alerts/clear",
            headers={"X-CSRF-Token": "tokën-🔥", "Origin": "http://127.0.0.1:5000"},
        ).status_code
        == 403
    )

    # Deleting valid in-bounds footage removes file and DB row
    fid = listed["footage"][0]["id"]
    del_resp = c.delete(
        f"/api/footage/{fid}",
        headers={"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:5000"},
    )
    assert del_resp.status_code == 200
    assert del_resp.get_json()["file_deleted"] is True
    assert not clip.exists()
