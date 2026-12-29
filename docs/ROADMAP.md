# Sentinel AI — Modernization Roadmap & Acceptance Criteria

**Branch:** `modernize/sentinel-ai`  
**Rollback Anchor:** Git tag `baseline-pre-modernization` (commit `c5c3513`)

## Rollback Strategy
1. No commits are pushed to `origin` without explicit user approval.
2. All changes live exclusively on `modernize/sentinel-ai`.
3. To revert cleanly to the original pre-modernization state:
   ```powershell
   git checkout main
   git reset --hard baseline-pre-modernization
   ```
4. Runtime data (`data/`, `.env`, `.backups/`) is excluded from Git via `.gitignore`.

---

## Phase-by-Phase Acceptance Criteria

### Phase 0 — Baseline & Environment (COMPLETED)
- [x] Audited full repository and saved `audit_report.md`.
- [x] Verified clean Git working tree, created tag `baseline-pre-modernization` and branch `modernize/sentinel-ai`.
- [x] Verified local runtime data absence (`.env`, `data/` not present) and added `.backups/`, `*.db-wal`, `*.db-shm`, `*.pt`, `*.onnx`, `*.pkl` to `.gitignore`.
- [x] Verified Python (`3.13.17`, global untouched), Node (`v26.14.0`), Playwright (`1.66.1`), Astryx (`0.7.36`), Firebase CLI, and ECC agents/skills.
- [x] Created isolated `.venv`, cleaned `requirements.txt` (removed unused `easyocr` & `requests`), added `pyproject.toml`.
- [x] Established pytest suite and documented this roadmap & acceptance criteria.

### Phase 1 — Security & Data Integrity (COMPLETED)
- [x] Authentication & server-side revocable SQLite sessions (`sessions` table with SHA-256 hashed SIDs, expiry, rotation, `HttpOnly`, `SameSite=Lax`, conditional `Secure` + HSTS).
- [x] Login rate limiting (`429` + `Retry-After`) and constant-time scrypt credential verification (`verify_admin_credentials`).
- [x] Placeholder `SECRET_KEY` / `ADMIN_PASSWORD` rejected at startup; auto-generated local secret persisted to `data/.secret_key` for multi-process stream auth consistency.
- [x] Strict CORS allowlist (no wildcard reflection), `Origin` verification, and per-session `X-CSRF-Token` enforcement on all mutating endpoints.
- [x] Unauthenticated `POST /api/alert` disabled by default (requires `ENGINE_API_TOKEN` + strict schema validation).
- [x] Live stream on `:8080` requires `X-Stream-Token` header, validates camera allowlist (`404` on unknown), sets full security headers, and is proxied through authenticated `/api/stream/<cam_name>` with leak-free `call_on_close` semaphore cleanup.
- [x] Stored XSS eliminated in `static/index.html`, Reflected XSS eliminated on `/footage/<filename>`, auto-escaped template in `ai_engine.py`, CSP & security headers + `Cache-Control: no-store`.
- [x] Fail-open biometric enrollment completely removed (`BIOMETRICS_ENABLED=false` default, `FACE_INCLUDE_LOOSE_FILES=False`, DB errors fail closed, highest-risk priority ordering, invalid `access_level` returns `400`, Pillow image validation + EXIF strip + UUID filenames).
- [x] Canonical `realpath` + `commonpath` + non-symlink containment across footage/face read & delete, chunked 64 KB HTTP `Range` streaming, `MAX_CONTENT_LENGTH`, and sanitized API responses (no raw server paths).
- [x] SMTP `starttls(context=ssl.create_default_context())` + timeout + CRLF stripping.
- [x] `db_connection()` context manager across all SQLite operations, protected CRITICAL/HIGH alert eviction, bounded `audit_log` + rotating file audit logger.
- [x] Branding standardized to **Sentinel AI**; unused ALPR endpoints (`/api/plates`, `PLATES_LOG`, `easyocr`) removed.
- [x] Verification gates: 37/37 pytest passing (80% combined coverage on `config`/`database`/`app`), `ruff` 0 errors, `bandit` 0 issues, ECC `security-reviewer` & `python-reviewer` findings remediated.

### Phase 2 — Backend & AI Engine Modernization (COMPLETED)
- [x] Modularized `ai_engine.py` into `sentinel/` package (`events.py`, `storage.py`, `notifier.py`, `recorder.py`, `detector.py`, `camera.py`, `health.py`, `launcher.py`) plus single-command `run.py` launcher with deterministic graceful shutdown.
- [x] Verified Pillow `CVE-2026-137940` via `pip-audit` & authoritative advisory (affects `< 13.1.0` `ImageMath` on mode-`I` TIFF; `13.1.0` not yet published on PyPI; Sentinel AI never imports `ImageMath` and rejects TIFFs); installed and verified `ultralytics`, `torch`, `torchvision`, `psutil` inside `.venv` with 0 new CVEs.
- [x] Real backend-controlled camera activation/deactivation API (`/api/cameras`, `PATCH /api/cameras/<name>/state`), live connection monitoring, RTSP credential redaction, and exponential-backoff auto-reconnection.
- [x] Recording integrity: startup-cached codec probe with negative-TTL, dynamic measured FPS, non-blocking lock-free writer release/indexing, graceful shutdown, configurable disk quota & retention janitor (`POST /api/storage/retention/run` + `RetentionScheduler` with active-recording protection).
- [x] Real-time Server-Sent Events (`/api/events` SSE) and active video streams (`/api/stream/<cam>`, `/footage/stream/<id>`) with continuous session revocation verification on logout.
- [x] Event snapshots (`/api/alerts/<id>/snapshot`), alert-to-clip linking, search/filter/pagination APIs (`/api/alerts`, `/api/footage`), engine heartbeat & system health telemetry (`/api/system/health`), bounded notification queue with optional free-tier ntfy/Telegram HTTPS connectors, and fail-closed biometric registry invalidation.
- [x] Verified actual `yolov8s.pt` capabilities (80 COCO classes; `person`, vehicles, `knife`/`scissors`/`baseball bat` supported; firearms/fire explicitly reported `false` without custom `weapons.pt`) and benchmarked CPU inference (`~457 ms`, `2.2 FPS` at `imgsz=640`).
- [x] Verification gates: 56/56 pytest passing, `ruff` 0 errors, `bandit` 0 issues, ECC `security-reviewer` & `python-reviewer` findings remediated; physical webcam test labeled pending manual hardware verification (no webcam present in sandbox/host).
- Note: RBAC (`admin`/`operator`/`viewer`), ROI & privacy zones, and Demo Mode remain scoped to Phase 4 (Feature Development) alongside the React console.

### Phase 3 — Complete Frontend Redesign (COMPLETED)
- [x] Established Sentinel AI matte-graphite Hallmark design system (`frontend/src/styles/tokens.css`, `app.css`) with OKLCH dark-first and light-mode parity, self-hosted `IBM Plex Sans` & `IBM Plex Mono`, monochrome `lucide-react` iconography, and zero `unsafe-inline` CSP.
- [x] Evaluated Astryx (`0.7.36`, declined mixing StyleX/Astryx layers with Hallmark CSS token system) and 21st MCP (free structural discovery for collapsible sidebar & data table pagination without external dependency bloat); applied restrained Hairline-style isometric SVG aperture mark (`HairlineMark.tsx`).
- [x] Migrated monolithic `static/index.html` into modular React 19 + Vite 6 + TypeScript (`frontend/`) with typed API client, CSRF injection, auth-epoch 401 handling, SSE reconnection & immediate stream/EventSource cleanup on logout/expiry/unmount.
- [x] Implemented all Phase 3 console screens backed strictly by live backend APIs: Login, Overview Dashboard, Live Camera Monitoring (1x1/2x2 + fullscreen modal with background stream pause), Camera Management, Alerts & Incidents (search/filters/pagination/snapshots/linked recordings), Recording Library & Playback (HTTP Range MP4 + MJPEG fallback + retention sweep), Analytics & Reporting (SVG charts + formula-safe CSV export + print stylesheet), System Health (separated Capture FPS vs AI FPS + verified model capabilities), Notification Center, and Settings & Biometrics Governance (disabled-by-default notice + security audit log).
- [x] Wired same-origin production serving in `app.py` (`frontend/dist/` + SPA routes + strict zero-`unsafe-inline` CSP) preserving single-command `python run.py` launcher.
- [x] Verification gates: Hallmark `sloplint --scope app` (`0 FAIL, 0 REFLEX, 0 WARN`), `tsc --noEmit`, `vite build`, `eslint` (0 errors), Vitest + RTL + `axe-core`, Playwright E2E across 320px–1920px (dark + light, 0 console/page/5xx/CSP errors, 0 browser `axe-core` WCAG 2.2 AA violations), ECC `react-reviewer` & `a11y-architect` findings remediated, and 58/58 backend pytest passing (80% combined coverage).

### Phase 4 — Advanced Feature Development (COMPLETED)
- [x] **RBAC & User Management:** Implemented 3 roles (`admin`, `operator`, `viewer`) with scrypt password hashing, user CRUD, activation/deactivation, explicit per-viewer `allowed_cameras` scope, fail-closed server-side authorization across all endpoints (including streams, snapshots, recordings, system health, notifications, and SSE), immediate session revocation on account/role/permission/password changes, and audit logging.
- [x] **Detection Regions & Privacy Masks:** Implemented camera-specific visual polygon editor (`roi`, `restricted`, `privacy_mask`) with normalized `[0.0, 1.0]` coordinates, keyboard vertex input & presets, and strict pre-stream/pre-recording/pre-AI/pre-snapshot privacy mask application (fail-closed on DB zone read error + prebuffer/AI cache flush on zone reload).
- [x] **Advanced Camera Management:** Extended camera CRUD for USB webcam (`0..15`) and RTSP/RTSPS sources with SSRF blocking, semaphore-bounded connection testing, per-camera detection categories, confidence thresholds, motion sensitivity, daytime & overnight wrap-around monitoring/recording schedules, reconnect delay, live `CameraManager` sync, and strict credential/query redaction.
- [x] **Advanced Alert Management:** Implemented `new` / `acknowledged` / `resolved` incident states, operator notes, resolution history timeline, bulk acknowledgement, camera/category/state filters, formula-safe CSV export, and explicit `AI detection` vs `Human reviewed` labeling.
- [x] **Notification Management:** Built secure UI & DB-backed configuration for in-app SSE, optional SMTP email, optional Telegram, and optional HTTPS ntfy adapters (external channels disabled by default, snapshot attachment off by default, SSRF-validated `ntfy_url`, redacted non-admin read view, delivery log, and safe test notifications).
- [x] **Isolated College Demonstration Mode:** Implemented completely isolated `DATA_DIR/demo/demo_sentinel.db`, synthetic OpenCV MJPEG feeds & sample MP4 clip stamped `SIMULATED DEMO FEED - NOT REAL AI DETECTION`, role perspective previews, simulated event trigger, pause/resume toggle, and resettable demo data with zero production DB/camera/notifier/biometric access.
- [x] **Verification Gates:** 70/70 backend pytest passing (>=80% combined backend coverage), `ruff` 0 errors, `bandit` 0 issues, `pip-audit` verified (only known carryover `pillow 13.0.0 CVE-2026-137940`), ESLint 0 errors, Vitest + `axe-core` passing, `vite build` clean, Hallmark `sloplint --scope app` (`0 FAIL, 0 REFLEX, 0 WARN`), Playwright E2E across 320px–1920px (dark + light, 0 console/page/5xx/CSP errors, 0 browser `axe-core` WCAG 2.2 AA violations), and all ECC `security-reviewer`, `python-reviewer`, `react-reviewer`, and `a11y-architect` CRITICAL/HIGH findings remediated.
- Note: Physical USB webcam & physical RTSP camera hardware tests remain pending manual hardware verification; `BIOMETRICS_ENABLED=false` remains locked off by default.

### Phase 5 — Testing, Security Hardening, Performance & Verification (COMPLETED)
- [x] **RTSP Credential Encryption at Rest (`sentinel/crypto.py`):** Implemented Fernet/MultiFernet (AES-128-CBC + HMAC-SHA256) encryption for stored RTSP/RTSPS connection strings using a dedicated key stored outside SQLite and Git (`CREDENTIALS_ENCRYPTION_KEY` / `CREDENTIALS_KEY_FILE`), atomic exclusive key creation (`O_CREAT | O_EXCL`), legacy plaintext migration, key rotation (`rotate_camera_credentials`), fail-closed decryption + offline camera visibility, and transactional `PATCH` preservation.
- [x] **ECC Production Audit & Remediations:** Executed full `security-reviewer`, `python-reviewer`, and `a11y-architect` Phase 5 audits and resolved all CRITICAL and HIGH findings: atomic `VideoRecorder.reset_for_privacy()` + per-frame `privacy_version` gating (closing mid-frame/prebuffer privacy-mask races), slash-in-userinfo redaction & CGNAT/reserved SSRF blocking, DNS validation moved outside SQLite `BEGIN IMMEDIATE`, O(1) in-memory session-revocation cache/epoch on streams, separated MJPEG & SSE semaphores, compressed JPEG prebuffer & notification snapshots (~25x–130x RAM reduction), decoupled alarm/network notification threads, direct indexed `/footage/<filename>` viewer RBAC (removing 500-clip cap), SQLite query indexes, React `ErrorBoundary`, infinite-skeleton fixes, RBAC UI parity, Demo Mode read-only preview disclosure, Zones non-retroactive privacy mask disclosure, focus restoration, and 320px reflow polish.
- [x] **Dependency Hygiene:** Added `cryptography` (`51.0.1`, 0 CVEs); upgraded dev-only `vitest@4.1.12` & `jsdom@31.3.0` resolving all 5 frontend advisories (`npm audit`: **0 vulnerabilities** across 365 packages); re-verified PyPI `pillow 13.0.0` (`CVE-2026-137940`, still latest on PyPI, `ImageMath` unused & TIFF rejected).
- [x] **Performance & Real Physical Hardware Verification:** Benchmarked `yolov8s.pt` (`imgsz=640`: `94.2 ms / 10.6 FPS`, `imgsz=416`: `52.0 ms / 19.2 FPS`, `imgsz=320`: `37.0 ms / 27.0 FPS`), SQLite queries (`2.37 ms` filtered alerts, `1.69 ms` direct footage RBAC), and compressed prebuffer (`237.3 MB` -> `1.83 MB` typical scene); verified real physical USB webcam (`Chicony USB2.0 Camera`, `640x480` @ `14.3 FPS`, live privacy masking, real MP4 recording, YOLO inference, reconnection, and graceful release). Physical LAN RTSP camera hardware verification remains manual (checklist provided).
- [x] **Final Verification Gates:** 76/76 backend pytest passing (**80%** combined backend coverage), `ruff` 0 errors, `bandit` 0 issues, ESLint 0 errors, Vitest 4 (`3/3` suites), `tsc && vite build` clean, Hallmark `sloplint --scope app` (`0 FAIL, 0 REFLEX, 0 WARN`), and cross-browser Playwright + `axe-core` WCAG 2.2 AA **100% passed across Chromium, Firefox, and WebKit** (`0` violations, `0` console/page/5xx errors, `0` 320px overflow).

### Phase 6 — Documentation, Cleanup & Release Preparation (COMPLETED)
- [x] Applied final non-breaking polish: `LoginPage` `Username` label, 250ms debounced search on `AlertsPage` & `RecordingsPage`, extracted `NotificationSettingsPanel.tsx` & `AlertInspectModal.tsx` bringing all React pages well under the 800-line ceiling, and added best-effort Windows NTFS owner-only ACL hardening (`restrict_file_permissions`).
- [x] Added safe, isolated Windows setup and startup scripts ([`scripts/setup.ps1`](../scripts/setup.ps1), [`scripts/start.ps1`](../scripts/start.ps1)) verified via PowerShell AST and preflight checks.
- [x] Rewrote [`README.md`](../README.md) with architecture diagram, verified AI capabilities, verified synthetic screenshots (`docs/screenshots/`), setup, RBAC, Demo Mode, privacy/security boundaries, and testing commands; added [`docs/ARCHITECTURE.md`](ARCHITECTURE.md), [`docs/SECURITY_AND_PRIVACY.md`](SECURITY_AND_PRIVACY.md), and [`docs/OPERATIONS_AND_DEMO.md`](OPERATIONS_AND_DEMO.md).
- [x] Audited Git tracked files, Git history, secrets, and dependency/AI model licenses (`ultralytics` / `yolov8s.pt` AGPL-3.0 disclosed); verified all final gates including actual unrounded backend coverage `>= 80.0%`.
