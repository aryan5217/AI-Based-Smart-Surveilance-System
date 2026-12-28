"""Phase 1 tests for ai_engine security: fail-closed biometrics, SMTP TLS, stream auth."""

from __future__ import annotations

import importlib
import ssl
import sys
from unittest.mock import MagicMock

import pytest


@pytest.fixture()
def engine_module(reloaded_modules):
    """Import ai_engine safely without loading YOLO weights or hardware."""
    if "ai_engine" in sys.modules:
        del sys.modules["ai_engine"]
    mod = importlib.import_module("ai_engine")
    return mod


@pytest.mark.unit
@pytest.mark.security
def test_ai_engine_import_has_no_heavy_side_effects(engine_module):
    assert engine_module.primary_model is None
    assert engine_module.weapons_model is None


@pytest.mark.unit
@pytest.mark.security
def test_face_sources_never_fall_back_to_loose_files_on_db_error(
    engine_module, reloaded_modules, monkeypatch
):
    faces_dir = reloaded_modules["paths"]["faces_dir"]
    faces_dir.mkdir(parents=True, exist_ok=True)
    (faces_dir / "orphan_suspect.jpg").write_bytes(b"fake")

    def boom():
        raise RuntimeError("sqlite database is locked")

    monkeypatch.setattr(reloaded_modules["db"], "get_known_faces", boom)
    with pytest.raises(RuntimeError, match="locked"):
        engine_module._face_sources()


@pytest.mark.unit
@pytest.mark.security
def test_face_sources_prioritize_high_risk_levels_over_authorized(
    engine_module, reloaded_modules
):
    db = reloaded_modules["db"]
    faces_dir = reloaded_modules["paths"]["faces_dir"]
    faces_dir.mkdir(parents=True, exist_ok=True)
    p1 = faces_dir / "a.png"
    p2 = faces_dir / "b.png"
    p1.write_bytes(b"1")
    p2.write_bytes(b"2")

    db.register_face("Criminal One", p1.name, "criminal")
    db.register_face("Authorized Newer", p2.name, "authorized")

    sources = engine_module._face_sources()
    assert len(sources) == 2
    assert sources[0][0] == "Criminal One"
    assert sources[0][3] == "criminal"


@pytest.mark.unit
@pytest.mark.security
def test_stream_server_requires_internal_token_and_valid_camera(engine_module, reloaded_modules):
    cfg = reloaded_modules["config"]
    c = engine_module.stream_app.test_client()

    # Missing token -> 401
    assert c.get("/video_feed/CAM-01%20Main%20Entrance").status_code == 401

    # Query-string ?token= fallback must be rejected (header X-Stream-Token only)
    assert (
        c.get(
            f"/video_feed/CAM-01%20Main%20Entrance?token={cfg.STREAM_INTERNAL_TOKEN}"
        ).status_code
        == 401
    )

    # Invalid token -> 401
    assert (
        c.get(
            "/video_feed/CAM-01%20Main%20Entrance",
            headers={"X-Stream-Token": "invalid-token"},
        ).status_code
        == 401
    )

    # Non-ASCII token -> 401 (never 500)
    assert (
        c.get(
            "/video_feed/CAM-01%20Main%20Entrance",
            headers={"X-Stream-Token": "tökën-bad"},
        ).status_code
        == 401
    )

    # Valid token but unknown camera -> 404 (no infinite thread spin!)
    assert (
        c.get(
            "/video_feed/NonExistentCamera",
            headers={"X-Stream-Token": cfg.STREAM_INTERNAL_TOKEN},
        ).status_code
        == 404
    )

    # Security headers present on stream server responses
    idx = c.get("/")
    assert idx.headers.get("X-Content-Type-Options") == "nosniff"
    assert idx.headers.get("X-Frame-Options") == "DENY"


@pytest.mark.unit
@pytest.mark.security
def test_smtp_email_uses_verified_ssl_context_and_strips_crlf(
    engine_module, reloaded_modules, monkeypatch
):
    cfg = reloaded_modules["config"]
    monkeypatch.setattr(cfg, "EMAIL_ENABLED", True)
    monkeypatch.setattr(cfg, "EMAIL_SENDER", "alerts@example.com")
    monkeypatch.setattr(cfg, "EMAIL_PASSWORD", "app-password")
    monkeypatch.setattr(cfg, "EMAIL_RECEIVER", "ops@example.com")

    mock_smtp_instance = MagicMock()
    mock_smtp_cls = MagicMock()
    mock_smtp_cls.return_value.__enter__.return_value = mock_smtp_instance
    monkeypatch.setattr(engine_module.smtplib, "SMTP", mock_smtp_cls)

    engine_module._send_email_sync("THREAT\r\nBcc: attacker@evil.com", "Alert body", None)

    mock_smtp_cls.assert_called_once_with(cfg.EMAIL_SMTP_HOST, cfg.EMAIL_SMTP_PORT, timeout=15)
    assert mock_smtp_instance.starttls.called
    kwargs = mock_smtp_instance.starttls.call_args.kwargs
    ctx = kwargs.get("context")
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True

    sent_msg = mock_smtp_instance.send_message.call_args.args[0]
    assert "\r" not in sent_msg["Subject"]
    assert "\n" not in sent_msg["Subject"]
