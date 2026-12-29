"""Authenticated encryption at rest for sensitive camera connection strings (RTSP/RTSPS).

Uses ``cryptography.fernet.Fernet`` (AES-128-CBC + HMAC-SHA256) with ``MultiFernet``
support for zero-downtime key rotation. Keys are kept outside SQLite and Git via
``CREDENTIALS_ENCRYPTION_KEY`` or ``CREDENTIALS_KEY_FILE``.

Security boundary note:
    Encryption at rest protects stored camera credentials in SQLite database files,
    backups, and offline disk copies, but does NOT protect credentials against an
    attacker who has already achieved full host compromise on the running machine
    (where the runtime key and process memory are accessible).
"""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess  # nosec B404
import threading
import uuid
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

import config

logger = logging.getLogger("sentinel.crypto")

ENC_PREFIX = "enc:v1:"
_KEY_FILE_LOCK = threading.Lock()


class CredentialKeyError(RuntimeError):
    """Raised when the credential encryption key is missing, invalid, or mismatched."""


def generate_encryption_key() -> str:
    """Generate a new URL-safe base64-encoded 32-byte Fernet key."""
    return Fernet.generate_key().decode("ascii")


def validate_fernet_key(key_text: str) -> bytes:
    """Validate that a string is a properly formatted Fernet key."""
    try:
        raw = str(key_text or "").strip().encode("ascii", "strict")
        Fernet(raw)
    except Exception as exc:
        raise CredentialKeyError(
            "Invalid CREDENTIALS_ENCRYPTION_KEY format; "
            "expected a 32-byte URL-safe base64 Fernet key."
        ) from exc
    return raw


def is_encrypted(value: Any) -> bool:
    """Return True if the stored value uses the versioned ciphertext envelope."""
    return isinstance(value, str) and value.startswith(ENC_PREFIX)


def needs_encryption(source: Any, camera_type: str = "webcam") -> bool:
    """Return True for network/RTSP sources or any URI containing '://'."""
    norm_type = str(camera_type or "").strip().lower()
    if norm_type in ("rtsp", "rtsps", "ip", "network"):
        return True
    raw = str(source if source is not None else "").strip()
    return "://" in raw


def _read_key_file(key_path: str) -> str | None:
    if not key_path or not os.path.isfile(key_path):
        return None
    try:
        with open(key_path, "r", encoding="utf-8") as fh:
            content = fh.read().strip()
        return content or None
    except OSError as exc:
        raise CredentialKeyError(
            f"Unable to read credentials key file ({os.path.basename(key_path)})."
        ) from exc


def restrict_file_permissions(file_path: str) -> bool:
    """Apply restrictive owner-only permissions (POSIX chmod 0600 + Windows NTFS icacls)."""
    try:
        os.chmod(file_path, 0o600)
    except OSError:
        pass
    if os.name != "nt":
        return True
    username = (os.environ.get("USERNAME") or "").strip()
    if not username:
        return False
    domain = (os.environ.get("USERDOMAIN") or "").strip()
    principal = f"{domain}\\{username}" if domain else username
    icacls_exe = os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe"
    )
    if not os.path.isfile(icacls_exe):
        return False
    try:
        proc = subprocess.run(  # noqa: S603  # nosec B603
            [icacls_exe, file_path, "/inheritance:r", "/grant:r", f"{principal}:(R,W)"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0:
            return True
        if domain:
            fallback = subprocess.run(  # noqa: S603  # nosec B603
                [icacls_exe, file_path, "/inheritance:r", "/grant:r", f"{username}:(R,W)"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if fallback.returncode == 0:
                return True
        logger.warning(
            "Unable to restrict Windows NTFS ACL on %s (rc=%s); apply manual icacls hardening.",
            os.path.basename(file_path),
            proc.returncode,
        )
    except Exception as exc:
        logger.debug("Windows NTFS ACL helper skipped for %s: %s", os.path.basename(file_path), exc)
    return False


def _create_key_file_exclusive(key_path: str, key_str: str) -> str:
    """Atomically create key_path if absent; return existing content on concurrent race."""
    parent = os.path.dirname(os.path.abspath(key_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(key_path, flags, 0o600)
    except FileExistsError:
        existing = _read_key_file(key_path)
        if existing:
            return existing
        raise CredentialKeyError(
            f"Credentials key file ({os.path.basename(key_path)}) exists but is empty."
        ) from None
    except OSError as exc:
        raise CredentialKeyError(
            f"Unable to create credentials key file ({os.path.basename(key_path)})."
        ) from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(key_str)
        restrict_file_permissions(key_path)
        return key_str
    except OSError as exc:
        try:
            if os.path.exists(key_path):
                os.remove(key_path)
        except OSError:
            pass
        raise CredentialKeyError(
            f"Unable to persist credentials key file ({os.path.basename(key_path)})."
        ) from exc


def _replace_key_file_atomic(key_path: str, key_str: str) -> None:
    """Atomically overwrite key_path during intentional key rotation."""
    parent = os.path.dirname(os.path.abspath(key_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{key_path}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(key_str)
        os.replace(tmp_path, key_path)
        restrict_file_permissions(key_path)
    except OSError as exc:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise CredentialKeyError(
            f"Unable to update credentials key file ({os.path.basename(key_path)})."
        ) from exc


def _db_has_encrypted_cameras() -> bool:
    """Return True if the active SQLite database already stores enc:v1: camera rows."""
    db_path = getattr(config, "DB_PATH", "")
    if not db_path or not os.path.isfile(db_path):
        return False
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(db_path, timeout=2.0)
        row = conn.execute(
            "SELECT 1 FROM cameras WHERE source_raw LIKE 'enc:v1:%' LIMIT 1"
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False
    finally:
        if conn is not None:
            conn.close()


def _load_key_ring(*, create_if_missing: bool) -> list[Fernet]:
    """Load primary and optional previous Fernet keys outside SQLite."""
    primary_raw = str(getattr(config, "CREDENTIALS_ENCRYPTION_KEY", "") or "").strip()
    key_file = str(getattr(config, "CREDENTIALS_KEY_FILE", "") or "").strip()
    auto_gen = bool(getattr(config, "CREDENTIALS_AUTO_GENERATE_KEY", True))

    with _KEY_FILE_LOCK:
        if not primary_raw and key_file:
            primary_raw = _read_key_file(key_file) or ""

        if not primary_raw:
            if create_if_missing and auto_gen and key_file:
                if _db_has_encrypted_cameras():
                    raise CredentialKeyError(
                        "Refusing to generate a new credentials key because encrypted camera "
                        "records already exist in SQLite. Restore CREDENTIALS_KEY_FILE or set "
                        "CREDENTIALS_ENCRYPTION_KEY."
                    )
                primary_raw = _create_key_file_exclusive(key_file, generate_encryption_key())
                logger.info(
                    "Initialized local credentials encryption key file at %s.",
                    os.path.basename(key_file),
                )
            else:
                raise CredentialKeyError(
                    "Credentials encryption key is unavailable. Set CREDENTIALS_ENCRYPTION_KEY "
                    "or restore CREDENTIALS_KEY_FILE."
                )

    keys = [Fernet(validate_fernet_key(primary_raw))]
    prev_keys = getattr(config, "CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS", ()) or ()
    for prev in prev_keys:
        if str(prev or "").strip():
            keys.append(Fernet(validate_fernet_key(str(prev))))
    return keys


def encrypt_camera_source(raw_source: Any, camera_type: str = "webcam") -> str:
    """Encrypt sensitive network camera sources before storing in SQLite."""
    text = str(raw_source if raw_source is not None else "").strip()
    if not text:
        return ""
    if is_encrypted(text):
        return text
    if not needs_encryption(text, camera_type):
        return text
    mf = MultiFernet(_load_key_ring(create_if_missing=True))
    token = mf.encrypt(text.encode("utf-8")).decode("ascii")
    return f"{ENC_PREFIX}{token}"


def decrypt_camera_source(stored_source: str | None, camera_type: str = "webcam") -> str:
    """Decrypt a stored camera source, failing closed if the key is missing or mismatched."""
    text = str(stored_source if stored_source is not None else "").strip()
    if not text:
        return ""
    if not is_encrypted(text):
        return text
    try:
        token = text[len(ENC_PREFIX) :].encode("ascii", "strict")
    except UnicodeError as exc:
        raise CredentialKeyError(
            "Stored camera credentials contain invalid ciphertext encoding."
        ) from exc
    mf = MultiFernet(_load_key_ring(create_if_missing=False))
    try:
        return mf.decrypt(token).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError) as exc:
        raise CredentialKeyError(
            "Stored camera credentials could not be decrypted with the active encryption key."
        ) from exc


def rotate_camera_credentials(
    db_connection,
    new_key: str,
    *,
    persist_key_file: bool = False,
) -> int:
    """Re-encrypt all stored camera credentials under ``new_key`` inside a transaction.

    When ``persist_key_file=True`` and ``CREDENTIALS_ENCRYPTION_KEY`` is not overriding
    the file, atomically writes ``new_key`` to ``CREDENTIALS_KEY_FILE`` after commit.
    """
    new_fernet = Fernet(validate_fernet_key(new_key))
    current_ring = MultiFernet(_load_key_ring(create_if_missing=False))
    rotated = 0
    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT id, source, source_raw, camera_type FROM cameras"
        ).fetchall()
        for row in rows:
            cam_type = str(row["camera_type"] or "webcam")
            raw_val = row["source_raw"] if row["source_raw"] not in (None, "") else row["source"]
            raw_text = str(raw_val or "").strip()
            if not raw_text:
                continue
            if is_encrypted(raw_text):
                try:
                    token = raw_text[len(ENC_PREFIX) :].encode("ascii", "strict")
                    plaintext = current_ring.decrypt(token).decode("utf-8")
                except (InvalidToken, ValueError, UnicodeError) as exc:
                    raise CredentialKeyError(
                        "Cannot rotate key: existing camera credential failed decryption."
                    ) from exc
            elif needs_encryption(raw_text, cam_type):
                plaintext = raw_text
            else:
                continue
            new_token = new_fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")
            redacted = config.redact_camera_source(plaintext)
            conn.execute(
                "UPDATE cameras SET source = ?, source_raw = ? WHERE id = ?",
                (redacted, f"{ENC_PREFIX}{new_token}", int(row["id"])),
            )
            rotated += 1

    env_key = str(getattr(config, "CREDENTIALS_ENCRYPTION_KEY", "") or "").strip()
    if persist_key_file and not env_key:
        key_file = str(getattr(config, "CREDENTIALS_KEY_FILE", "") or "").strip()
        if key_file:
            with _KEY_FILE_LOCK:
                _replace_key_file_atomic(key_file, str(new_key).strip())
    return rotated
