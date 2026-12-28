"""System health telemetry collector and SQLite engine heartbeat reporter."""

from __future__ import annotations

from datetime import datetime
import json
import logging
import os
import threading
from typing import Any

try:
    import psutil
except ImportError:
    psutil = None

import config
import database as db
from sentinel.events import EventBus, event_bus as default_event_bus
from sentinel.storage import get_storage_usage

logger = logging.getLogger("sentinel.health")


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def collect_system_health(
    camera_manager: Any = None,
    model_manager: Any = None,
    notifier: Any = None,
) -> dict[str, Any]:
    """Collect real CPU, RAM, disk, camera connectivity, model, and heartbeat telemetry."""
    cpu_pct = 0.0
    ram_total_gb = 0.0
    ram_used_gb = 0.0
    ram_used_pct = 0.0
    if psutil is not None:
        try:
            cpu_pct = round(float(psutil.cpu_percent(interval=None)), 1)
            mem = psutil.virtual_memory()
            ram_total_gb = round(mem.total / (1024**3), 2)
            ram_used_gb = round(mem.used / (1024**3), 2)
            ram_used_pct = round(float(mem.percent), 1)
        except Exception as exc:
            logger.debug("psutil metrics error: %s", exc)

    storage = get_storage_usage()

    # Heartbeat check
    heartbeats = db.get_heartbeats()
    engine_hb = next((h for h in heartbeats if h.get("component") == "ai_engine"), None)
    stale_sec = int(getattr(config, "ENGINE_HEARTBEAT_STALE_SEC", 20))
    engine_status = "offline"
    engine_fps = 0.0
    engine_ai_fps = 0.0
    models_info: dict[str, Any] = {}
    last_heartbeat = None

    if engine_hb is not None:
        last_heartbeat = engine_hb.get("updated_at")
        dt = _parse_ts(last_heartbeat)
        age = (datetime.now() - dt).total_seconds() if dt else stale_sec + 1
        engine_status = (
            engine_hb.get("status", "online") if age <= stale_sec else "stale"
        )
        engine_fps = round(float(engine_hb.get("fps") or 0.0), 1)
        engine_ai_fps = round(float(engine_hb.get("ai_fps") or 0.0), 2)
        raw_models = engine_hb.get("models_json")
        if raw_models:
            try:
                models_info = json.loads(raw_models)
            except (TypeError, ValueError):
                models_info = {}

    if model_manager is not None:
        models_info = model_manager.get_capabilities()
        if engine_status == "offline" and models_info.get("status") == "ready":
            engine_status = "online"

    cameras = (
        camera_manager.camera_statuses()
        if camera_manager is not None
        else db.get_cameras()
    )
    online_cams = sum(1 for c in cameras if c.get("status") == "online")
    enabled_cams = sum(1 for c in cameras if bool(c.get("enabled", True)))

    return {
        "status": "ok",
        "app_name": config.APP_NAME,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cpu_percent": cpu_pct,
        "ram_total_gb": ram_total_gb,
        "ram_used_gb": ram_used_gb,
        "ram_used_pct": ram_used_pct,
        "storage": storage,
        "engine": {
            "status": engine_status,
            "last_heartbeat": last_heartbeat,
            "fps": engine_fps,
            "ai_fps": engine_ai_fps,
        },
        "cameras": {
            "total": len(cameras),
            "enabled": enabled_cams,
            "online": online_cams,
            "items": cameras,
        },
        "models": models_info,
        "notifications": notifier.stats() if notifier is not None else {},
        "database_ready": os.path.exists(config.DB_PATH),
        "biometrics_enabled": bool(config.BIOMETRICS_ENABLED),
    }


class HeartbeatReporter:
    """Periodically writes engine liveness & model metadata to SQLite and SSE."""

    def __init__(
        self,
        camera_manager: Any,
        model_manager: Any,
        notifier: Any = None,
        bus: EventBus = default_event_bus,
        interval_sec: int | None = None,
        enable_ai: bool = True,
    ) -> None:
        del notifier  # Reserved for backward-compatible signature
        self._camera_manager = camera_manager
        self._model_manager = model_manager
        self._bus = bus
        self._enable_ai = bool(enable_ai)
        self._interval = max(
            1, int(interval_sec or getattr(config, "ENGINE_HEARTBEAT_INTERVAL_SEC", 5))
        )
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _active_status(self) -> str:
        return "online" if self._enable_ai else "disabled"

    def beat_once(self, status: str | None = None) -> None:
        resolved_status = status if status is not None else self._active_status()
        cams = self._camera_manager.camera_statuses() if self._camera_manager else []
        total_fps = round(sum(float(c.get("fps") or 0.0) for c in cams), 1)
        avg_ai_fps = (
            round(sum(float(c.get("ai_fps") or 0.0) for c in cams) / len(cams), 2)
            if cams
            else 0.0
        )
        models_info = self._model_manager.get_capabilities() if self._model_manager else {}
        try:
            db.upsert_heartbeat(
                component="ai_engine",
                status=resolved_status,
                pid=os.getpid(),
                fps=total_fps,
                ai_fps=avg_ai_fps,
                models_json=json.dumps(models_info),
            )
        except Exception as exc:
            logger.warning("Failed to record engine heartbeat: %s", exc)
        self._bus.publish(
            "health",
            {
                "engine_status": resolved_status,
                "fps": total_fps,
                "ai_fps": avg_ai_fps,
                "cameras_online": sum(1 for c in cams if c.get("status") == "online"),
            },
        )

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.beat_once(self._active_status())
        self._thread = threading.Thread(
            target=self._loop, name="sentinel-heartbeat", daemon=True
        )
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop_event.wait(self._interval):
            if self._stop_event.is_set():
                break
            self.beat_once(self._active_status())

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self.beat_once("offline")
