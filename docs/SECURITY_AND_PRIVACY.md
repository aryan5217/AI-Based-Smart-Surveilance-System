# Sentinel AI — Security Architecture, Encryption, Privacy & Licensing

## 1. Security Architecture & Trust Boundary

Sentinel AI is built for **local-first / trusted-LAN operation** (`FLASK_HOST=127.0.0.1`, `ALLOW_NON_LOCAL_BIND=false` by default):

- **Authentication & Sessions:** Constant-time username checks + Werkzeug `scrypt` password hashing; SHA-256-hashed session tokens stored in SQLite (`HttpOnly`, `SameSite=Lax`, conditional `Secure` + HSTS when served over HTTPS); login rate limiting (`429` + `Retry-After`); O(1) in-memory session-revocation epoch + periodic SQLite checks across active MJPEG streams and SSE connections.
- **Authorization (RBAC):** Server-side enforcement on every protected endpoint (`admin`, `operator`, and camera-scoped `viewer`). Viewers cannot enumerate cameras, snapshots, recordings, alerts, or SSE events outside their explicit `allowed_cameras`.
- **CSRF, CORS & CSP:** Per-session `X-CSRF-Token` + `Origin` verification on all mutating endpoints; strict `CORS_ALLOWED_ORIGINS` (wildcards `*` rejected at startup); strict Content-Security-Policy with zero `unsafe-inline` scripts/styles when serving `frontend/dist/`.
- **SSRF & Input Validation:** Camera RTSP URLs and HTTPS notification webhooks reject `file://`, `http://`, loopback, link-local/cloud metadata (`169.254.169.254`, `100.100.100.200`), CGNAT (`100.64.0.0/10`), multicast, reserved IPs, and unencoded `/` or `@` injection in userinfo.
- **Path Containment & Exports:** Footage/snapshot/face file operations enforce `islink=False`, `os.path.realpath`, `os.path.commonpath`, and extension allowlists. CSV exports neutralize spreadsheet formula/DDE injection (including Unicode whitespace prefixes).

---

## 2. RTSP Credential Encryption at Rest

Sensitive network camera connection strings (`rtsp://` / `rtsps://`) are encrypted before storage in `cameras.source_raw` using **`cryptography.fernet.Fernet`** (`AES-128-CBC + HMAC-SHA256`) with a versioned `enc:v1:` envelope (`sentinel/crypto.py`).

### Key Management
- **Dedicated Key Location:** Loaded from `CREDENTIALS_ENCRYPTION_KEY` in `.env` / OS environment, or from `CREDENTIALS_KEY_FILE` (default `data/.credentials.key`) — kept outside the SQLite database file and excluded from Git (`*.key`, `.credentials.key`, `data/`).
- **Atomic First-Run Creation:** If neither is set and `CREDENTIALS_AUTO_GENERATE_KEY=true`, a 32-byte Fernet key is created atomically (`O_CREAT | O_EXCL`) and restricted via `chmod 0600` (POSIX) and best-effort owner-only Windows NTFS ACL (`icacls`).
- **Fail-Closed Key-Loss Protection:** If `cameras.source_raw` already contains `enc:v1:` rows and the key file is missing or wrong, Sentinel AI **refuses** to silently generate a replacement key, marks affected RTSP cameras `offline` with an explicit diagnostic in the UI, and returns HTTP `503` on source-preserving edits rather than overwriting encrypted credentials.

### Windows NTFS Permission Hardening
Sentinel AI automatically attempts to apply owner-only NTFS permissions when creating `.credentials.key` and `.secret_key`. On multi-user Windows hosts, verify or enforce NTFS ACLs manually in PowerShell:

```powershell
# Inspect current ACLs
icacls .\data\.credentials.key
icacls .\data\.secret_key

# Restrict strictly to current Windows user (removes inherited group/user permissions)
icacls .\data\.credentials.key /inheritance:r /grant:r "$($env:USERNAME):(R,W)"
icacls .\data\.secret_key /inheritance:r /grant:r "$($env:USERNAME):(R,W)"
```

### Key Backup, Rotation & Recovery
1. **Separate Backups:** Back up `CREDENTIALS_ENCRYPTION_KEY` (or `data/.credentials.key`) **separately** from `data/surveillance.db` (e.g., in a password manager or offline encrypted vault). Do **not** archive `.credentials.key` inside the same unencrypted zip as `surveillance.db`.
2. **Key Rotation Procedure:**
   ```powershell
   # Generate a new Fernet key
   $NewKey = .\.venv\Scripts\python.exe -c "from sentinel.crypto import generate_encryption_key; print(generate_encryption_key())"

   # Rotate all stored RTSP rows atomically inside SQLite and update CREDENTIALS_KEY_FILE
   .\.venv\Scripts\python.exe -c "import database as db; db.init_db(); print('Rotated rows:', db.rotate_camera_credentials('$NewKey', persist_key_file=True))"
   ```
   *(If managing keys via `.env` instead of a key file, set `CREDENTIALS_ENCRYPTION_KEY=<new_key>` and temporarily place the prior key in `CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS=<old_key>` until verified, then remove `CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS`.)*
3. **Key Recovery:** If the encryption key is permanently lost, stored RTSP URLs cannot be decrypted; restore the key from your separate key backup, or re-enter each RTSP camera's URL in **Cameras -> Configure**.

### Critical Security Boundary Disclosures
- **Host Compromise:** Encryption at rest protects credentials inside SQLite database files, disk images, and database backups. It does **not** protect credentials against an attacker who already has full host compromise on the running Windows machine (where the active key and process memory are accessible).
- **Pre-Encryption Backups & SQLite Free Pages:** Backups or unvacuumed SQLite database pages created *before* Phase 5 credential encryption may still contain legacy plaintext RTSP credentials. After migrating an older pre-Phase-5 database, run `VACUUM` once and securely retire pre-encryption backups:
  ```powershell
  .\.venv\Scripts\python.exe -c "import database as db; c = db.get_conn(); c.execute('VACUUM'); c.close()"
  ```

---

## 3. Data Backup & Restoration

1. **Stop Sentinel AI cleanly** (`Ctrl+C`) so SQLite WAL checkpoints cleanly.
2. **Back up application data** (excluding `.credentials.key` and `.secret_key`, which should be backed up separately):
   - `data/surveillance.db`
   - `data/footage/` and `data/snapshots/` (if video archival is required)
3. **Restore:** Stop Sentinel AI, copy `surveillance.db` back to `data/surveillance.db`, restore your matching `CREDENTIALS_ENCRYPTION_KEY` / `data/.credentials.key`, and restart `python run.py`.
4. **Rollback Caveat:** Rolling back from Phase 5 (`054c5dd`+) to Phase 4 (`18480d0`) after migrating RTSP rows to `enc:v1:` requires restoring a pre-Phase-5 database backup, because Phase 4 does not decrypt `enc:v1:` ciphertexts.

---

## 4. Privacy & Retention Policies

- **Non-Retroactive Privacy Masks:** Privacy masks obscure image pixels immediately after capture before streams, recordings, snapshots, AI inference, or notifications see them. **Newly created or edited privacy masks apply prospectively only and do NOT retroactively redact previously recorded video clips or previously captured alert snapshots.** Delete older unredacted clips manually in **Recordings** or wait for retention expiry.
- **Retention & Storage Quotas:** Controlled by `FOOTAGE_RETENTION_DAYS` (default `7`), `MAX_FOOTAGE_DISK_GB` (default `10.0`), and `SNAPSHOT_RETENTION_DAYS` (default `14`). Active recording files are protected from deletion during automated and manual sweeps.
- **Biometrics Governance:** `BIOMETRICS_ENABLED=false` and `FACE_INCLUDE_LOOSE_FILES=false` by default. Biometric enrollment endpoints return `403` unless explicitly enabled after privacy, consent, and retention review.
- **External Notifications:** Disabled by default; `include_snapshot` defaults to `false` so private camera frames are never transmitted externally unless explicitly opted in by an administrator.

---

## 5. Dependency & AI Model Licensing Audit

Before public distribution, review upstream licenses (verified against installed package metadata):

| Component | Version | License | Redistribution Notes |
| --- | --- | --- | --- |
| `ultralytics` & `yolov8s.pt` | `8.4.265` | **AGPL-3.0** | Copyleft; public network/binary distribution requires AGPL-3.0 compliance or an Ultralytics Enterprise license. (`yolov8s.pt` was present in initial commit `c5c3513`; `*.pt` is in `.gitignore` for future models.) |
| `flask`, `python-dotenv`, `psutil`, `numpy` | Core | BSD-3-Clause | Permissive |
| `opencv-python`, `torch`, `cryptography` | Core | Apache-2.0 (dual BSD/LLVM) | Permissive |
| `flask-cors`, `Pillow`, React 19, Vite 6, TS 5.8, Lucide | Core | MIT / MIT-CMU | Permissive |
| `waitress` | `3.0.2` | ZPL 2.1 | Permissive |
| `IBM Plex Sans` & `IBM Plex Mono` (`@fontsource`) | `5.2.5` | SIL OFL 1.1 | Permissive font license |
