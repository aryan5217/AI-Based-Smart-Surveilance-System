# AI-Based Smart Surveillance

AI-powered local surveillance dashboard with object detection, face registration, alerts, footage indexing, and a live MJPEG camera stream.

## Features

- YOLOv8 object detection for people and common threat objects
- Face registration with access levels: authorized, watchlist, suspicious, banned, criminal
- Local Flask dashboard for alerts, analytics, footage, and face management
- Optional email alerts through local `.env` configuration
- Local SQLite database created automatically on first run
- Runtime folders are ignored by Git to protect private photos, videos, and logs

## Project Structure

```text
.
├── ai_engine.py         # AI camera engine and live stream server
├── app.py               # Flask dashboard/API server
├── config.py            # Environment-driven configuration
├── database.py          # SQLite database layer
├── requirements.txt     # Python dependencies
├── static/
│   └── index.html       # Dashboard UI
├── .env.example         # Safe example config
└── .gitignore           # Keeps private runtime data out of Git
```

Created automatically at runtime and intentionally not committed:

```text
data/
├── surveillance.db
├── footage/
└── known_faces/
```

## Setup

Use Python 3.11 if possible.

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

Optional local config:

```powershell
copy .env.example .env
```

Then edit `.env` for your machine. Keep `.env` private.

## Run

Terminal 1:

```powershell
python app.py
```

The backend prints the dashboard URL and login details. If no `ADMIN_PASSWORD` is set in `.env`, it generates a temporary password for that run.

Terminal 2:

```powershell
python ai_engine.py
```

Open:

- Dashboard: `http://127.0.0.1:5000`
- Live feed: `http://127.0.0.1:8080`

## Configuration

Most settings can be changed in `.env` without editing code:

```env
ADMIN_ID=Admin
ADMIN_PASSWORD=change-this-before-use
CAMERA_ID=1
CAMERA_NAME=CAM-01 Main Entrance
EMAIL_ENABLED=false
```

Email alerts stay disabled by default. To enable them, set `EMAIL_ENABLED=true` and provide local email credentials in `.env`.

## GitHub Safety

Do not commit:

- `.env`
- `data/`
- `data/known_faces/`
- `data/surveillance.db`
- recorded footage
- Python cache folders

These are already covered by `.gitignore`.

## Notes

- `yolov8s.pt` is about 22 MB. It is safe from a personal-data perspective, but you can also omit it and let Ultralytics download the model on first run.
- Keep the default server hosts as `127.0.0.1` unless you intentionally want access from another device on your network.
- If the camera does not open, try changing `CAMERA_ID` in `.env` to `0`, `1`, or `2`.
