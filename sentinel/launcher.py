"""Unified single-command Sentinel AI launcher with deterministic graceful shutdown."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading

import app as app_module
import config
import database as db
from sentinel.camera import CameraManager
from sentinel.detector import FaceRegistry, ModelManager
from sentinel.events import event_bus
from sentinel.health import HeartbeatReporter
from sentinel.notifier import NotificationWorker
from sentinel.storage import RetentionScheduler

logger = logging.getLogger("sentinel.launcher")


class SentinelRuntime:
    """Coordinates backend HTTP server, AI engine, recording retention, and clean shutdown."""

    def __init__(self, enable_ai: bool = True) -> None:
        self.enable_ai = enable_ai
        self.model_manager = ModelManager()
        self.face_registry = FaceRegistry()
        self.notifier = NotificationWorker()
        self.camera_manager = CameraManager(
            model_manager=self.model_manager,
            face_registry=self.face_registry,
            notifier=self.notifier,
            bus=event_bus,
        )
        self.retention = RetentionScheduler(
            get_active_files=self.camera_manager.active_recording_paths
        )
        self.heartbeat = HeartbeatReporter(
            camera_manager=self.camera_manager,
            model_manager=self.model_manager,
            bus=event_bus,
            enable_ai=self.enable_ai,
        )
        self._stop_event = threading.Event()
        self._shutdown_lock = threading.Lock()
        self._shutdown_done = False
        self._server = None
        self.flask_app = None

    def start_background_services(self) -> None:
        self._stop_event.clear()
        with self._shutdown_lock:
            self._shutdown_done = False
        try:
            config.validate_security_config()
            db.init_db()
            event_bus.reopen()
            # Prime CPU percent & video codec probe once at startup
            try:
                import psutil

                psutil.cpu_percent(interval=None)
            except Exception as exc:
                logger.debug("psutil cpu_percent warm-up skipped: %s", exc)
            from sentinel.recorder import probe_recording_codec

            probe_recording_codec()
            self.notifier.start()
            if self.enable_ai:
                self.model_manager.load()
                self.face_registry.reload()
                self.camera_manager.start_all()
            else:
                self.camera_manager.initialize()
            self.retention.start()
            self.heartbeat.start()

            self.flask_app = app_module.create_app(
                camera_manager=self.camera_manager,
                model_manager=self.model_manager,
                notifier=self.notifier,
                face_registry=self.face_registry,
            )
        except Exception:
            self.shutdown()
            raise

    def shutdown(self) -> None:
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
            self._stop_event.set()
        logger.info("Shutting down Sentinel AI runtime cleanly...")
        event_bus.close_all()
        if self._server is not None:
            try:
                self._server.close()
            except Exception as exc:
                logger.debug("Server close note: %s", exc)
        self.camera_manager.stop_all()
        self.retention.stop()
        self.heartbeat.stop()
        self.notifier.stop()
        logger.info("Sentinel AI shutdown complete.")

    def run(self) -> None:
        self.start_background_services()

        def _handle_signal(_signum, _frame) -> None:
            # Signal handlers must remain lock-free and I/O-free; wake main thread only.
            self._stop_event.set()

        for sig in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
            if sig is not None:
                try:
                    signal.signal(sig, _handle_signal)
                except ValueError:
                    pass

        print("=" * 60)
        print(f"  {config.APP_NAME.upper()} — UNIFIED LAUNCHER")
        print(f"  Dashboard  : {config.DASHBOARD_PUBLIC_URL}")
        print(f"  Admin ID   : {config.ADMIN_ID}")
        if config.AUTH_REQUIRED and config.ADMIN_PASSWORD_IS_GENERATED:
            print(f"  Admin PW   : {config.ADMIN_PASSWORD}  (temporary; set in .env)")
        print(f"  AI Engine  : {'ENABLED' if self.enable_ai else 'DISABLED (--no-ai)'}")
        print(f"  Biometrics : {'ENABLED' if config.BIOMETRICS_ENABLED else 'DISABLED (default)'}")
        print("  Press Ctrl+C for graceful shutdown")
        print("=" * 60)

        try:
            from waitress.server import create_server

            waitress_threads = max(
                24,
                int(config.MAX_CONCURRENT_STREAMS)
                + int(getattr(config, "MAX_CONCURRENT_SSE", 16))
                + 10,
            )
            self._server = create_server(
                self.flask_app,
                host=config.FLASK_HOST,
                port=config.FLASK_PORT,
                threads=waitress_threads,
            )
            server_thread = threading.Thread(
                target=self._server.run,
                name="sentinel-http",
                daemon=True,
            )
            server_thread.start()
            while server_thread.is_alive() and not self._stop_event.wait(0.5):
                pass
        except KeyboardInterrupt:
            self._stop_event.set()
        finally:
            self.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sentinel AI unified surveillance launcher")
    parser.add_argument(
        "--no-ai",
        action="store_true",
        help="Start dashboard/API without launching camera capture or YOLO models",
    )
    args = parser.parse_args(argv)
    runtime = SentinelRuntime(enable_ai=not args.no_ai)
    runtime.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
