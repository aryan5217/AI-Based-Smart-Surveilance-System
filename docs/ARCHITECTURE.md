# Sentinel AI — System Architecture, API & Database Schema

## 1. Runtime Architecture & Data Flow

Sentinel AI runs as a single coordinated Python process via [`run.py`](../run.py) (`sentinel/launcher.py:SentinelRuntime`), serving both the REST/SSE/MJPEG API and the pre-built React 19 SPA (`frontend/dist/`) on the same origin (`http://127.0.0.1:5000`).

### Frame Processing Pipeline (`CameraWorker`)
1. **Capture:** Acquires frame from USB webcam (MSMF/DirectShow) or authorized RTSP/RTSPS source with exponential-backoff auto-reconnection.
2. **Fail-Closed Zone Policy:** Snapshots camera settings, active zones, and monotonic `_privacy_version`. If zone metadata failed to load from SQLite, the worker fails closed (`status="offline"`, clears `latest_jpeg`, halts recording).
3. **Pre-Exposure Privacy Masking:** Calls `apply_privacy_masks(frame, zones)` immediately after capture — filling enabled `privacy_mask` polygons with opaque matte charcoal pixels **before** any downstream consumer sees the frame.
4. **Mid-Frame Race Protection:** Every frame carries `frame_priv_ver`. When an admin adds/edits/deletes a zone, `reload_config()` increments `_privacy_version`, calls `VideoRecorder.reset_for_privacy(new_ver)` atomically under `recorder._lock` (flushing the JPEG prebuffer and closing any active clip), clears AI queues/caches, and wipes `latest_jpeg`. Any in-flight capture or AI frame with a mismatched version is discarded before publishing.
5. **Motion & AI Inference:** Frame enhancer computes optional motion detection; background AI worker runs thread-safe `ModelManager.detect()` (YOLOv8s) with per-camera thresholds (`person_conf`, `general_conf`) and zone evaluation (`roi` filtering, `restricted` escalation to `HIGH`).
6. **Recording, Alerts & Streaming:** `VideoRecorder` stores JPEG Q80 prebuffer frames and writes dynamic-FPS MP4 clips; alerts store optional masked snapshots and broadcast over `EventBus` (SSE) and `NotificationWorker` (separate audio alarm thread + external network thread).

---

## 2. REST & Streaming API Reference

All `/api/*` endpoints (except `/api/health`, `/api/config`, `/api/auth/login`, `/api/auth/status`) require an authenticated server-side session cookie (`sentinel_ai_session`). All state-changing methods (`POST`, `PUT`, `PATCH`, `DELETE`) require `X-CSRF-Token` and same-origin `Origin` verification.

| Group | Endpoint | Methods | Role Required | Purpose |
| --- | --- | --- | --- | --- |
| **Auth** | `/api/config`, `/api/auth/status` | `GET` | Public | Client capabilities, auth status, active role, CSRF token |
| | `/api/auth/login`, `/api/auth/logout` | `POST` | Public / Auth | scrypt login (rate-limited) and immediate session revocation |
| **Streams & SSE** | `/api/stream/<cam_name>` | `GET` | Auth + Camera Scope | Live MJPEG stream with O(1) revocation epoch check |
| | `/api/events` | `GET` | Auth (Viewer-scoped) | Real-time SSE (`alert`, `camera_status`, `health`, `connected`) |
| **Cameras** | `/api/cameras` | `GET`, `POST` | Auth (scoped) / `admin` | List cameras (redacted URLs) or create USB/RTSP camera |
| | `/api/cameras/<cam_name>` | `PUT`, `PATCH`, `DELETE` | `admin` | Update config (preserving encrypted RTSP creds) or delete |
| | `/api/cameras/<cam_name>/state` | `PATCH`, `POST` | `admin`, `operator` | Real backend-controlled camera activation/deactivation |
| | `/api/cameras/test` | `POST` | `admin` | SSRF-checked, TCP + OpenCV bounded connection test |
| **Zones** | `/api/zones` | `GET`, `POST` | Auth (scoped) / `admin` | List or create normalized polygon ROI / restricted / privacy mask |
| | `/api/zones/<id>` | `PATCH`, `DELETE` | `admin` | Update/toggle or delete zone (triggers live worker reload) |
| **Alerts** | `/api/alerts`, `/api/stats`, `/api/analytics` | `GET` | Auth (Viewer-scoped) | Paginated/filtered alerts, KPI totals, 1–60d trend analytics |
| | `/api/alerts/acknowledge/<id>` | `POST` | `admin`, `operator` | Quick acknowledge alert |
| | `/api/alerts/<id>/status` | `PATCH` | `admin`, `operator` | Transition `new` / `acknowledged` / `resolved` + optional note |
| | `/api/alerts/<id>/notes`, `/history` | `POST`, `GET` | `admin`, `operator` / Auth | Add operator note; view triage history timeline |
| | `/api/alerts/bulk-acknowledge` | `POST` | `admin`, `operator` | Bulk acknowledge multiple alert IDs |
| | `/api/alerts/export` | `GET` | Auth (Viewer-scoped) | Formula/DDE-neutralized CSV export |
| | `/api/alerts/<id>/snapshot` | `GET` | Auth (Viewer-scoped) | Serve masked alert JPEG snapshot |
| | `/api/alerts/clear` | `POST` | `admin` | Delete all alerts & history rows |
| **Recordings** | `/api/footage`, `/api/footage/<id>` | `GET`, `DELETE` | Auth (scoped) / `admin` | Paginated clip library & deletion |
| | `/footage/<filename>`, `/footage/stream/<id>` | `GET` | Auth (Viewer-scoped) | HTTP `Range` MP4 playback & MJPEG fallback stream |
| | `/api/storage/retention/run` | `POST` | `admin` | Manual quota/age retention sweep |
| **Notifications** | `/api/notifications/settings` | `GET`, `PATCH` | Auth (redacted) / `admin` | Read or update in-app/SMTP/Telegram/ntfy preferences |
| | `/api/notifications/test`, `/logs` | `POST`, `GET` | `admin` / `admin`, `operator` | Trigger safe test notification; view delivery history |
| **Users & Audit** | `/api/users`, `/api/users/<id>` | `GET`, `POST`, `PATCH`, `DELETE` | `admin` | RBAC account management & immediate session revocation |
| | `/api/audit-logs`, `/api/system/health` | `GET` | `admin` / Auth (scoped) | Security audit log & scoped host/engine/model telemetry |
| **Demo Mode** | `/api/demo/overview`, `/stream/<cam>`, `/footage/<id>` | `GET` | Auth | Isolated synthetic demo overview, MJPEG feeds & MP4 clip |
| | `/api/demo/simulate-event`, `/alerts/<id>/status`, `/reset` | `POST`, `PATCH` | `admin`, `operator` | Trigger simulated events, triage demo alerts, reset demo DB |
| **Biometrics** | `/api/faces`, `/api/faces/register`, `/api/faces/<id>/access-level`, `/api/faces/<id>` | `GET`, `POST`, `PATCH`, `DELETE` | `admin`/`operator` (`GET`), `admin` (writes) | Enrollment (`POST /api/faces/register`) locked off (`403`) by default (`BIOMETRICS_ENABLED=false`) |

---

## 3. SQLite Database Schema (`data/surveillance.db`)

SQLite runs in `WAL` mode (`PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA foreign_keys=ON`). All Phase 4/5 migrations are additive and idempotent.

| Table | Purpose & Key Columns |
| --- | --- |
| `users` | RBAC accounts: `id`, `username` (`UNIQUE NOCASE`), `password_hash` (scrypt), `role` (`admin`/`operator`/`viewer`), `is_active`, `allowed_cameras_json`, timestamps |
| `sessions` | Revocable server-side sessions: `sid` (SHA-256 hash), `admin_id`, `csrf_token`, `expires_at`, `revoked`, `role`, `user_id`, `allowed_cameras_json` |
| `cameras` | Registered cameras: `name` (`UNIQUE`), `source` (redacted display URL), `source_raw` (Fernet `enc:v1:` ciphertext for RTSP), `camera_type`, `enabled`, `status`, `fps`, `ai_fps`, `last_error`, `config_json` |
| `camera_zones` | Normalized polygons: `camera_name`, `name`, `zone_type` (`roi`/`restricted`/`privacy_mask`), `points_json`, `enabled` |
| `alerts` | Detection & incident records: `camera_name`, `label`, `confidence`, `alert_type`, `severity`, `status` (`new`/`acknowledged`/`resolved`), `reviewed_by`, `reviewed_at`, `resolution_note`, `zone_name`, `source_kind`, `snapshot_path`, `footage_id` |
| `alert_history` | Per-incident audit trail: `alert_id`, `actor`, `action`, `note`, `timestamp` |
| `footage` | Indexed MP4 recordings: `camera_name`, `filepath`, `trigger`, `started_at`, `ended_at`, `size_kb` |
| `notification_settings` | Singleton (`id=1`) channel preferences, severity/event filters, `cooldown_sec`, `include_snapshot`, `configured_in_db` |
| `notification_log` | Bounded (500 rows) notification delivery & test status log |
| `audit_log` | Bounded (20,000 rows) security audit ledger |
| `system_heartbeat` | Engine component heartbeats (`ai_engine`, PID, capture FPS, AI FPS, verified `models_json`) |
| `known_faces` | Biometric metadata table (unused while `BIOMETRICS_ENABLED=false`) |

**Isolated Demo Database (`data/demo/demo_sentinel.db`):** Separate SQLite file containing `demo_alerts` and `demo_footage` (with in-memory simulated camera definitions) — never joins or writes to `data/surveillance.db`.

---

## 4. AI Model Capabilities & Limitations

- **Active Default Model:** `yolov8s.pt` (11.16M parameters, 28.6 GFLOPs, 80 COCO object classes).
- **Verified CPU Throughput (12-thread host):** `94.2 ms` (`10.6 FPS`) at `imgsz=640`; `52.0 ms` (`19.2 FPS`) at `imgsz=416`; `37.0 ms` (`27.0 FPS`) at `imgsz=320`.
- **Honest Capability Reporting:** `/api/system/health` dynamically inspects `primary_model.names` and `weapons_model.names`. Without a custom `weapons.pt`, firearm, gun, fire, and smoke detection flags are reported as `false` and are never advertised as operational.
- **Optional Weight Integrity:** Set `YOLO_MODEL_SHA256` (and `WEAPONS_MODEL_SHA256` if used) in `.env` to enforce SHA-256 verification before loading model files.
