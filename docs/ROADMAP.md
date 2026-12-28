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

### Phase 2 — Backend & AI Engine Modernization (PENDING APPROVAL)
- [ ] Modularize `ai_engine.py` into `sentinel/` package (`camera.py`, `recorder.py`, `detector.py`, `notifier.py`, `health.py`, `stream.py`, `demo.py`).
- [ ] Real backend-controlled camera activation/deactivation API (`/api/cameras`, `PATCH /api/cameras/<id>/state`), live connection monitoring, and auto-reconnection.
- [ ] Recording integrity: dynamic FPS, cached codec probe, graceful shutdown, configurable disk quota & retention janitor.
- [ ] Real-time Server-Sent Events (`/api/events` SSE) replacing 4s polling.
- [ ] Event snapshots, alert-to-clip linking, search/filter/pagination APIs, RBAC (`admin`/`operator`/`viewer`), ROI & privacy zones, system health metrics (CPU/RAM/disk/FPS), optional Telegram/ntfy connectors, and clearly labeled Demo Mode.

### Phase 3 & 4 — React + Vite + TypeScript Redesign & Full Feature Console (PENDING APPROVAL)
- [ ] Establish Hallmark design system (matte graphite dark-first + optional light mode, WCAG 2.2 AA verified tokens, zero slop).
- [ ] Verify Astryx & 21st MCP compatibility inside the React + Vite + TypeScript app (`frontend/`).
- [ ] Build all feature modules (Dashboard, Live Monitoring multi-cam grid, Intelligent Detection, Alert Management, Recordings & Playback, Monitoring/Privacy Zones, Analytics & CSV/PDF Reports, User Management & Audit Logs, Notifications, System Health, Demo Mode).
- [ ] Apply Hairline illustrations sparingly where communication improves and run Unslop audit across all screens.

### Phase 5 — Testing & Verification (PENDING APPROVAL)
- [ ] Backend unit/integration coverage >= 80%, Playwright cross-browser & mobile E2E suite, dark/light theme checks, WCAG 2.2 AA axe/Chrome DevTools verification, security regression suite, production build verification.

### Phase 6 — Documentation & Delivery (PENDING APPROVAL)
- [ ] Complete `README.md` rewrite covering architecture, setup, env vars, camera/model config, security/privacy, troubleshooting, testing, and free deployment options + final delivery report.
