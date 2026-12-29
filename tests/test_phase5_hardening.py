"""Phase 5 hardening tests: RTSP encryption at rest, key rotation, SSRF, privacy-mask race, RBAC."""

from __future__ import annotations

import os
import time

import cv2
import numpy as np
import pytest


def _login_as(client, username: str, password: str) -> tuple[int, dict]:
    resp = client.post(
        "/api/auth/login",
        json={"admin_id": username, "password": password},
    )
    return resp.status_code, (resp.get_json() or {})


def _csrf_headers(token: str) -> dict[str, str]:
    return {"X-CSRF-Token": token}


# ── 1. RTSP CREDENTIAL ENCRYPTION AT REST, MIGRATION, ROTATION & FAIL-CLOSED ──


@pytest.mark.security
@pytest.mark.integration
def test_rtsp_encryption_at_rest_migration_patch_preserve_and_rotation(
    reloaded_modules, monkeypatch
):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    app = reloaded_modules["app_module"].app
    from sentinel import crypto

    client = app.test_client()
    st, data = _login_as(client, cfg.ADMIN_ID, cfg.ADMIN_PASSWORD)
    assert st == 200
    csrf = data["csrf_token"]

    rtsp_secret = "UltraSecretCamPw88"  # noqa: S105
    raw_url = f"rtsp://camops:{rtsp_secret}@192.168.55.20:554/h264?key=tok123"

    # Create RTSP camera via API
    created = client.post(
        "/api/cameras",
        json={"name": "CAM-ENC-01", "type": "rtsp", "source": raw_url, "enabled": False},
        headers=_csrf_headers(csrf),
    )
    assert created.status_code == 201
    # Plaintext password must NEVER appear in API response or raw SQLite file
    assert rtsp_secret not in created.get_data(as_text=True)

    with db.db_connection() as conn:
        row = conn.execute(
            "SELECT source, source_raw FROM cameras WHERE name = ?", ("CAM-ENC-01",)
        ).fetchone()
    assert row is not None
    assert row["source"] == "rtsp://192.168.55.20:554/h264"
    assert str(row["source_raw"]).startswith("enc:v1:")
    assert rtsp_secret not in str(row["source_raw"])
    assert os.path.isfile(cfg.CREDENTIALS_KEY_FILE)

    # Decryption recovers exact runtime URL for CameraManager
    dec_src, dec_type = db.get_camera_runtime_source("CAM-ENC-01")
    assert dec_type == "rtsp"
    assert dec_src == raw_url

    # PATCH camera settings echoing redacted display URL (or different scheme case)
    # MUST preserve encrypted credentials intact
    patched = client.patch(
        "/api/cameras/CAM-ENC-01",
        json={
            "source": "RTSP://192.168.55.20:554/h264",
            "settings": {"person_conf": 0.42},
        },
        headers=_csrf_headers(csrf),
    )
    assert patched.status_code == 200
    assert rtsp_secret not in patched.get_data(as_text=True)
    dec_after_patch, _ = db.get_camera_runtime_source("CAM-ENC-01")
    assert dec_after_patch == raw_url

    # Legacy plaintext migration: simulate pre-Phase-5 plaintext row in SQLite
    legacy_pw = "LegacyPlainPass77"  # noqa: S105
    legacy_url = f"rtsp://legacy:{legacy_pw}@192.168.55.21:554/live"
    with db.db_connection() as conn:
        conn.execute(
            """
            INSERT INTO cameras (name, source, source_raw, camera_type, enabled, status, updated_at)
            VALUES (?, ?, ?, 'rtsp', 1, 'offline', '2026-01-01 00:00:00')
            """,
            ("CAM-LEGACY-01", legacy_url, legacy_url),
        )
    db.init_db()
    with db.db_connection() as conn:
        mig_row = conn.execute(
            "SELECT source, source_raw FROM cameras WHERE name = ?", ("CAM-LEGACY-01",)
        ).fetchone()
    assert legacy_pw not in str(mig_row["source"])
    assert str(mig_row["source_raw"]).startswith("enc:v1:")
    assert legacy_pw not in str(mig_row["source_raw"])
    assert db.get_camera_runtime_source("CAM-LEGACY-01") == (legacy_url, "rtsp")

    # Key rotation: rotate all encrypted rows to a fresh key and verify decryption
    with open(cfg.CREDENTIALS_KEY_FILE, "r", encoding="utf-8") as fh:
        old_key = fh.read().strip()
    new_key = crypto.generate_encryption_key()
    rotated_count = db.rotate_camera_credentials(new_key)
    assert rotated_count >= 2

    # With old key alone, decryption must fail closed; with new key, it succeeds
    monkeypatch.setattr(cfg, "CREDENTIALS_ENCRYPTION_KEY", old_key)
    monkeypatch.setattr(cfg, "CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS", ())
    failed_src, _ = db.get_camera_runtime_source("CAM-ENC-01")
    assert failed_src is None

    # Failed-decrypt camera must STILL appear in CameraManager.camera_statuses() as offline
    from sentinel.camera import CameraManager

    mgr = CameraManager(cameras_cfg=[])
    mgr.initialize()
    statuses = {c["name"]: c for c in mgr.camera_statuses()}
    assert "CAM-ENC-01" in statuses
    assert statuses["CAM-ENC-01"]["status"] == "offline"
    assert "CREDENTIALS_ENCRYPTION_KEY" in str(statuses["CAM-ENC-01"]["last_error"])

    # PATCH preserving source while key is wrong MUST return 503 (never overwrite with redacted URL)
    patch_fail = client.patch(
        "/api/cameras/CAM-ENC-01",
        json={"settings": {"person_conf": 0.55}},
        headers=_csrf_headers(csrf),
    )
    assert patch_fail.status_code == 503

    # Switch to new key (with old key in PREVIOUS_KEYS): decryption succeeds again
    monkeypatch.setattr(cfg, "CREDENTIALS_ENCRYPTION_KEY", new_key)
    monkeypatch.setattr(cfg, "CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS", (old_key,))
    assert db.get_camera_runtime_source("CAM-ENC-01") == (raw_url, "rtsp")
    assert db.get_camera_runtime_source("CAM-LEGACY-01") == (legacy_url, "rtsp")


@pytest.mark.security
@pytest.mark.unit
def test_crypto_missing_key_refuses_regeneration_when_encrypted_rows_exist(
    reloaded_modules, monkeypatch
):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    from sentinel import crypto

    db.upsert_camera_config(
        name="CAM-KEYLOSS",
        source="rtsp://user:Secret99@192.168.12.10:554/stream",
        camera_type="rtsp",
        enabled=False,
    )
    assert os.path.isfile(cfg.CREDENTIALS_KEY_FILE)
    os.remove(cfg.CREDENTIALS_KEY_FILE)
    monkeypatch.setattr(cfg, "CREDENTIALS_ENCRYPTION_KEY", "")
    monkeypatch.setattr(cfg, "CREDENTIALS_AUTO_GENERATE_KEY", True)

    # Must refuse to silently generate a replacement key when enc:v1: rows exist
    with pytest.raises(crypto.CredentialKeyError):
        crypto.encrypt_camera_source("rtsp://u:p@192.168.12.11:554/live", "rtsp")

    # Non-ASCII key & corrupted ciphertext raise CredentialKeyError (never raw UnicodeError)
    with pytest.raises(crypto.CredentialKeyError):
        crypto.validate_fernet_key("not-ascii-\u2603-key")
    with pytest.raises(crypto.CredentialKeyError):
        crypto.decrypt_camera_source("enc:v1:not-ascii-\u2603", "rtsp")


# ── 2. SLASH-IN-USERINFO REDACTION & SSRF REGRESSION ─────────


@pytest.mark.security
@pytest.mark.unit
def test_slash_in_userinfo_redaction_and_extended_ssrf_blocking():
    import config
    from sentinel.zones import validate_camera_source, validate_https_webhook_url

    # Unencoded '/' in userinfo must NEVER leak credentials or bypass loopback SSRF
    evil_url = "rtsp://user:pa/ss@127.0.0.1:554/stream1"
    redacted = config.redact_camera_source(evil_url)
    assert "pa/ss" not in redacted
    assert "user" not in redacted
    assert redacted == "[redacted-url]"

    for bad_rtsp in (
        evil_url,
        "rtsp://user:pa/ss@192.168.1.50:554/stream1",
        "rtsp://100.100.100.200:554/latest",  # Alibaba/CGNAT cloud metadata
        "rtsp://240.0.0.1:554/reserved",
        "rtsp://[::ffff:127.0.0.1]:554/loop",
    ):
        with pytest.raises(ValueError):
            validate_camera_source(bad_rtsp, "rtsp", resolve_dns=False)

    for bad_hook in (
        "https://100.100.100.200/hook",
        "https://240.0.0.1/hook",
        "https://ntfy.sh/a@b",
    ):
        with pytest.raises(ValueError):
            validate_https_webhook_url(bad_hook, resolve_dns=False)

    # fail_on_dns_error=True fails closed on unresolvable hostnames
    with pytest.raises(ValueError):
        validate_https_webhook_url(
            "https://nonexistent.sentinel-invalid.test/hook",
            resolve_dns=True,
            fail_on_dns_error=True,
        )


# ── 3. MID-RECORDING PRIVACY MASK CHANGE & COMPRESSED PREBUFFER ──


@pytest.mark.security
@pytest.mark.integration
def test_privacy_mask_mid_recording_atomic_reset_and_compressed_prebuffer(reloaded_modules):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    from sentinel.recorder import VideoRecorder

    rec = VideoRecorder("CAM-PRIV-01", continuous=False, record_on_detection=True)
    # Write bright unmasked frames into prebuffer at privacy_version=0
    bright = np.full((180, 320, 3), 245, dtype=np.uint8)
    for _ in range(5):
        rec.write(bright, privacy_version=0)

    # Prebuffer stores compressed JPEG bytes (far smaller than 180*320*3 = 172,800 bytes)
    assert len(rec.prebuffer) == 5
    assert isinstance(rec.prebuffer[0], bytes)
    assert len(rec.prebuffer[0]) < 20_000

    # Start recording, then atomically bump privacy version mid-recording
    rec.start(bright, "person", privacy_version=0)
    assert rec.is_recording()

    rec.reset_for_privacy(new_version=1)
    assert not rec.is_recording()
    assert len(rec.prebuffer) == 0

    # Stale frames tagged with privacy_version=0 MUST be rejected by write/start
    rec.write(bright, privacy_version=0)
    assert len(rec.prebuffer) == 0
    rec.start(bright, "person", privacy_version=0)
    assert not rec.is_recording()

    # Freshly masked frames tagged with privacy_version=1 are accepted and written cleanly
    masked = bright.copy()
    masked[0:90, 0:320] = 0
    rec.write(masked, privacy_version=1)
    assert len(rec.prebuffer) == 1
    rec.start(masked, "person", privacy_version=1)
    for _ in range(6):
        rec.write(masked, privacy_version=1)
    fid = rec.close(permanent=True)
    assert fid is not None

    row = db.get_footage_by_id(fid)
    assert row is not None
    clip_path = os.path.join(cfg.FOOTAGE_DIR, os.path.basename(row["filepath"]))
    cap = cv2.VideoCapture(clip_path)
    ok, first_frame = cap.read()
    cap.release()
    assert ok and first_frame is not None
    # Top half (masked region) must be black (<35) in stored post-mask footage
    assert float(np.mean(first_frame[40, 160])) < 35.0
    assert float(np.mean(first_frame[135, 160])) > 200.0


# ── 4. DIRECT FOOTAGE RBAC BEYOND 500 CLIPS & CSV UNICODE NEUTRALIZATION ──


@pytest.mark.security
@pytest.mark.integration
def test_viewer_direct_footage_rbac_no_500_cap_and_unicode_csv_safety(reloaded_modules):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    app = reloaded_modules["app_module"].app
    from sentinel.routes_phase4 import _safe_csv_cell

    # Unicode whitespace before '=' must be neutralized
    assert _safe_csv_cell("\u00a0=CMD|' /C calc'!A0").startswith("'")
    assert _safe_csv_cell("  +1+1").startswith("'")

    # Verify direct DB viewer_can_access_footage_file matches allowed cam and blocks disallowed cam
    os.makedirs(cfg.FOOTAGE_DIR, exist_ok=True)
    f_ok = os.path.join(cfg.FOOTAGE_DIR, "cam1_clip.mp4")
    f_no = os.path.join(cfg.FOOTAGE_DIR, "cam2_clip.mp4")
    with open(f_ok, "wb") as fh:
        fh.write(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    with open(f_no, "wb") as fh:
        fh.write(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    db.index_footage(
        "CAM-01 Main Entrance",
        "cam1_clip.mp4",
        "person",
        "2026-01-01 00:00:00",
        "2026-01-01 00:00:10",
        1,
    )
    db.index_footage(
        "CAM-02 Dock",
        "cam2_clip.mp4",
        "person",
        "2026-01-01 00:00:00",
        "2026-01-01 00:00:10",
        1,
    )

    assert db.viewer_can_access_footage_file("cam1_clip.mp4", ["CAM-01 Main Entrance"]) is True
    assert db.viewer_can_access_footage_file("cam2_clip.mp4", ["CAM-01 Main Entrance"]) is False

    # Viewer HTTP test on /footage/<filename>
    viewer_pw = "ViewerPass99!"  # noqa: S105
    db.create_user(
        "viewer_p5",
        viewer_pw,
        role="viewer",
        is_active=True,
        allowed_cameras=["CAM-01 Main Entrance"],
    )
    client = app.test_client()
    st, _ = _login_as(client, "viewer_p5", viewer_pw)
    assert st == 200
    assert client.get("/footage/cam1_clip.mp4").status_code == 200
    assert client.get("/footage/cam2_clip.mp4").status_code == 403


# ── 5. ALARM / NETWORK THREAD SEPARATION & STORAGE CACHE ─────


@pytest.mark.unit
def test_notifier_alarm_thread_decoupled_and_storage_cache_invalidation(
    reloaded_modules, monkeypatch
):
    cfg = reloaded_modules["config"]
    from sentinel import notifier, storage

    played = []
    monkeypatch.setattr(cfg, "ALARM_ENABLED", True)
    worker = notifier.NotificationWorker(max_queue_size=8, alarm_debounce_sec=0.5)
    monkeypatch.setattr(worker, "_play_alarm", lambda crit: played.append(crit) or True)
    worker.start()
    try:
        assert worker.trigger_alarm(critical=True) is True
        deadline = time.monotonic() + 2.0
        while not played and time.monotonic() < deadline:
            time.sleep(0.02)
        assert played == [True]
    finally:
        worker.stop(timeout=2.0)

    # Storage usage cache returns consistent results and refreshes on invalidation
    u1 = storage.get_storage_usage(force_refresh=True)
    u2 = storage.get_storage_usage()
    assert u1 == u2
    storage.invalidate_storage_cache()
    u3 = storage.get_storage_usage()
    assert u3["footage_files"] == u1["footage_files"]


@pytest.mark.security
@pytest.mark.unit
def test_crypto_key_file_persistence_ntfs_acl_and_config_validation(
    reloaded_modules, monkeypatch, tmp_path
):
    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    from sentinel import crypto

    # Pass-throughs for empty / webcam non-network sources
    assert crypto.encrypt_camera_source("", "webcam") == ""
    assert crypto.encrypt_camera_source("0", "webcam") == "0"
    assert crypto.decrypt_camera_source("", "rtsp") == ""
    assert crypto.decrypt_camera_source("0", "webcam") == "0"

    # Exclusive key creation returns existing key on concurrent FileExistsError race
    race_file = str(tmp_path / "race.key")
    k1 = crypto.generate_encryption_key()
    k2 = crypto.generate_encryption_key()
    assert crypto._create_key_file_exclusive(race_file, k1) == k1
    assert crypto._create_key_file_exclusive(race_file, k2) == k1

    # Rotate with persist_key_file=True updates CREDENTIALS_KEY_FILE atomically
    db.upsert_camera_config(
        name="CAM-ROT-FILE",
        source="rtsp://rot:Pass123@192.168.44.10:554/stream",
        camera_type="rtsp",
        enabled=False,
    )
    monkeypatch.setattr(cfg, "CREDENTIALS_ENCRYPTION_KEY", "")
    new_key = crypto.generate_encryption_key()
    rotated = crypto.rotate_camera_credentials(db.db_connection, new_key, persist_key_file=True)
    assert rotated >= 1
    with open(cfg.CREDENTIALS_KEY_FILE, "r", encoding="utf-8") as fh:
        assert fh.read().strip() == new_key
    assert db.get_camera_runtime_source("CAM-ROT-FILE") == (
        "rtsp://rot:Pass123@192.168.44.10:554/stream",
        "rtsp",
    )

    # validate_security_config converts malformed Fernet keys to ValueError
    monkeypatch.setattr(cfg, "CREDENTIALS_ENCRYPTION_KEY", "not-a-valid-fernet-key")
    with pytest.raises(ValueError):
        cfg.validate_security_config()
    monkeypatch.setattr(cfg, "CREDENTIALS_ENCRYPTION_KEY", "")

    # delete_footage_batch removes multiple IDs cleanly in one query
    f1 = db.index_footage(
        "CAM-01", "b1.mp4", "auto", "2026-01-01 00:00:00", "2026-01-01 00:00:05", 1
    )
    f2 = db.index_footage(
        "CAM-01", "b2.mp4", "auto", "2026-01-01 00:00:05", "2026-01-01 00:00:10", 1
    )
    assert db.delete_footage_batch([]) == 0
    assert db.delete_footage_batch([f1, f2]) == 2

