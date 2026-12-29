"""Phase 4 persistence: RBAC users, zones, camera config, alert lifecycle, notifications."""

from __future__ import annotations

from datetime import datetime
import json
import logging
import re
import sqlite3
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash

import config
from sentinel.crypto import (
    CredentialKeyError,
    decrypt_camera_source,
    encrypt_camera_source,
    is_encrypted,
    needs_encryption,
)
from sentinel.zones import (
    DEFAULT_CAMERA_SETTINGS,
    validate_camera_name,
    validate_camera_settings,
    validate_camera_source,
    validate_https_webhook_url,
    validate_polygon,
    validate_zone_name,
    validate_zone_type,
)

VALID_ROLES = ("admin", "operator", "viewer")
VALID_ALERT_STATUSES = ("new", "acknowledged", "resolved")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,40}$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_DUMMY_HASH = generate_password_hash("sentinel-user-timing-equalizer", method="scrypt")
MAX_NOTIFICATION_LOGS = 500
logger = logging.getLogger("sentinel.db_phase4")


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_json_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def init_phase4_schema(cur: sqlite3.Cursor) -> None:
    """Apply additive Phase 4 tables and columns inside an existing init_db transaction."""
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            username             TEXT    NOT NULL UNIQUE COLLATE NOCASE,
            password_hash        TEXT    NOT NULL,
            role                 TEXT    NOT NULL DEFAULT 'viewer',
            is_active            INTEGER NOT NULL DEFAULT 1,
            allowed_cameras_json TEXT    NOT NULL DEFAULT '[]',
            created_at           TEXT    NOT NULL,
            updated_at           TEXT    NOT NULL
        )
        """
    )

    session_cols = {row["name"] for row in cur.execute("PRAGMA table_info(sessions)").fetchall()}
    if "role" not in session_cols:
        cur.execute("ALTER TABLE sessions ADD COLUMN role TEXT DEFAULT 'admin'")
    if "user_id" not in session_cols:
        cur.execute("ALTER TABLE sessions ADD COLUMN user_id INTEGER")
    if "allowed_cameras_json" not in session_cols:
        cur.execute("ALTER TABLE sessions ADD COLUMN allowed_cameras_json TEXT DEFAULT '[]'")

    cam_cols = {row["name"] for row in cur.execute("PRAGMA table_info(cameras)").fetchall()}
    if "source_raw" not in cam_cols:
        cur.execute("ALTER TABLE cameras ADD COLUMN source_raw TEXT")
    if "config_json" not in cam_cols:
        cur.execute("ALTER TABLE cameras ADD COLUMN config_json TEXT")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS camera_zones (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            camera_name TEXT    NOT NULL,
            name        TEXT    NOT NULL,
            zone_type   TEXT    NOT NULL,
            points_json TEXT    NOT NULL,
            enabled     INTEGER NOT NULL DEFAULT 1,
            created_at  TEXT    NOT NULL,
            updated_at  TEXT    NOT NULL
        )
        """
    )

    alert_cols = {row["name"] for row in cur.execute("PRAGMA table_info(alerts)").fetchall()}
    if "status" not in alert_cols:
        cur.execute("ALTER TABLE alerts ADD COLUMN status TEXT DEFAULT 'new'")
    if "reviewed_by" not in alert_cols:
        cur.execute("ALTER TABLE alerts ADD COLUMN reviewed_by TEXT")
    if "reviewed_at" not in alert_cols:
        cur.execute("ALTER TABLE alerts ADD COLUMN reviewed_at TEXT")
    if "resolution_note" not in alert_cols:
        cur.execute("ALTER TABLE alerts ADD COLUMN resolution_note TEXT")
    if "zone_name" not in alert_cols:
        cur.execute("ALTER TABLE alerts ADD COLUMN zone_name TEXT")
    if "source_kind" not in alert_cols:
        cur.execute("ALTER TABLE alerts ADD COLUMN source_kind TEXT DEFAULT 'ai_detection'")

    cur.execute(
        """
        UPDATE alerts
        SET status = 'acknowledged'
        WHERE acknowledged = 1 AND (status IS NULL OR status = 'new')
        """
    )
    cur.execute("UPDATE alerts SET status = 'new' WHERE status IS NULL")
    cur.execute("UPDATE alerts SET source_kind = 'ai_detection' WHERE source_kind IS NULL")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS alert_history (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_id  INTEGER NOT NULL,
            actor     TEXT    NOT NULL,
            action    TEXT    NOT NULL,
            note      TEXT,
            timestamp TEXT    NOT NULL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_settings (
            id               INTEGER PRIMARY KEY CHECK (id = 1),
            in_app_enabled   INTEGER NOT NULL DEFAULT 1,
            email_enabled    INTEGER NOT NULL DEFAULT 0,
            email_receiver   TEXT    NOT NULL DEFAULT '',
            telegram_enabled INTEGER NOT NULL DEFAULT 0,
            telegram_chat_id TEXT    NOT NULL DEFAULT '',
            ntfy_enabled     INTEGER NOT NULL DEFAULT 0,
            ntfy_url         TEXT    NOT NULL DEFAULT 'https://ntfy.sh',
            ntfy_topic       TEXT    NOT NULL DEFAULT '',
            min_severity     TEXT    NOT NULL DEFAULT 'HIGH',
            event_types_json TEXT    NOT NULL DEFAULT '["weapon","detection","face","system"]',
            cooldown_sec     INTEGER NOT NULL DEFAULT 30,
            include_snapshot INTEGER NOT NULL DEFAULT 0,
            configured_in_db INTEGER NOT NULL DEFAULT 0,
            updated_at       TEXT    NOT NULL
        )
        """
    )
    notif_cols = {
        row["name"] for row in cur.execute("PRAGMA table_info(notification_settings)").fetchall()
    }
    if "configured_in_db" not in notif_cols:
        cur.execute(
            "ALTER TABLE notification_settings "
            "ADD COLUMN configured_in_db INTEGER NOT NULL DEFAULT 0"
        )
    cur.execute(
        """
        INSERT OR IGNORE INTO notification_settings (
            id, in_app_enabled, email_enabled, email_receiver,
            telegram_enabled, telegram_chat_id, ntfy_enabled, ntfy_url, ntfy_topic,
            min_severity, event_types_json, cooldown_sec, include_snapshot, updated_at
        ) VALUES (
            1, 1, ?, ?, ?, ?, ?, ?, ?, 'HIGH',
            '["weapon","detection","face","system"]', 30, 0, ?
        )
        """,
        (
            1 if config.EMAIL_ENABLED else 0,
            config.EMAIL_RECEIVER or "",
            1 if config.TELEGRAM_ENABLED else 0,
            config.TELEGRAM_CHAT_ID or "",
            1 if config.NTFY_ENABLED else 0,
            config.NTFY_URL or "https://ntfy.sh",
            config.NTFY_TOPIC or "",
            _now_str(),
        ),
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_log (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            channel   TEXT NOT NULL,
            subject   TEXT NOT NULL,
            severity  TEXT NOT NULL,
            status    TEXT NOT NULL,
            detail    TEXT,
            timestamp TEXT NOT NULL
        )
        """
    )

    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_users_username ON users(username COLLATE NOCASE)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_admin ON sessions(admin_id)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_admin_nocase ON sessions(admin_id COLLATE NOCASE)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_zones_camera ON camera_zones(camera_name)",
        "CREATE INDEX IF NOT EXISTS idx_alerts_status ON alerts(status)",
        "CREATE INDEX IF NOT EXISTS idx_alerts_cam_id ON alerts(camera_name, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_alerts_sev_id ON alerts(severity, id)",
        (
            "CREATE INDEX IF NOT EXISTS idx_footage_cam_started "
            "ON footage(camera_name, started_at DESC)"
        ),
        "CREATE INDEX IF NOT EXISTS idx_footage_trigger ON footage(trigger COLLATE NOCASE)",
        "CREATE INDEX IF NOT EXISTS idx_alert_history_alert ON alert_history(alert_id)",
        "CREATE INDEX IF NOT EXISTS idx_notif_log_id ON notification_log(id)",
    ):
        try:
            cur.execute(stmt)
        except sqlite3.OperationalError:
            pass

    migrate_plaintext_camera_sources(cur)


def migrate_plaintext_camera_sources(cur: sqlite3.Cursor) -> int:
    """Encrypt any legacy plaintext RTSP/network camera sources in place."""
    rows = cur.execute(
        "SELECT id, source, source_raw, camera_type FROM cameras"
    ).fetchall()
    migrated = 0
    for row in rows:
        cam_type = str(row["camera_type"] or "webcam")
        raw_val = row["source_raw"] if row["source_raw"] not in (None, "") else row["source"]
        if not raw_val or is_encrypted(raw_val):
            continue
        if not needs_encryption(raw_val, cam_type):
            continue
        encrypted = encrypt_camera_source(raw_val, cam_type)
        redacted = config.redact_camera_source(raw_val)
        cur.execute(
            "UPDATE cameras SET source = ?, source_raw = ? WHERE id = ?",
            (redacted, encrypted, int(row["id"])),
        )
        migrated += 1
    return migrated


# ── USERS & RBAC ─────────────────────────────────────────────

def _sanitize_user_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    allowed = _parse_json_list(data.get("allowed_cameras_json"))
    return {
        "id": int(data["id"]),
        "username": str(data["username"]),
        "role": str(data["role"]),
        "is_active": bool(data["is_active"]),
        "allowed_cameras": [str(c) for c in allowed if isinstance(c, str)],
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def _validate_username(username: Any) -> str:
    clean = str(username or "").strip()
    if not _USERNAME_RE.fullmatch(clean):
        raise ValueError(
            "Username must be 3-40 characters using letters, digits, '.', '_' or '-'."
        )
    if clean.casefold() == config.ADMIN_ID.casefold():
        raise ValueError("Username conflicts with the built-in primary administrator ID.")
    return clean


def _validate_password(password: Any) -> str:
    if not isinstance(password, str):
        raise ValueError("Password must be a string.")
    if len(password) < 8 or len(password) > 128 or not password.strip():
        raise ValueError("Password must be 8-128 characters and not whitespace-only.")
    return password


def _validate_role(role: Any) -> str:
    norm = str(role or "").strip().lower()
    if norm not in VALID_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(VALID_ROLES)}.")
    return norm


def _validate_allowed_cameras(cameras: Any) -> list[str]:
    if cameras is None:
        return []
    if not isinstance(cameras, list):
        raise ValueError("allowed_cameras must be a list of camera names.")
    cleaned: list[str] = []
    for item in cameras:
        name = str(item or "").strip()
        if name and name not in cleaned:
            cleaned.append(name[:80])
    return cleaned


def list_users(db_connection) -> list[dict[str, Any]]:
    with db_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, username, role, is_active, allowed_cameras_json, created_at, updated_at
            FROM users
            ORDER BY id ASC
            """
        ).fetchall()
    return [_sanitize_user_row(r) for r in rows]


def get_user_by_id(db_connection, user_id: int) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute(
            """
            SELECT id, username, role, is_active, allowed_cameras_json, created_at, updated_at
            FROM users
            WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
    return _sanitize_user_row(row) if row else None


def create_user(
    db_connection,
    username: str,
    password: str,
    role: str = "viewer",
    is_active: bool = True,
    allowed_cameras: list[str] | None = None,
) -> dict[str, Any]:
    clean_user = _validate_username(username)
    clean_pw = _validate_password(password)
    clean_role = _validate_role(role)
    clean_cams = _validate_allowed_cameras(allowed_cameras)
    pw_hash = generate_password_hash(clean_pw, method="scrypt")
    now = _now_str()

    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id FROM users WHERE username = ? COLLATE NOCASE", (clean_user,)
        ).fetchone()
        if existing:
            raise ValueError("Username already exists.")
        try:
            cur = conn.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, is_active,
                    allowed_cameras_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_user,
                    pw_hash,
                    clean_role,
                    1 if is_active else 0,
                    json.dumps(clean_cams),
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Username already exists.") from exc
        new_id = int(cur.lastrowid or 0)
        row = conn.execute(
            """
            SELECT id, username, role, is_active, allowed_cameras_json, created_at, updated_at
            FROM users WHERE id = ?
            """,
            (new_id,),
        ).fetchone()
    return _sanitize_user_row(row)


def revoke_user_sessions(
    db_connection,
    *,
    user_id: int | None = None,
    username: str | None = None,
) -> int:
    """Immediately revoke all active sessions belonging to a user."""
    with db_connection() as conn:
        total = 0
        if user_id is not None:
            cur = conn.execute(
                "UPDATE sessions SET revoked = 1 WHERE user_id = ? AND revoked = 0",
                (int(user_id),),
            )
            total += cur.rowcount
        if username:
            cur = conn.execute(
                "UPDATE sessions SET revoked = 1 WHERE admin_id = ? COLLATE NOCASE AND revoked = 0",
                (username,),
            )
            total += cur.rowcount
    return total


def update_user(
    db_connection,
    user_id: int,
    *,
    role: str | None = None,
    is_active: bool | None = None,
    allowed_cameras: list[str] | None = None,
    password: str | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Update user attributes; returns (updated_user, sessions_revoked)."""
    # Compute slow scrypt password hash BEFORE opening SQLite write transaction
    precomputed_hash = (
        generate_password_hash(_validate_password(password), method="scrypt")
        if password is not None and str(password) != ""
        else None
    )
    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not existing:
            return None, False

        next_role = _validate_role(role) if role is not None else str(existing["role"])
        next_active = (
            (1 if is_active else 0) if is_active is not None else int(existing["is_active"])
        )
        next_cams_json = (
            json.dumps(_validate_allowed_cameras(allowed_cameras))
            if allowed_cameras is not None
            else str(existing["allowed_cameras_json"] or "[]")
        )
        next_hash = (
            precomputed_hash
            if precomputed_hash is not None
            else str(existing["password_hash"])
        )

        security_changed = (
            next_role != str(existing["role"])
            or next_active != int(existing["is_active"])
            or next_cams_json != str(existing["allowed_cameras_json"] or "[]")
            or next_hash != str(existing["password_hash"])
        )

        conn.execute(
            """
            UPDATE users
            SET role = ?, is_active = ?, allowed_cameras_json = ?, password_hash = ?, updated_at = ?
            WHERE id = ?
            """,
            (next_role, next_active, next_cams_json, next_hash, _now_str(), user_id),
        )
        if security_changed:
            conn.execute(
                """
                UPDATE sessions
                SET revoked = 1
                WHERE (user_id = ? OR admin_id = ? COLLATE NOCASE) AND revoked = 0
                """,
                (user_id, str(existing["username"])),
            )
        row = conn.execute(
            """
            SELECT id, username, role, is_active, allowed_cameras_json, created_at, updated_at
            FROM users WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
    return _sanitize_user_row(row), security_changed


def delete_user(db_connection, user_id: int) -> bool:
    with db_connection() as conn:
        existing = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
        if not existing:
            return False
        conn.execute(
            "UPDATE sessions SET revoked = 1 WHERE user_id = ? OR admin_id = ? COLLATE NOCASE",
            (user_id, str(existing["username"])),
        )
        cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return cur.rowcount > 0


def authenticate_user(db_connection, username: str, password: str) -> dict[str, Any] | None:
    """Authenticate against DB users first, then fall back to built-in env admin."""
    clean_user = str(username or "").strip()
    if not clean_user:
        check_password_hash(_DUMMY_HASH, str(password or ""))
        return None

    with db_connection() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ? COLLATE NOCASE", (clean_user,)
        ).fetchone()

    if row is not None:
        pw_ok = check_password_hash(str(row["password_hash"]), str(password or ""))
        if not pw_ok or not bool(row["is_active"]):
            return None
        return _sanitize_user_row(row)

    if config.verify_admin_credentials(clean_user, password):
        return {
            "id": None,
            "username": config.ADMIN_ID,
            "role": "admin",
            "is_active": True,
            "allowed_cameras": [],
        }
    return None


# ── CAMERA CONFIGURATION ─────────────────────────────────────

def parse_camera_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """Convert a cameras row into a safe API payload (never exposes source_raw)."""
    raw = dict(row)
    raw.pop("source_raw", None)
    cfg_json = raw.pop("config_json", None)
    parsed_cfg = _parse_json_dict(cfg_json)
    merged_settings = dict(DEFAULT_CAMERA_SETTINGS)
    merged_settings.update(parsed_cfg)
    raw["enabled"] = bool(raw.get("enabled", 1))
    raw["settings"] = merged_settings
    return raw


def get_camera_runtime_source(db_connection, name: str) -> tuple[int | str | None, str]:
    """Internal helper for CameraManager: returns (decrypted source, camera_type)."""
    with db_connection() as conn:
        row = conn.execute(
            "SELECT source, source_raw, camera_type FROM cameras WHERE name = ?",
            (name,),
        ).fetchone()
    if not row:
        return None, "webcam"
    cam_type = str(row["camera_type"] or "webcam")
    raw_val = row["source_raw"] if row["source_raw"] not in (None, "") else row["source"]
    if cam_type == "webcam":
        try:
            return int(str(raw_val).strip()), "webcam"
        except (TypeError, ValueError):
            return 0, "webcam"
    try:
        decrypted = decrypt_camera_source(str(raw_val), cam_type)
    except CredentialKeyError:
        logger.error(
            "Failed to decrypt stored credentials for camera %r; marking offline.",
            name,
        )
        try:
            with db_connection() as conn:
                conn.execute(
                    "UPDATE cameras SET status = 'offline', last_error = ?, updated_at = ? "
                    "WHERE name = ?",
                    (
                        "Stored credentials cannot be decrypted "
                        "(check CREDENTIALS_ENCRYPTION_KEY).",
                        _now_str(),
                        name,
                    ),
                )
        except sqlite3.Error:
            pass
        return None, cam_type
    return decrypted, cam_type


def _sync_users_on_camera_change(
    conn: sqlite3.Connection,
    old_name: str,
    new_name: str | None,
    now: str,
) -> int:
    """Keep users.allowed_cameras_json synchronized and revoke affected viewer sessions."""
    rows = conn.execute("SELECT id, allowed_cameras_json FROM users").fetchall()
    updated_users = 0
    for row in rows:
        cams = [str(c) for c in _parse_json_list(row["allowed_cameras_json"])]
        if old_name not in cams:
            continue
        next_cams: list[str] = []
        for cam in cams:
            if cam == old_name:
                if new_name is not None and new_name not in next_cams:
                    next_cams.append(new_name)
            elif cam not in next_cams:
                next_cams.append(cam)
        uid = int(row["id"])
        conn.execute(
            "UPDATE users SET allowed_cameras_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(next_cams), now, uid),
        )
        conn.execute("UPDATE sessions SET revoked = 1 WHERE user_id = ?", (uid,))
        updated_users += 1
    return updated_users


def upsert_camera_config(
    db_connection,
    *,
    name: str,
    source: Any,
    camera_type: str = "webcam",
    settings: dict[str, Any] | None = None,
    enabled: bool = True,
    existing_name: str | None = None,
    only_create: bool = False,
    preserve_existing_source: bool = False,
) -> dict[str, Any]:
    """Create or update a camera configuration with strict validation & credential redaction."""
    clean_name = validate_camera_name(name)
    now = _now_str()

    # Validate non-preserved sources outside the SQLite write lock (may perform DNS lookup)
    prevalidated_source: int | str | None = None
    prevalidated_type: str | None = None
    if not preserve_existing_source:
        prevalidated_source, prevalidated_type = validate_camera_source(
            source, camera_type, resolve_dns=(str(camera_type).strip().lower() == "rtsp")
        )

    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        target_name = existing_name or clean_name
        existing_row = conn.execute(
            "SELECT * FROM cameras WHERE name = ?", (target_name,)
        ).fetchone()
        if only_create and existing_row is not None:
            raise FileExistsError("A camera with that name already exists.")

        if preserve_existing_source and existing_row is not None:
            existing_cam_type = str(existing_row["camera_type"] or "webcam")
            raw_val = (
                existing_row["source_raw"]
                if existing_row["source_raw"] not in (None, "")
                else existing_row["source"]
            )
            if existing_cam_type == "webcam":
                validated_source, norm_type = validate_camera_source(
                    raw_val, camera_type, resolve_dns=False
                )
            else:
                # Verify decryption succeeds under current key before preserving ciphertext
                plaintext = decrypt_camera_source(str(raw_val), existing_cam_type)
                validated_source, norm_type = validate_camera_source(
                    plaintext, camera_type, resolve_dns=False
                )
            safe_display_source = config.redact_camera_source(validated_source)
            stored_raw_source = encrypt_camera_source(validated_source, norm_type)
        else:
            if prevalidated_source is None or prevalidated_type is None:
                validated_source, norm_type = validate_camera_source(
                    source, camera_type, resolve_dns=False
                )
            else:
                validated_source, norm_type = prevalidated_source, prevalidated_type
            safe_display_source = config.redact_camera_source(validated_source)
            stored_raw_source = encrypt_camera_source(validated_source, norm_type)
        existing_settings = (
            _parse_json_dict(existing_row["config_json"]) if existing_row else None
        )
        clean_settings = validate_camera_settings(settings, existing=existing_settings)
        cfg_json = json.dumps(clean_settings)

        if existing_row is not None:
            if existing_name and existing_name != clean_name:
                collision = conn.execute(
                    "SELECT id FROM cameras WHERE name = ?", (clean_name,)
                ).fetchone()
                if collision:
                    raise ValueError("A camera with that name already exists.")
                conn.execute(
                    "UPDATE camera_zones SET camera_name = ? WHERE camera_name = ?",
                    (clean_name, existing_name),
                )
                _sync_users_on_camera_change(conn, existing_name, clean_name, now)
            next_status = (
                "deactivated" if not enabled else str(existing_row["status"] or "connecting")
            )
            if enabled and next_status == "deactivated":
                next_status = "connecting"
            try:
                conn.execute(
                    """
                    UPDATE cameras
                    SET name = ?, source = ?, source_raw = ?, camera_type = ?,
                        enabled = ?, status = ?, config_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        safe_display_source,
                        stored_raw_source,
                        norm_type,
                        1 if enabled else 0,
                        next_status,
                        cfg_json,
                        now,
                        int(existing_row["id"]),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("A camera with that name already exists.") from exc
        else:
            try:
                conn.execute(
                    """
                    INSERT INTO cameras (
                        name, source, source_raw, camera_type, enabled,
                        status, config_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_name,
                        safe_display_source,
                        stored_raw_source,
                        norm_type,
                        1 if enabled else 0,
                        "connecting" if enabled else "deactivated",
                        cfg_json,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise FileExistsError("A camera with that name already exists.") from exc
        row = conn.execute("SELECT * FROM cameras WHERE name = ?", (clean_name,)).fetchone()
    return parse_camera_row(row)


def delete_camera_config(db_connection, name: str) -> bool:
    now = _now_str()
    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM camera_zones WHERE camera_name = ?", (name,))
        cur = conn.execute("DELETE FROM cameras WHERE name = ?", (name,))
        if cur.rowcount > 0:
            _sync_users_on_camera_change(conn, name, None, now)
            return True
        return False


# ── CAMERA ZONES (ROI / RESTRICTED / PRIVACY MASK) ───────────

def _parse_zone_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    return {
        "id": int(data["id"]),
        "camera_name": str(data["camera_name"]),
        "name": str(data["name"]),
        "zone_type": str(data["zone_type"]),
        "points": _parse_json_list(data.get("points_json")),
        "enabled": bool(data["enabled"]),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def list_zones(
    db_connection,
    camera_name: str | None = None,
    allowed_cameras: list[str] | None = None,
) -> list[dict[str, Any]]:
    if allowed_cameras is not None and len(allowed_cameras) == 0:
        return []
    with db_connection() as conn:
        if camera_name:
            if allowed_cameras is not None and camera_name not in allowed_cameras:
                return []
            rows = conn.execute(
                "SELECT * FROM camera_zones WHERE camera_name = ? ORDER BY id ASC",
                (camera_name,),
            ).fetchall()
        elif allowed_cameras is not None:
            rows = conn.execute(
                """
                SELECT * FROM camera_zones
                WHERE camera_name IN (SELECT value FROM json_each(?))
                ORDER BY id ASC
                """,
                (json.dumps(allowed_cameras),),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM camera_zones ORDER BY id ASC").fetchall()
    return [_parse_zone_row(r) for r in rows]


def get_zone(db_connection, zone_id: int) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM camera_zones WHERE id = ?", (zone_id,)).fetchone()
    return _parse_zone_row(row) if row else None


def create_zone(
    db_connection,
    *,
    camera_name: str,
    name: str,
    zone_type: str,
    points: Any,
    enabled: bool = True,
) -> dict[str, Any]:
    clean_cam = validate_camera_name(camera_name)
    clean_name = validate_zone_name(name)
    clean_type = validate_zone_type(zone_type)
    clean_points = validate_polygon(points)
    now = _now_str()

    with db_connection() as conn:
        cam = conn.execute("SELECT id FROM cameras WHERE name = ?", (clean_cam,)).fetchone()
        if not cam:
            raise LookupError("Camera not found.")
        cur = conn.execute(
            """
            INSERT INTO camera_zones (
                camera_name, name, zone_type, points_json, enabled, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_cam,
                clean_name,
                clean_type,
                json.dumps(clean_points),
                1 if enabled else 0,
                now,
                now,
            ),
        )
        zone_id = int(cur.lastrowid or 0)
        row = conn.execute("SELECT * FROM camera_zones WHERE id = ?", (zone_id,)).fetchone()
    return _parse_zone_row(row)


def update_zone(
    db_connection,
    zone_id: int,
    *,
    name: str | None = None,
    zone_type: str | None = None,
    points: Any = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    with db_connection() as conn:
        existing = conn.execute("SELECT * FROM camera_zones WHERE id = ?", (zone_id,)).fetchone()
        if not existing:
            return None
        next_name = validate_zone_name(name) if name is not None else str(existing["name"])
        next_type = (
            validate_zone_type(zone_type) if zone_type is not None else str(existing["zone_type"])
        )
        next_points_json = (
            json.dumps(validate_polygon(points))
            if points is not None
            else str(existing["points_json"])
        )
        next_enabled = (
            (1 if enabled else 0) if enabled is not None else int(existing["enabled"])
        )
        conn.execute(
            """
            UPDATE camera_zones
            SET name = ?, zone_type = ?, points_json = ?, enabled = ?, updated_at = ?
            WHERE id = ?
            """,
            (next_name, next_type, next_points_json, next_enabled, _now_str(), zone_id),
        )
        row = conn.execute("SELECT * FROM camera_zones WHERE id = ?", (zone_id,)).fetchone()
    return _parse_zone_row(row)


def delete_zone(db_connection, zone_id: int) -> tuple[bool, str | None]:
    with db_connection() as conn:
        existing = conn.execute(
            "SELECT camera_name FROM camera_zones WHERE id = ?", (zone_id,)
        ).fetchone()
        if not existing:
            return False, None
        cam_name = str(existing["camera_name"])
        cur = conn.execute("DELETE FROM camera_zones WHERE id = ?", (zone_id,))
        return cur.rowcount > 0, cam_name


# ── ALERT LIFECYCLE & HISTORY ────────────────────────────────

def update_alert_status(
    db_connection,
    alert_id: int,
    status: str,
    actor: str,
    note: str | None = None,
) -> dict[str, Any] | None:
    norm_status = str(status or "").strip().lower()
    if norm_status not in VALID_ALERT_STATUSES:
        raise ValueError(f"status must be one of: {', '.join(VALID_ALERT_STATUSES)}.")
    clean_note = str(note or "").strip()[:500] or None
    now = _now_str()
    ack_flag = 0 if norm_status == "new" else 1
    source_kind = "human_reviewed" if norm_status != "new" else "ai_detection"

    with db_connection() as conn:
        existing = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        if not existing:
            return None
        conn.execute(
            """
            UPDATE alerts
            SET status = ?,
                acknowledged = ?,
                reviewed_by = ?,
                reviewed_at = ?,
                resolution_note = COALESCE(?, resolution_note),
                source_kind = ?
            WHERE id = ?
            """,
            (norm_status, ack_flag, actor[:120], now, clean_note, source_kind, alert_id),
        )
        conn.execute(
            """
            INSERT INTO alert_history (alert_id, actor, action, note, timestamp)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                alert_id,
                actor[:120],
                f"status:{norm_status}",
                clean_note,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
    return dict(row)


def add_alert_note(
    db_connection,
    alert_id: int,
    actor: str,
    note: str,
) -> dict[str, Any] | None:
    clean_note = str(note or "").strip()[:500]
    if not clean_note:
        raise ValueError("Note text is required.")
    now = _now_str()
    with db_connection() as conn:
        existing = conn.execute("SELECT id FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        if not existing:
            return None
        conn.execute(
            """
            UPDATE alerts
            SET resolution_note = ?,
                reviewed_by = ?,
                reviewed_at = ?,
                source_kind = 'human_reviewed'
            WHERE id = ?
            """,
            (clean_note, actor[:120], now, alert_id),
        )
        cur = conn.execute(
            """
            INSERT INTO alert_history (alert_id, actor, action, note, timestamp)
            VALUES (?, ?, 'note', ?, ?)
            """,
            (alert_id, actor[:120], clean_note, now),
        )
        entry_id = int(cur.lastrowid or 0)
        row = conn.execute("SELECT * FROM alert_history WHERE id = ?", (entry_id,)).fetchone()
    return dict(row)


def bulk_acknowledge_alerts(
    db_connection,
    alert_ids: list[int],
    actor: str,
    note: str | None = None,
) -> int:
    clean_ids = sorted(
        {
            int(i)
            for i in alert_ids
            if isinstance(i, int) and not isinstance(i, bool) and i > 0
        }
    )[:200]
    if not clean_ids:
        return 0
    clean_note = str(note or "").strip()[:500] or None
    now = _now_str()
    ids_json = json.dumps(clean_ids)
    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id, status FROM alerts WHERE id IN (SELECT value FROM json_each(?))",
            (ids_json,),
        ).fetchall()
        found_ids = [int(r["id"]) for r in existing]
        if not found_ids:
            return 0
        found_json = json.dumps(found_ids)
        conn.execute(
            """
            UPDATE alerts
            SET acknowledged = 1,
                status = CASE
                    WHEN COALESCE(status, 'new') = 'resolved' THEN 'resolved'
                    ELSE 'acknowledged'
                END,
                reviewed_by = ?,
                reviewed_at = ?,
                resolution_note = COALESCE(?, resolution_note),
                source_kind = 'human_reviewed'
            WHERE id IN (SELECT value FROM json_each(?))
            """,
            (actor[:120], now, clean_note, found_json),
        )
        conn.executemany(
            """
            INSERT INTO alert_history (alert_id, actor, action, note, timestamp)
            VALUES (?, ?, 'bulk_acknowledge', ?, ?)
            """,
            [(aid, actor[:120], clean_note, now) for aid in found_ids],
        )
    return len(found_ids)


def get_alert_history(db_connection, alert_id: int) -> list[dict[str, Any]]:
    with db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM alert_history WHERE alert_id = ? ORDER BY id DESC LIMIT 100",
            (alert_id,),
        ).fetchall()
    return [dict(r) for r in rows]


# ── NOTIFICATION SETTINGS & LOG ──────────────────────────────

def _row_to_notif_settings(row: sqlite3.Row | None) -> dict[str, Any]:
    if not row:
        return {
            "in_app_enabled": True,
            "email_enabled": False,
            "email_receiver": "",
            "email_configured": bool(config.EMAIL_SENDER and config.EMAIL_PASSWORD),
            "telegram_enabled": False,
            "telegram_chat_id": "",
            "telegram_configured": bool(config.TELEGRAM_BOT_TOKEN),
            "ntfy_enabled": False,
            "ntfy_url": config.NTFY_URL or "https://ntfy.sh",
            "ntfy_topic": "",
            "min_severity": "HIGH",
            "event_types": ["weapon", "detection", "face", "system"],
            "cooldown_sec": 30,
            "include_snapshot": False,
            "configured_in_db": False,
            "updated_at": _now_str(),
        }
    data = dict(row)
    raw_et = data.get("event_types_json")
    if raw_et is None:
        parsed_et = ["weapon", "detection", "face", "system"]
    else:
        parsed_et = _parse_json_list(raw_et)
    return {
        "in_app_enabled": bool(data["in_app_enabled"]),
        "email_enabled": bool(data["email_enabled"]),
        "email_receiver": str(data["email_receiver"] or ""),
        "email_configured": bool(config.EMAIL_SENDER and config.EMAIL_PASSWORD),
        "telegram_enabled": bool(data["telegram_enabled"]),
        "telegram_chat_id": str(data["telegram_chat_id"] or ""),
        "telegram_configured": bool(config.TELEGRAM_BOT_TOKEN),
        "ntfy_enabled": bool(data["ntfy_enabled"]),
        "ntfy_url": str(data["ntfy_url"] or "https://ntfy.sh"),
        "ntfy_topic": str(data["ntfy_topic"] or ""),
        "min_severity": str(data["min_severity"] or "HIGH"),
        "event_types": parsed_et,
        "cooldown_sec": int(data.get("cooldown_sec") or 30),
        "include_snapshot": bool(data.get("include_snapshot", 0)),
        "configured_in_db": bool(data.get("configured_in_db", 0)),
        "updated_at": data.get("updated_at"),
    }


def get_notification_settings(db_connection) -> dict[str, Any]:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM notification_settings WHERE id = 1").fetchone()
    return _row_to_notif_settings(row)


def _req_bool(payload: dict[str, Any], key: str, default: bool) -> bool:
    if key not in payload:
        return default
    val = payload[key]
    if not isinstance(val, bool):
        raise ValueError(f"{key} must be a boolean.")
    return val


def update_notification_settings(db_connection, payload: dict[str, Any]) -> dict[str, Any]:
    # Pre-validate webhook URL (including DNS lookup) BEFORE acquiring SQLite write lock
    prevalidated_ntfy_url: str | None = None
    if "ntfy_url" in payload:
        raw_url = str(payload.get("ntfy_url") or "https://ntfy.sh").strip()[:200]
        prevalidated_ntfy_url = validate_https_webhook_url(raw_url, resolve_dns=True)

    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing_row = conn.execute("SELECT * FROM notification_settings WHERE id = 1").fetchone()
        current = _row_to_notif_settings(existing_row)

        in_app = _req_bool(payload, "in_app_enabled", current["in_app_enabled"])
        email_enabled = _req_bool(payload, "email_enabled", current["email_enabled"])
        email_receiver = str(
            payload.get("email_receiver", current["email_receiver"]) or ""
        ).strip()[:160]
        if email_receiver and not _EMAIL_RE.fullmatch(email_receiver):
            raise ValueError("email_receiver must be a single valid email address.")

        telegram_enabled = _req_bool(payload, "telegram_enabled", current["telegram_enabled"])
        telegram_chat_id = str(
            payload.get("telegram_chat_id", current["telegram_chat_id"]) or ""
        ).strip()[:80]
        if telegram_chat_id and not re.fullmatch(r"^-?[A-Za-z0-9_@]{3,64}$", telegram_chat_id):
            raise ValueError("telegram_chat_id format is invalid.")

        ntfy_enabled = _req_bool(payload, "ntfy_enabled", current["ntfy_enabled"])
        if prevalidated_ntfy_url is not None:
            ntfy_url = prevalidated_ntfy_url
        else:
            ntfy_url = validate_https_webhook_url(
                str(current["ntfy_url"] or "https://ntfy.sh").strip()[:200],
                resolve_dns=False,
            )
        ntfy_topic = str(payload.get("ntfy_topic", current["ntfy_topic"]) or "").strip()[:100]
        if ntfy_topic and (
            ntfy_topic in (".", "..")
            or not re.fullmatch(r"^[A-Za-z0-9._-]{1,100}$", ntfy_topic)
        ):
            raise ValueError("ntfy_topic may only contain letters, digits, '.', '_' and '-'.")

        min_severity = str(
            payload.get("min_severity", current["min_severity"]) or "HIGH"
        ).strip().upper()
        if min_severity not in config.VALID_SEVERITIES:
            raise ValueError(f"min_severity must be one of: {', '.join(config.VALID_SEVERITIES)}.")

        raw_types = payload.get("event_types", current["event_types"])
        if not isinstance(raw_types, list):
            raise ValueError("event_types must be a list.")
        event_types: list[str] = []
        for t in raw_types:
            norm = str(t or "").strip().lower()
            if norm not in config.VALID_ALERT_TYPES:
                raise ValueError(f"Invalid event type: {norm!r}")
            if norm not in event_types:
                event_types.append(norm)

        raw_cd = payload.get("cooldown_sec", current["cooldown_sec"])
        if isinstance(raw_cd, bool):
            raise ValueError("cooldown_sec must be an integer.")
        try:
            cooldown_sec = int(raw_cd)
        except (TypeError, ValueError) as exc:
            raise ValueError("cooldown_sec must be an integer.") from exc
        if cooldown_sec < 5 or cooldown_sec > 3600:
            raise ValueError("cooldown_sec must be between 5 and 3600 seconds.")

        include_snapshot = _req_bool(payload, "include_snapshot", current["include_snapshot"])

        conn.execute(
            """
            UPDATE notification_settings
            SET in_app_enabled = ?,
                email_enabled = ?,
                email_receiver = ?,
                telegram_enabled = ?,
                telegram_chat_id = ?,
                ntfy_enabled = ?,
                ntfy_url = ?,
                ntfy_topic = ?,
                min_severity = ?,
                event_types_json = ?,
                cooldown_sec = ?,
                include_snapshot = ?,
                configured_in_db = 1,
                updated_at = ?
            WHERE id = 1
            """,
            (
                1 if in_app else 0,
                1 if email_enabled else 0,
                email_receiver,
                1 if telegram_enabled else 0,
                telegram_chat_id,
                1 if ntfy_enabled else 0,
                ntfy_url,
                ntfy_topic,
                min_severity,
                json.dumps(event_types),
                cooldown_sec,
                1 if include_snapshot else 0,
                _now_str(),
            ),
        )
        updated_row = conn.execute("SELECT * FROM notification_settings WHERE id = 1").fetchone()
    return _row_to_notif_settings(updated_row)


def record_notification_log(
    db_connection,
    *,
    channel: str,
    subject: str,
    severity: str,
    status: str,
    detail: str | None = None,
) -> int:
    with db_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO notification_log (channel, subject, severity, status, detail, timestamp)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                channel[:40],
                subject[:160],
                severity[:20],
                status[:30],
                (detail or "")[:300] or None,
                _now_str(),
            ),
        )
        new_id = int(cur.lastrowid or 0)
        count = int(conn.execute("SELECT COUNT(*) FROM notification_log").fetchone()[0])
        if count > MAX_NOTIFICATION_LOGS:
            conn.execute(
                """
                DELETE FROM notification_log WHERE id IN (
                    SELECT id FROM notification_log ORDER BY id ASC LIMIT ?
                )
                """,
                (count - MAX_NOTIFICATION_LOGS,),
            )
    return new_id


def get_notification_logs(db_connection, limit: int = 50) -> list[dict[str, Any]]:
    safe_limit = max(1, min(int(limit or 50), 200))
    with db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM notification_log ORDER BY id DESC LIMIT ?", (safe_limit,)
        ).fetchall()
    return [dict(r) for r in rows]
