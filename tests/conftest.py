"""Shared pytest fixtures for Sentinel AI Phase 0/1 test suite."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Configure isolated temporary storage and secure test credentials."""
    data_dir = tmp_path / "data"
    footage_dir = data_dir / "footage"
    snapshots_dir = data_dir / "snapshots"
    faces_dir = data_dir / "known_faces"
    log_dir = data_dir / "logs"
    db_path = data_dir / "surveillance.db"

    env_vars = {
        "DATA_DIR": str(data_dir),
        "DB_PATH": str(db_path),
        "FOOTAGE_DIR": str(footage_dir),
        "SNAPSHOTS_DIR": str(snapshots_dir),
        "FACES_DIR": str(faces_dir),
        "LOG_DIR": str(log_dir),
        "AUTH_REQUIRED": "true",
        "ADMIN_ID": "SentinelAdmin",
        "ADMIN_PASSWORD": "S3ntinel!StrongTestPassword#2026",
        "SECRET_KEY": "a" * 64,
        "FLASK_HOST": "127.0.0.1",
        "FLASK_PORT": "5000",
        "STREAM_HOST": "127.0.0.1",
        "STREAM_PORT": "8080",
        "DASHBOARD_PUBLIC_URL": "http://127.0.0.1:5000",
        "STREAM_PUBLIC_URL": "http://127.0.0.1:8080",
        "BIOMETRICS_ENABLED": "false",
        "EMAIL_ENABLED": "false",
        "ENGINE_API_TOKEN": "",
        "LOGIN_RATE_LIMIT_ATTEMPTS": "5",
        "LOGIN_RATE_LIMIT_WINDOW_SEC": "60",
        "STREAM_SESSION_CHECK_INTERVAL_SEC": "0.05",
        "SSE_KEEPALIVE_SEC": "0.5",
    }
    for key, value in env_vars.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ADMIN_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("ALLOW_NON_LOCAL_BIND", raising=False)
    monkeypatch.delenv("FLASK_DEBUG", raising=False)
    monkeypatch.delenv("CAMERAS_JSON", raising=False)

    return {
        "tmp_path": tmp_path,
        "data_dir": data_dir,
        "footage_dir": footage_dir,
        "snapshots_dir": snapshots_dir,
        "faces_dir": faces_dir,
        "log_dir": log_dir,
        "db_path": db_path,
        "env": env_vars,
    }


@pytest.fixture()
def reloaded_modules(isolated_env):
    """Reload config, database, sentinel submodules, and app with isolated test environment."""
    to_purge = [
        name
        for name in list(sys.modules)
        if name in ("app", "database", "config", "ai_engine") or name.startswith("sentinel")
    ]
    for mod_name in to_purge:
        del sys.modules[mod_name]

    config = importlib.import_module("config")
    database = importlib.import_module("database")
    database.init_db()
    app_module = importlib.import_module("app")

    return {
        "config": config,
        "db": database,
        "app_module": app_module,
        "paths": isolated_env,
    }


@pytest.fixture()
def client(reloaded_modules):
    """Return an unauthenticated Flask test client."""
    flask_app = reloaded_modules["app_module"].app
    flask_app.config["TESTING"] = True
    return flask_app.test_client()


@pytest.fixture()
def authed_client(reloaded_modules):
    """Return an authenticated Flask test client along with its CSRF token."""
    flask_app = reloaded_modules["app_module"].app
    flask_app.config["TESTING"] = True
    test_client = flask_app.test_client()
    env = reloaded_modules["paths"]["env"]
    resp = test_client.post(
        "/api/auth/login",
        json={
            "admin_id": env["ADMIN_ID"],
            "password": env["ADMIN_PASSWORD"],
        },
        headers={"Origin": env["DASHBOARD_PUBLIC_URL"]},
    )
    assert resp.status_code == 200, f"Login failed: {resp.get_json()}"
    data = resp.get_json() or {}
    csrf_token = data.get("csrf_token", "")
    return test_client, csrf_token
