# Sentinel AI — Operations, Hardware Testing & College Demo Guide

## 1. Hardware-Free College Demonstration Guide

Sentinel AI includes an **Isolated Demonstration Mode** (`/demo`) designed for live classroom, capstone, and viva presentations without needing physical cameras, internet access, or paid services:

1. Start Sentinel AI in lightweight dashboard mode (no webcam required):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -NoAi
   ```
2. Open `http://127.0.0.1:5000` and sign in with your local Administrator account.
3. Navigate to **Demo mode** in the left sidebar.
4. Present key capabilities live:
   - **Clearly Labeled Synthetic Feeds:** Both `DEMO-01 Campus Lobby (Simulated)` and `DEMO-02 Parking Courtyard (Simulated)` render live OpenCV MJPEG frames permanently watermarked `SIMULATED DEMO FEED - NOT REAL AI DETECTION`. Use **Pause simulated feeds** anytime.
   - **Simulated Detection Events:** Click **Simulate detection** to generate a clearly labeled synthetic alert and watch the simulated queue & 7-day summary update.
   - **Role Perspective Preview:** Toggle **Administrator / Operator / Viewer** to demonstrate how role-based scoping narrows visible cameras and hides write actions. *(This switcher is a read-only preview and never modifies your real authenticated session privileges.)*
   - **Sample Recording Playback:** Play the synthetic MP4 clip from the isolated demo storage.
   - **Clean Reset:** Click **Reset demo data** between presentations to restore deterministic sample records.
5. **Isolation Guarantee:** Demo data lives exclusively in `data/demo/demo_sentinel.db` and never touches production SQLite tables, real cameras, biometric registries, or external notification channels.

---

## 2. Supported Runtime Versions & Model Weights

| Runtime / Asset | Supported Version | Notes |
| --- | --- | --- |
| Python | **3.11 – 3.13** (`>= 3.11`) | Isolated `.venv` created by `scripts/setup.ps1`; global site-packages untouched |
| Node.js / npm | **20+ LTS** | Required for Vite 6 frontend production builds (`frontend/dist/`) |
| YOLOv8s Weights | `yolov8s.pt` (official COCO) | Not tracked in Git `HEAD`; download locally via `YOLO('yolov8s.pt')` and optionally pin `YOLO_MODEL_SHA256=1f47a78bf100391c2a140b7ac73a1caae18c32779be7d310658112f7ac9aa78a` |

---

## 3. Manual Physical Hardware Testing Checklist (Windows PC)

### A. Built-In / USB Webcam (Typical Index `0`)
1. Set `CAMERA_ID=0` in `.env` (try `0`, `1`, or `2` if multiple webcams exist).
2. Launch with `powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1`.
3. Sign in at `http://127.0.0.1:5000` and open **Live monitoring** (`/live`). Confirm smooth live preview and capture FPS vs AI inference FPS on **System health** (`/health`).
4. Open **Zones & masks** (`/zones`), select your webcam, click **Preset: Privacy mask** -> **Save zone**, and verify the masked region turns opaque charcoal immediately in **Live monitoring**.
5. Walk in front of the camera to trigger a `person` detection alert, then inspect the alert under **Alerts** (`/alerts`) to confirm the masked snapshot and operator triage workflow (`Acknowledge` -> `Add note` -> `Resolve`).
6. Open **Cameras** (`/cameras`), click **Deactivate** (confirm live stream stops cleanly) -> **Activate** (confirm automatic reconnection).
7. Press `Ctrl+C` in PowerShell and verify clean shutdown (`Sentinel AI shutdown complete.`) with zero orphaned Python processes.

### B. Authorized LAN RTSP / RTSPS IP Camera (Manual Verification Required)
1. Ensure your IP camera is on the same trusted LAN and RTSP is enabled (note: loopback `127.0.0.1`, link-local `169.254.x.x`, and cloud metadata IPs are intentionally blocked by SSRF protections).
2. Open **Cameras -> Add camera**, choose **Network RTSP / RTSPS**, and enter `rtsp://<user>:<pass>@<lan-ip>:554/<path>`.
3. Click **Test connection** and confirm resolution and latency appear without echoing credentials.
4. Save the camera and verify:
   - The Cameras table displays the redacted URL (`rtsp://<lan-ip>:554/<path>`) with credentials stripped.
   - `data/.credentials.key` exists outside SQLite and `cameras.source_raw` stores an `enc:v1:` ciphertext.
5. Verify live stream playback, privacy masking, recording playback under **Recordings** (`/recordings`), and graceful shutdown via `Ctrl+C`.

---

## 4. Troubleshooting

| Symptom | Likely Cause | Fix |
| --- | --- | --- |
| Startup refuses with `ADMIN_PASSWORD is weak or uses a placeholder` | Default/weak password in `.env` | Set an 8+ character unique `ADMIN_PASSWORD` in `.env` (or leave blank for a temporary generated password). |
| Webcam shows `offline` / `reconnecting` | Wrong `CAMERA_ID` or another app holds webcam | Close Zoom/Teams/Camera app; try `CAMERA_ID=0` in `.env` or edit index in **Cameras**. |
| RTSP camera shows `Stored credentials cannot be decrypted` | Missing or mismatched `CREDENTIALS_ENCRYPTION_KEY` / `.credentials.key` | Restore the original key file or re-enter the RTSP URL in **Cameras -> Configure**. |
| `frontend/dist/index.html not found` warning | Frontend not built yet | Run `Push-Location frontend; npm.cmd ci; npm.cmd run build; Pop-Location` or `.\scripts\setup.ps1`. |
| High CPU usage with multiple cameras | `AI_IMGSZ=640` on CPU-only host | Set `AI_IMGSZ=416` and `AI_TARGET_FPS=3` in `.env` to cut inference latency nearly in half. |
| PowerShell blocks `.ps1` execution | Default Windows `Restricted` ExecutionPolicy | Invoke scripts with `powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1`. |
| Legacy two-process mode (`app.py` + `ai_engine.py`) delays zone edits | Two-process polling sync runs every 3s | Switch to the unified single-command launcher `python run.py` (`.\scripts\start.ps1`). |

---

## 5. Known Issues, Privacy Hygiene & Future Roadmap

### Current Known Limitations
- **Upstream Pillow Advisory (`CVE-2026-137940`):** `pillow 13.0.0` is the latest PyPI release as of verification (`13.1.0` not yet published). Sentinel AI never imports `PIL.ImageMath` and rejects TIFF uploads; upgrade Pillow as soon as `13.1.0` ships.
- **Local/LAN Deployment Scope:** Intended for localhost or reverse-proxied trusted LAN deployments, not direct unencrypted public internet exposure.
- **Physical RTSP Camera Testing:** Verified with local USB webcam hardware and automated RTSP integration suites; physical LAN RTSP camera testing remains manual per Section 3B above.

### Optional: Using a GitHub Noreply Email for Future Commits (No History Rewrite)
If you want future local commits in this repository to avoid exposing a personal email address without rewriting existing Git history:

```powershell
# Replace <USER_ID> and <USERNAME> with your GitHub account's noreply email
# (Find it in GitHub -> Settings -> Emails -> "Keep my email addresses private")
git config user.email "<USER_ID>+<USERNAME>@users.noreply.github.com"

# Verify the repository-local setting
git config --local user.email
```

### Recommended Future Enhancements
1. **ONNX Runtime / OpenVINO Acceleration:** Export `yolov8s` to ONNX/OpenVINO for 2x–3x faster CPU inference on Intel/AMD laptops.
2. **GPU (CUDA / DirectML) Auto-Selection:** Automatic hardware acceleration when compatible GPUs are installed.
3. **Hardware-Backed Secret Storage:** Windows DPAPI / OS Keyring integration for `CREDENTIALS_ENCRYPTION_KEY` and `SECRET_KEY`.
4. **Automated CI Pipeline:** Add GitHub Actions workflow running `pytest`, `ruff`, `bandit`, `eslint`, `vitest`, `vite build`, and Playwright on every PR.
5. **Apache-2.0 / MIT Object Detector Option:** Optional non-AGPL detection weights (e.g., RT-DETR Apache-2.0 or ONNX community models) for permissive commercial redistribution.
