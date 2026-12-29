# Sentinel AI

Local-first, AI-powered smart surveillance management console built with **Python (Flask + Waitress + OpenCV + Ultralytics YOLOv8 + SQLite)** and **React 19 + Vite 6 + TypeScript**.

Designed for secure localhost and trusted-LAN surveillance operations, privacy-first monitoring, role-based access control, and hardware-free college demonstrations.

![Sentinel AI Operations Overview](docs/screenshots/dashboard-dark.png)

---

## Key Features

- **Unified Local Operations Console:** Matte-graphite dark-first React 19 interface with full light-mode parity, responsive layouts (`320px` to `1920px`), keyboard navigation, and WCAG 2.2 AA accessibility.
- **Role-Based Access Control (RBAC):** Server-enforced `admin`, `operator`, and camera-scoped `viewer` accounts with scrypt password hashing, revocable SQLite sessions, CSRF/Origin enforcement, and instant session revocation on role/camera/password updates.
- **Live Camera Monitoring & Lifecycle:** Multi-camera grid (`1x1` / `2x2`) + fullscreen view, backend-controlled camera activation/deactivation, exponential-backoff auto-reconnection, USB webcam (`0..15`) and authorized RTSP/RTSPS source management, and bounded connection testing.
- **Detection Regions & Pre-Exposure Privacy Masks:** Interactive normalized `[0.0, 1.0]` polygon editor (pointer + keyboard coordinates + presets) for Regions of Interest (`roi`), restricted-zone escalation (`restricted`), and `privacy_mask` zones applied immediately after frame capture — before live MJPEG streams, recordings, snapshots, AI inference, or external notifications receive image pixels. *(Newly configured privacy masks apply prospectively and do **not** retroactively redact previously recorded footage or snapshots.)*
- **Alert Triage & Incident Ledger:** `new` -> `acknowledged` -> `resolved` workflow, operator notes, per-incident resolution history, bulk acknowledgement, linked snapshots & recordings, formula-safe CSV export, and explicit distinction between unreviewed AI detections and human-reviewed incidents.
- **Recording Library & Retention Management:** Dynamic-FPS MP4 recording with JPEG-compressed pre-event buffers, HTTP `Range` streaming + MJPEG fallback playback, configurable retention days and disk quotas, and active-recording protection during sweeps.
- **Encrypted RTSP Credentials at Rest:** Authenticated Fernet (`AES-128-CBC + HMAC-SHA256`) encryption for stored RTSP URLs using a dedicated key outside SQLite and Git (`CREDENTIALS_ENCRYPTION_KEY` / `CREDENTIALS_KEY_FILE`), automatic legacy migration, and key rotation support.
- **Notifications (Disabled Externally by Default):** Real-time in-app SSE notifications plus optional free-tier SMTP email, Telegram Bot, and HTTPS ntfy adapters with severity/category filters, cooldown deduplication, delivery logs, and safe test buttons.
- **Isolated College Demonstration Mode:** Hardware-free demonstration workspace backed by a completely separate `data/demo/demo_sentinel.db` database, synthetic OpenCV MJPEG streams stamped `SIMULATED DEMO FEED - NOT REAL AI DETECTION`, simulated recordings/alerts/analytics, read-only role perspective previews, and one-click reset.
- **Biometrics Disabled by Default:** `BIOMETRICS_ENABLED=false` and `FACE_INCLUDE_LOOSE_FILES=false` remain locked off by default until explicit consent, retention, and accuracy governance is approved.

---

## Verified AI Detection Capabilities

Sentinel AI uses **Ultralytics YOLOv8s (`yolov8s.pt`)** trained on the standard **80 COCO classes**. To keep the repository lightweight and respect upstream AGPL-3.0 weight licensing, `yolov8s.pt` is **not** tracked in Git `HEAD` and is downloaded locally during setup (with optional SHA-256 verification via `YOLO_MODEL_SHA256`).

| Capability | Status with Default `yolov8s.pt` | Notes |
| --- | --- | --- |
| Person detection (`person`) | **Supported** | Configurable `person_conf` threshold per camera |
| Vehicle detection (`car`, `truck`, `bus`, `motorcycle`, `bicycle`) | **Supported** | Toggleable under `vehicle` category |
| Common threat objects (`knife`, `scissors`, `baseball bat`) | **Supported** | Escalated to `CRITICAL` severity |
| Motion detection | **Supported** | Frame-differencing enhancer with configurable sensitivity |
| Firearms / guns / fire / smoke | **Not supported by default** | Explicitly reported as `false` in `/api/system/health` unless a verified custom `WEAPONS_MODEL` (`weapons.pt`) is provided locally |
| License plate recognition (ALPR) | **Out of scope** | Legacy unused stubs and `easyocr` were removed |
| Biometric face recognition | **Disabled by default** | Locked behind `BIOMETRICS_ENABLED=false` |

---

## Architecture

```mermaid
flowchart LR
    CAM["USB Webcam / RTSP Cameras"] --> CW["CameraWorker\n(Capture -> Privacy Masks -> Motion/Overlay)"]
    CW --> REC["VideoRecorder\n(JPEG Prebuffer -> MP4 Clips)"]
    CW --> AI["ModelManager\n(YOLOv8s Thread-Safe Inference)"]
    AI --> DB[("SQLite WAL DB\ndata/surveillance.db")]
    REC --> DB
    AI --> BUS["In-Process EventBus\n(SSE Real-Time Events)"]
    AI --> NOTIF["NotificationWorker\n(Alarm Thread + SMTP/ntfy/Telegram)"]
    KEY["External Fernet Key\n(.credentials.key / ENV)"] -.-> DB
    DB --> API["Flask + Waitress API\n(127.0.0.1:5000, RBAC + CSRF)"]
    CW --> API
    BUS --> API
    API --> UI["React 19 + Vite + TS Console\n(frontend/dist, Same-Origin)"]
    DEMO[("Isolated Demo DB\ndata/demo/demo_sentinel.db")] --> API
```

---

## Technology Stack

- **Backend:** Python 3.11+ (supported: Python 3.11–3.13), Flask 3, Waitress, SQLite (WAL mode), `cryptography` (Fernet/MultiFernet), `psutil`, `Pillow`, `python-dotenv`
- **AI & Computer Vision:** OpenCV (`opencv-python`), NumPy, Ultralytics YOLOv8 (`yolov8s.pt`), PyTorch
- **Frontend:** Node.js 20+ LTS, React 19, TypeScript 5.8 (strict), Vite 6, React Router 7, `lucide-react`, self-hosted `IBM Plex Sans` & `IBM Plex Mono`, strict zero-`unsafe-inline` CSP
- **Verification Tooling:** `pytest`, `pytest-cov`, `ruff`, `bandit`, `pip-audit`, ESLint + `jsx-a11y`, Vitest 4 + React Testing Library + `axe-core`, Playwright (Chromium, Firefox, WebKit)

---

## Project Directory Structure

```text
.
├── run.py                      # Recommended unified single-command launcher
├── app.py                      # Flask API, RBAC/CSRF middleware, SSE & same-origin SPA server
├── config.py                   # Environment-driven configuration & fail-closed security validator
├── database.py                 # SQLite WAL layer, sessions, alerts, footage, cameras & audit log
├── ai_engine.py                # Legacy standalone engine entrypoint (unified run.py preferred)
├── sentinel/
│   ├── camera.py               # CameraWorker & CameraManager (capture, AI loop, live reload)
│   ├── crypto.py               # Fernet/MultiFernet RTSP credential encryption & NTFS ACL helper
│   ├── db_phase4.py            # Additive schema & CRUD for RBAC users, zones, incidents, notifs
│   ├── demo.py                 # Isolated demo DB, synthetic MJPEG streams & MP4 clip generator
│   ├── detector.py             # ModelManager (YOLOv8s) & fail-closed FaceRegistry
│   ├── events.py               # Bounded drop-oldest EventBus for SSE
│   ├── health.py               # Host CPU/RAM/disk, heartbeat, and verified model telemetry
│   ├── launcher.py             # SentinelRuntime orchestration & deterministic graceful shutdown
│   ├── notifier.py             # Decoupled audio alarm & SMTP/Telegram/ntfy worker + tests
│   ├── recorder.py             # Dynamic-FPS VideoRecorder with JPEG-compressed prebuffer
│   ├── routes_phase4.py        # REST endpoints for users, cameras, zones, alerts, notifs, demo
│   ├── storage.py              # Disk quota monitoring, TTL cache & retention sweep scheduler
│   └── zones.py                # Polygon math, privacy masking, SSRF validators & schedules
├── frontend/                   # React 19 + Vite 6 + TypeScript console (builds to frontend/dist)
├── scripts/
│   ├── setup.ps1               # Safe isolated Windows setup script (.venv + frontend build)
│   └── start.ps1               # Safe local Windows launcher (wraps run.py)
├── docs/                       # Architecture, security/privacy, operations/demo & roadmap docs
└── tests/                      # 78+ unit, integration, and security regression tests
```

Runtime files created automatically and excluded from Git: `data/surveillance.db`, `data/.secret_key`, `data/.credentials.key`, `data/footage/`, `data/snapshots/`, `data/logs/`, `data/demo/`, and `.env`.

---

## Screenshots

| Zones & Privacy Masks (Dark) | Users & RBAC (Dark) |
| --- | --- |
| ![Zones and Privacy Masks](docs/screenshots/zones-masks-dark.png) | ![Users and RBAC](docs/screenshots/users-rbac-dark.png) |

| Isolated Demo Mode (Dark) | Isolated Demo Mode (Light) |
| --- | --- |
| ![Demo Mode Dark](docs/screenshots/demo-mode-dark.png) | ![Demo Mode Light](docs/screenshots/demo-mode-light.png) |

| Notification Routing & Biometric Governance |
| --- |
| ![Settings and Notifications](docs/screenshots/settings-notifications-dark.png) |

---

## Windows Installation & Quick Start

### Prerequisites
- **Windows 10 / 11** (64-bit)
- **Python 3.11 – 3.13** (`>= 3.11` enforced by `scripts/setup.ps1`; global site-packages are never modified)
- **Node.js 20+ LTS** and `npm` (`>= 20` enforced by `scripts/setup.ps1` for building the React console)

### Model Weights Acquisition (`yolov8s.pt`)
`yolov8s.pt` is excluded from Git `HEAD`. To enable real-time YOLO object detection locally, download the official Ultralytics `yolov8s.pt` weights into the repository root and verify its SHA-256 digest:

```powershell
# Download official yolov8s.pt via Ultralytics into the repository root
.\.venv\Scripts\python.exe -c "from ultralytics import YOLO; YOLO('yolov8s.pt')"

# Verify SHA-256 integrity (expected: 1F47A78BF100391C2A140B7AC73A1CAAE18C32779BE7D310658112F7AC9AA78A)
Get-FileHash -Algorithm SHA256 .\yolov8s.pt
```

Set `YOLO_MODEL_SHA256=1f47a78bf100391c2a140b7ac73a1caae18c32779be7d310658112f7ac9aa78a` in `.env` to enforce integrity verification on every startup. *(Demo Mode works without model weights via `.\scripts\start.ps1 -NoAi`.)*

### Option A — Automated Windows Setup & Start (Recommended)

```powershell
# 1. Create isolated .venv, install dependencies, create .env (if absent), and build frontend/dist
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1

# 2. (Optional) Edit .env to set a strong ADMIN_PASSWORD and CAMERA_ID (usually 0 for built-in webcam)

# 3. Launch Sentinel AI (unified single-command launcher on http://127.0.0.1:5000)
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1

# Or start without camera/AI hardware (ideal for Demo Mode):
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -NoAi
```

### Option B — Manual Step-by-Step Setup

```powershell
# 1. Python isolated virtual environment
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 2. Local environment configuration (never commit .env)
if (!(Test-Path .env)) { Copy-Item .env.example .env }

# 3. Build frontend production bundle
Push-Location frontend
npm.cmd ci
npm.cmd run build
Pop-Location

# 4. Launch unified backend + AI engine + React console
.\.venv\Scripts\python.exe run.py
```

Open **`http://127.0.0.1:5000`** in Chromium, Edge, Firefox, or Safari/WebKit.

### First-Time Administrator Sign-In
- If `ADMIN_PASSWORD` is left blank in `.env`, Sentinel AI generates a strong temporary password for that session and prints it to the local terminal (`Username: Admin`).
- For persistent local logins, set a strong 8+ character `ADMIN_PASSWORD` (or Werkzeug `scrypt:` `ADMIN_PASSWORD_HASH`) and a 32+ character `SECRET_KEY` in `.env`. Sentinel AI refuses to start if known weak/placeholder passwords or secrets are configured.
- SQLite (`data/surveillance.db`) and all Phase 4/5 tables/indexes initialize automatically on first startup.

---

## Configuration Essentials

See [`.env.example`](.env.example) for the complete list. Key settings:

| Variable | Default | Purpose |
| --- | --- | --- |
| `ADMIN_ID` / `ADMIN_PASSWORD` | `Admin` / *(auto-generated)* | Primary administrator credentials |
| `SECRET_KEY` | *(auto-generated in `data/.secret_key`)* | Session cookie signing & stream token derivation |
| `CREDENTIALS_ENCRYPTION_KEY` | *(auto-generated in `data/.credentials.key`)* | Dedicated Fernet key for RTSP credentials at rest |
| `FLASK_HOST` / `FLASK_PORT` | `127.0.0.1` / `5000` | Loopback-only binding by default (`ALLOW_NON_LOCAL_BIND=false`) |
| `CAMERA_ID` / `CAMERA_NAME` | `1` / `CAM-01 Main Entrance` | Default initial webcam index (`0` for most built-in laptop webcams) |
| `AI_IMGSZ` | `640` | YOLO inference size (`416` is ~1.8x faster on CPU for multi-camera setups) |
| `FOOTAGE_RETENTION_DAYS` / `MAX_FOOTAGE_DISK_GB` | `7` / `10.0` | Automatic clip retention & disk quota enforcement |
| `BIOMETRICS_ENABLED` | `false` | Keeps facial recognition locked off by default |

### Unified `run.py` vs Legacy Two-Process Mode
- **Always prefer `python run.py`** (or `.\scripts\start.ps1`). It runs the Flask/Waitress server, `CameraManager`, `ModelManager`, `RetentionScheduler`, and `EventBus` in one coordinated process with instant camera/zone hot-reload and deterministic `Ctrl+C` shutdown.
- **Legacy two-process mode (`app.py` + `ai_engine.py`)** is preserved only for backward compatibility and has known limitations: privacy-mask/zone updates propagate on a 3-second polling interval, newly added/deleted cameras require restarting `ai_engine.py`, and streams traverse a loopback HTTP proxy on `:8080`.

---

## Camera Setup, Roles, Zones, Notifications & Demo Mode

- **USB Webcam & Authorized RTSP Cameras:** Add/edit/test cameras directly in **Cameras** (`http://127.0.0.1:5000/cameras`). RTSP/RTSPS URLs are validated against SSRF targets (blocking `file://`, `http://`, loopback, link-local/metadata, CGNAT, multicast, and reserved IPs), encrypted at rest with Fernet, and redacted from all UI, API, and audit outputs.
- **User Roles & Permissions:** Manage accounts in **Users & RBAC** (`/users`):
  - **Administrator (`admin`):** Full configuration, cameras, zones, notifications, retention, audit logs, and user management.
  - **Security Operator (`operator`):** Live monitoring, camera activation/deactivation, alert acknowledgement/resolution, notes, and exports.
  - **Viewer (`viewer`):** Read-only access strictly scoped to explicitly assigned `allowed_cameras`.
- **Privacy Masks & Zones:** Configure normalized polygons in **Zones & masks** (`/zones`). Privacy masks obscure pixels immediately after capture before any stream, clip, snapshot, AI frame, or notification sees them.
- **Notifications:** Configure in **Settings** (`/settings`). External channels (`SMTP`, `Telegram`, `ntfy`) remain disabled until explicitly enabled and tested; alert snapshot attachment to email is disabled by default.
- **Demo Mode:** Open **Demo mode** (`/demo`) to showcase live synthetic camera feeds, simulated detection alerts, sample MP4 playback, 7-day simulated analytics, and read-only role perspective previews without any camera hardware.

---

## Performance Tuning

Measured on a 12-thread CPU laptop (`yolov8s.pt`, PyTorch CPU):
- `AI_IMGSZ=640` (default): `~94 ms` (`10.6 FPS`) — best recall for small objects.
- `AI_IMGSZ=416`: `~52 ms` (`19.2 FPS`, **1.81x faster**) — recommended in `.env` when running 2–4 simultaneous cameras on CPU.
- `VideoRecorder` stores pre-event frames as compressed JPEG Q80 bytes (`~25x–130x` lower RAM than uncompressed BGR frames).

---

## Testing Commands

```powershell
# Backend tests + coverage (strict >= 80.0% unrounded target)
.\.venv\Scripts\pytest.exe --cov=config --cov=database --cov=app --cov=sentinel --cov-report=term-missing -q

# Python lint, SAST, and CVE audit
.\.venv\Scripts\ruff.exe check config.py database.py app.py sentinel tests
.\.venv\Scripts\bandit.exe -q -r config.py database.py app.py sentinel
.\.venv\Scripts\pip-audit.exe --local

# Frontend lint, unit/a11y tests, typecheck, build, and dependency audit
Push-Location frontend
npm.cmd run lint
npm.cmd test
npm.cmd run build
npm.cmd audit
Pop-Location
```

---

## Security Limitations & Further Documentation

- **Localhost / Trusted-LAN Scope:** Sentinel AI is designed for localhost (`127.0.0.1`) or trusted-LAN use behind a properly configured TLS reverse proxy. Non-loopback bindings (`ALLOW_NON_LOCAL_BIND=true`) require HTTPS (`SESSION_COOKIE_SECURE=true`) unless `ALLOW_INSECURE_NON_LOCAL_HTTP=true` is explicitly set. Do **not** expose raw HTTP to the public internet.
- **Host Compromise Boundary:** Encryption at rest protects RTSP credentials in SQLite files and offline backups, but cannot protect credentials against an attacker with full code execution on the running host.
- **Upstream Advisory Disclosure:** `pillow 13.0.0` carries `CVE-2026-137940` (`ImageMath` mode-`I` TIFF; upgrade when `13.1.0` is published on PyPI). Sentinel AI never imports `PIL.ImageMath` and rejects TIFF uploads.
- **AI Model & Third-Party Licensing:** Sentinel AI (`Copyright (C) 2026 Aryan Singh`) is released under the **GNU Affero General Public License v3.0 (AGPL-3.0)** — see [`LICENSE`](LICENSE) — in alignment with `ultralytics` and `yolov8s.pt` (including historical commit `c5c3513`). See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for verified upstream licenses and verbatim attribution notices (including SIL OFL-1.1 for IBM Plex and ISC for Lucide).

### Detailed Documentation
- [License (GNU AGPL-3.0)](LICENSE)
- [Third-Party Licenses & Attribution Notices](THIRD_PARTY_NOTICES.md)
- [System Architecture, API & Database Schema](docs/ARCHITECTURE.md)
- [Security Architecture, Encryption Keys, Backups, Privacy & Licensing](docs/SECURITY_AND_PRIVACY.md)
- [Hardware Testing Checklist, Demo Guide, Troubleshooting & Roadmap](docs/OPERATIONS_AND_DEMO.md)
- [Modernization Roadmap & Checkpoint Log](docs/ROADMAP.md)
