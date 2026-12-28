"""Phase 0 & Phase 1 tests for configuration, secrets, and fail-closed defaults."""

from __future__ import annotations

import importlib
import sys

import pytest


def _reload_config():
    if "config" in sys.modules:
        del sys.modules["config"]
    return importlib.import_module("config")


@pytest.mark.unit
@pytest.mark.security
def test_rejects_placeholder_secret_key(isolated_env, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "replace-with-a-long-random-string")
    cfg = _reload_config()
    with pytest.raises(ValueError, match="SECRET_KEY"):
        cfg.validate_security_config()


@pytest.mark.unit
@pytest.mark.security
def test_rejects_short_secret_key(isolated_env, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "too-short-secret")
    cfg = _reload_config()
    with pytest.raises(ValueError, match="SECRET_KEY"):
        cfg.validate_security_config()


@pytest.mark.unit
@pytest.mark.security
def test_rejects_placeholder_admin_password(isolated_env, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "change-this-before-use")
    cfg = _reload_config()
    with pytest.raises(ValueError, match="ADMIN_PASSWORD"):
        cfg.validate_security_config()


@pytest.mark.unit
@pytest.mark.security
def test_whitespace_admin_password_marks_generated(isolated_env, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "     ")
    cfg = _reload_config()
    assert cfg.ADMIN_PASSWORD_IS_GENERATED is True
    assert len(cfg.ADMIN_PASSWORD) >= 12


@pytest.mark.unit
@pytest.mark.security
def test_rejects_debug_mode_on_non_loopback_host(isolated_env, monkeypatch):
    monkeypatch.setenv("FLASK_DEBUG", "true")
    monkeypatch.setenv("FLASK_HOST", "0.0.0.0")  # noqa: S104
    monkeypatch.setenv("ALLOW_NON_LOCAL_BIND", "true")
    cfg = _reload_config()
    with pytest.raises(ValueError, match="FLASK_DEBUG"):
        cfg.validate_security_config()


@pytest.mark.unit
@pytest.mark.security
def test_rejects_non_loopback_bind_without_explicit_opt_in(isolated_env, monkeypatch):
    monkeypatch.setenv("FLASK_HOST", "0.0.0.0")  # noqa: S104
    cfg = _reload_config()
    with pytest.raises(ValueError, match="ALLOW_NON_LOCAL_BIND"):
        cfg.validate_security_config()


@pytest.mark.unit
@pytest.mark.security
def test_biometrics_and_loose_files_disabled_by_default(isolated_env, monkeypatch):
    monkeypatch.delenv("BIOMETRICS_ENABLED", raising=False)
    monkeypatch.setenv("FACE_INCLUDE_LOOSE_FILES", "true")
    cfg = _reload_config()
    assert cfg.BIOMETRICS_ENABLED is False
    assert cfg.FACE_INCLUDE_LOOSE_FILES is False


@pytest.mark.unit
@pytest.mark.security
def test_cors_rejects_wildcard_origin(isolated_env, monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "*")
    cfg = _reload_config()
    with pytest.raises(ValueError, match="CORS_ALLOWED_ORIGINS"):
        cfg.validate_security_config()


@pytest.mark.unit
@pytest.mark.security
def test_password_verification_supports_scrypt_hash(isolated_env, monkeypatch):
    from werkzeug.security import generate_password_hash

    hashed = generate_password_hash("MyCustom!Pass#99", method="scrypt")
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hashed)
    cfg = _reload_config()
    cfg.validate_security_config()
    assert cfg.verify_admin_credentials("SentinelAdmin", "MyCustom!Pass#99") is True
    assert cfg.verify_admin_credentials("SentinelAdmin", "wrong") is False
    assert cfg.verify_admin_credentials("WrongUser", "MyCustom!Pass#99") is False


@pytest.mark.unit
@pytest.mark.security
def test_alpr_plates_log_removed_and_brand_is_sentinel(isolated_env):
    cfg = _reload_config()
    assert not hasattr(cfg, "PLATES_LOG")
    assert cfg.APP_NAME == "Sentinel AI"


@pytest.mark.unit
@pytest.mark.security
def test_verify_file_sha256_and_severity_mapping(isolated_env, tmp_path):
    import hashlib

    cfg = _reload_config()
    sample = tmp_path / "weights.bin"
    sample.write_bytes(b"sentinel-model-bytes")
    digest = hashlib.sha256(b"sentinel-model-bytes").hexdigest()

    cfg.verify_file_sha256(str(sample), digest)
    cfg.verify_file_sha256(str(sample), "")
    with pytest.raises(ValueError, match="SHA-256"):
        cfg.verify_file_sha256(str(sample), "0" * 64)

    assert cfg.get_severity("knife") == "CRITICAL"
    assert cfg.get_severity("criminal") == "CRITICAL"
    assert cfg.get_severity("intruder") == "HIGH"
    assert cfg.get_severity("person") == "MEDIUM"
    assert cfg.get_severity("motion") == "LOW"


@pytest.mark.unit
@pytest.mark.security
def test_auto_generated_secret_key_persists_across_reloads(isolated_env, monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    cfg1 = _reload_config()
    cfg2 = _reload_config()
    assert cfg1.SECRET_KEY == cfg2.SECRET_KEY
    assert cfg1.STREAM_INTERNAL_TOKEN == cfg2.STREAM_INTERNAL_TOKEN
    assert len(cfg1.SECRET_KEY) >= 64


@pytest.mark.unit
@pytest.mark.security
def test_non_ascii_admin_id_does_not_raise_type_error(isolated_env):
    cfg = _reload_config()
    assert cfg.verify_admin_credentials("Admïn🔒", "any-pass") is False
