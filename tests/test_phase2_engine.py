"""Phase 2 unit & integration tests: recording, reconnect, retention, biometrics, YOLO, launcher."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest


@pytest.mark.unit
def test_video_recorder_lifecycle_dynamic_fps_and_graceful_close(reloaded_modules, monkeypatch):
    from sentinel.recorder import VideoRecorder, probe_recording_codec, reset_codec_cache

    reset_codec_cache()
    probed = probe_recording_codec()
    assert probed is not None

    rec = VideoRecorder(
        "CAM-01 Main Entrance",
        continuous=True,
        record_on_detection=True,
        segment_seconds=60,
    )
    frame_a = np.full((240, 320, 3), 80, dtype=np.uint8)
    frame_b = np.full((360, 480, 3), 120, dtype=np.uint8)  # Mismatched resolution

    rec.ensure_continuous(frame_a)
    assert rec.is_recording() is True
    active_path = rec.active_filepath()
    assert active_path is not None

    for i in range(10):
        rec.write(frame_a if i % 2 == 0 else frame_b)
        time.sleep(0.02)

    footage_id = rec.close()
    assert rec.is_recording() is False
    assert footage_id is not None and footage_id > 0
    assert os.path.isfile(active_path)
    assert os.path.getsize(active_path) > 0

    # Verify recorded video is readable and finalized cleanly
    cap = cv2.VideoCapture(active_path)
    assert cap.isOpened()
    ok, decoded = cap.read()
    cap.release()
    assert ok is True and decoded is not None

    # Verify recorder survives transient DB error on close without leaking stale metadata
    rec.ensure_continuous(frame_a)
    rec.write(frame_a)
    monkeypatch.setattr(
        reloaded_modules["db"],
        "index_footage",
        MagicMock(side_effect=sqlite3.OperationalError("database is locked")),
    )
    assert rec.close() is None
    assert rec.is_recording() is False
    assert rec.path is None


@pytest.mark.unit
def test_storage_retention_enforces_age_quota_and_protects_active_files(reloaded_modules):
    from sentinel.storage import get_storage_usage, run_retention_sweep

    db = reloaded_modules["db"]
    footage_dir: Path = reloaded_modules["paths"]["footage_dir"]
    snaps_dir: Path = reloaded_modules["paths"]["snapshots_dir"]
    footage_dir.mkdir(parents=True, exist_ok=True)
    snaps_dir.mkdir(parents=True, exist_ok=True)

    old_clip = footage_dir / "old_clip.mp4"
    mid_clip = footage_dir / "mid_clip.mp4"
    active_clip = footage_dir / "active_clip.mp4"
    old_snap = snaps_dir / "old_snap.jpg"

    old_clip.write_bytes(b"A" * 4096)
    mid_clip.write_bytes(b"B" * 4096)
    active_clip.write_bytes(b"C" * 4096)
    old_snap.write_bytes(b"S" * 1024)

    now = time.time()
    os.utime(old_clip, (now - 10 * 86400, now - 10 * 86400))
    os.utime(mid_clip, (now - 100, now - 100))
    os.utime(active_clip, (now - 20 * 86400, now - 20 * 86400))  # Old mtime, but ACTIVE
    os.utime(old_snap, (now - 20 * 86400, now - 20 * 86400))

    db.index_footage(
        "CAM-01", old_clip.name, "continuous", "2026-01-01 00:00:00", "2026-01-01 00:02:00", 4
    )
    db.index_footage(
        "CAM-01", mid_clip.name, "continuous", "2026-01-05 00:00:00", "2026-01-05 00:02:00", 4
    )
    db.index_footage(
        "CAM-01", active_clip.name, "continuous", "2026-01-06 00:00:00", "2026-01-06 00:02:00", 4
    )

    # Quota of 6 KB forces deletion of old_clip (expired) AND mid_clip (over quota),
    # while active_clip MUST be protected!
    result = run_retention_sweep(
        active_files=[str(active_clip)],
        retention_days=7,
        max_footage_bytes=6000,
        snapshot_retention_days=14,
    )
    assert result["deleted_footage"] == 2
    assert result["deleted_snapshots"] == 1
    assert not old_clip.exists()
    assert not mid_clip.exists()
    assert active_clip.exists()
    assert not old_snap.exists()

    usage = get_storage_usage()
    assert usage["footage_files"] == 1
    assert usage["disk_total_gb"] > 0


@pytest.mark.unit
def test_camera_disconnect_reconnect_and_multi_camera_shutdown(reloaded_modules, monkeypatch):
    from sentinel.camera import CameraManager
    from sentinel.detector import FaceRegistry, ModelManager
    from sentinel.events import EventBus
    from sentinel.notifier import NotificationWorker

    cfg = reloaded_modules["config"]
    monkeypatch.setattr(cfg, "CAMERA_RECONNECT_DELAY", 0.05)
    monkeypatch.setattr(cfg, "CONTINUOUS_RECORDING", False)
    monkeypatch.setattr(cfg, "RECORD_ON_DETECTION", False)

    open_counts = {"CAM-A": 0, "CAM-B": 0}

    class FlakyCapture:
        def __init__(self, key: str, drop_after: int | None) -> None:
            self.key = key
            self.drop_after = drop_after
            self.reads = 0
            self.opened = True

        def isOpened(self) -> bool:
            return self.opened

        def read(self):
            time.sleep(0.01)
            self.reads += 1
            if self.drop_after is not None and self.reads > self.drop_after:
                return False, None
            frame = np.full((120, 160, 3), 90, dtype=np.uint8)
            return True, frame

        def release(self) -> None:
            self.opened = False

    def factory(source):
        open_counts[source] += 1
        # CAM-A drops once on first open, then stays stable after reconnect
        drop = 3 if (source == "CAM-A" and open_counts[source] == 1) else None
        return FlakyCapture(source, drop_after=drop)

    bus = EventBus()
    notifier = NotificationWorker(max_queue_size=8)
    notifier.start()
    mgr = CameraManager(
        cameras_cfg=[
            {"id": "CAM-A", "name": "CAM-A", "type": "simulated"},
            {"id": "CAM-B", "name": "CAM-B", "type": "simulated"},
        ],
        model_manager=ModelManager(),
        face_registry=FaceRegistry(),
        notifier=notifier,
        bus=bus,
        capture_factory=factory,
    )
    mgr.start_all()
    try:
        # Wait for CAM-A to drop and reconnect at least once
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if open_counts["CAM-A"] >= 2 and mgr.get_latest_frame("CAM-B") is not None:
                break
            time.sleep(0.03)

        assert open_counts["CAM-A"] >= 2
        assert mgr.get_latest_frame("CAM-B") is not None

        # Backend deactivation stops capture and clears latest frame
        assert mgr.set_camera_enabled("CAM-B", False) is True
        time.sleep(0.25)
        states = {s["name"]: s for s in mgr.camera_statuses()}
        assert states["CAM-B"]["status"] == "deactivated"
        assert mgr.get_latest_frame("CAM-B") is None
    finally:
        mgr.stop_all()
        notifier.stop()
        bus.close_all()


@pytest.mark.unit
def test_bounded_notification_queue_and_debounce(reloaded_modules, monkeypatch):
    from sentinel.notifier import NotificationWorker

    cfg = reloaded_modules["config"]
    monkeypatch.setattr(cfg, "ALARM_ENABLED", True)
    monkeypatch.setattr(cfg, "EMAIL_ENABLED", True)

    worker = NotificationWorker(max_queue_size=4, alarm_debounce_sec=10.0)
    # Without starting consumer, verify queue bounds drop overflow cleanly
    assert worker.trigger_alarm(critical=True) is True
    assert worker.trigger_alarm(critical=True) is False  # Debounced!

    enqueued = sum(worker.send_alert(f"Alert {i}", "body") for i in range(10))
    assert enqueued == 3  # 1 alarm + 3 alerts = max_queue_size (4)
    assert worker.stats()["dropped"] == 7


@pytest.mark.unit
@pytest.mark.security
def test_biometrics_fail_closed_on_registry_outage_and_changes(reloaded_modules, monkeypatch):
    import sentinel.detector as detector_mod

    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    faces_dir: Path = reloaded_modules["paths"]["faces_dir"]
    faces_dir.mkdir(parents=True, exist_ok=True)
    img_auth = faces_dir / "auth.png"
    img_crim = faces_dir / "crim.png"
    img_auth.write_bytes(b"1")
    img_crim.write_bytes(b"2")

    db.register_face("Alice Auth", img_auth.name, "authorized")
    db.register_face("Bob Criminal", img_crim.name, "criminal")

    # Mock face_recognition module cleanly
    fake_fr = MagicMock()
    fake_fr.load_image_file.side_effect = lambda p: p
    fake_fr.face_locations.return_value = [(10, 60, 60, 10)]
    fake_fr.face_encodings.side_effect = lambda img, locs, num_jitters=1: (
        [np.array([1.0, 0.0])] if isinstance(img, str) and "auth" in img else [np.array([0.0, 1.0])]
    )
    fake_fr.face_distance.side_effect = lambda encs, target: np.array(
        [float(np.linalg.norm(e - target)) for e in encs]
    )

    monkeypatch.setattr(detector_mod, "face_recognition", fake_fr)
    monkeypatch.setattr(cfg, "BIOMETRICS_ENABLED", False)
    registry = detector_mod.FaceRegistry()
    # Disabled by default -> returns empty
    assert registry.recognize(np.zeros((100, 100, 3), dtype=np.uint8)) == []

    # Enable explicitly & load
    monkeypatch.setattr(cfg, "BIOMETRICS_ENABLED", True)
    assert registry.reload() is True
    assert "Alice Auth" in registry.names
    assert "Bob Criminal" in registry.names

    # Simulate DB outage during refresh -> MUST strip 'authorized' so nobody passes on stale data!
    monkeypatch.setattr(
        db, "get_known_faces", MagicMock(side_effect=sqlite3.OperationalError("locked"))
    )
    assert registry.refresh_if_needed(force=True) is False
    assert registry.registry_healthy is False
    assert "authorized" not in registry.levels
    assert "Alice Auth" not in registry.names
    # Watchlist/criminal protection remains active
    assert "Bob Criminal" in registry.names


@pytest.mark.integration
def test_real_yolo_inference_on_sample_video_and_verified_capabilities(reloaded_modules):
    from sentinel.detector import ModelManager

    cfg = reloaded_modules["config"]
    assert os.path.isfile(cfg.YOLO_MODEL_PATH), "yolov8s.pt must exist in repo root"

    mm = ModelManager()
    assert mm.load() is True

    caps = mm.get_capabilities()
    assert caps["status"] == "ready"
    assert caps["primary_loaded"] is True
    assert caps["supports_person"] is True
    assert caps["supports_vehicles"] is True
    # Standard COCO yolov8s.pt does NOT support firearms or fire without weapons.pt
    assert caps["supports_firearms"] is False
    assert caps["supports_fire"] is False

    # Create a safe synthetic 5-frame sample video and run real YOLO inference over it
    sample_vid: Path = reloaded_modules["paths"]["tmp_path"] / "sample_test.mp4"
    writer = cv2.VideoWriter(str(sample_vid), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (640, 480))
    assert writer.isOpened()
    for i in range(5):
        frame = np.full((480, 640, 3), 40 + i * 10, dtype=np.uint8)
        cv2.rectangle(frame, (100 + i * 15, 120), (220 + i * 15, 380), (200, 220, 255), -1)
        writer.write(frame)
    writer.release()

    cap = cv2.VideoCapture(str(sample_vid))
    assert cap.isOpened()
    processed = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        dets = mm.detect(frame)
        assert isinstance(dets, list)
        processed += 1
    cap.release()

    assert processed == 5
    post_caps = mm.get_capabilities()
    assert post_caps["avg_inference_ms"] > 0
    assert post_caps["measured_ai_fps"] > 0


@pytest.mark.integration
def test_unified_launcher_runtime_start_and_clean_shutdown(reloaded_modules):
    from sentinel.launcher import SentinelRuntime

    runtime = SentinelRuntime(enable_ai=False)
    runtime.start_background_services()
    try:
        assert runtime.flask_app is not None
        client = runtime.flask_app.test_client()
        assert client.get("/api/health").status_code == 200
        # Heartbeat written to SQLite
        hbs = reloaded_modules["db"].get_heartbeats()
        assert any(h["component"] == "ai_engine" for h in hbs)
    finally:
        runtime.shutdown()
        # Idempotent second shutdown must not raise
        runtime.shutdown()


@pytest.mark.unit
def test_event_bus_backpressure_and_notifier_external_connectors(reloaded_modules, monkeypatch):
    from sentinel.events import EventBus
    import sentinel.notifier as notifier_mod
    from sentinel.recorder import save_alert_snapshot

    # EventBus drop-oldest backpressure never blocks slow subscribers
    bus = EventBus(max_queue_size=8)
    sub_id, q = bus.subscribe()
    for i in range(12):
        bus.publish("alert", {"seq": i})
    items = [q.get_nowait()["data"]["seq"] for _ in range(q.qsize())]
    assert items == [4, 5, 6, 7, 8, 9, 10, 11]
    bus.unsubscribe(sub_id)
    bus.close_all()

    # Snapshot helper writes strictly inside SNAPSHOTS_DIR
    snap_name = save_alert_snapshot(np.zeros((100, 100, 3), dtype=np.uint8), "CAM-01", "person")
    assert snap_name is not None
    assert (reloaded_modules["paths"]["snapshots_dir"] / snap_name).is_file()

    # Optional ntfy & Telegram connectors use HTTPSConnection with verified SSL context
    cfg = reloaded_modules["config"]
    monkeypatch.setattr(cfg, "NTFY_ENABLED", True)
    monkeypatch.setattr(cfg, "NTFY_URL", "https://ntfy.sh")
    monkeypatch.setattr(cfg, "NTFY_TOPIC", "sentinel-test-topic")
    monkeypatch.setattr(cfg, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(cfg, "TELEGRAM_BOT_TOKEN", "12345:TEST_TOKEN")
    monkeypatch.setattr(cfg, "TELEGRAM_CHAT_ID", "99999")

    fake_resp = MagicMock(status=200)
    fake_resp.read.return_value = b"ok"
    fake_conn = MagicMock()
    fake_conn.getresponse.return_value = fake_resp
    mock_https = MagicMock(return_value=fake_conn)
    monkeypatch.setattr(notifier_mod.http.client, "HTTPSConnection", mock_https)

    assert notifier_mod.send_ntfy_sync("Alert", "Details") is True
    assert notifier_mod.send_telegram_sync("Alert", "Details") is True
    assert mock_https.call_count == 2


@pytest.mark.unit
@pytest.mark.security
def test_event_bus_close_all_preserves_shutdown_sentinel_under_full_queue(reloaded_modules):
    from sentinel.events import EventBus

    bus = EventBus(max_queue_size=8)
    _sub_id, q = bus.subscribe()
    # Fill queue completely to capacity
    for i in range(8):
        bus.publish("alert", {"seq": i})
    assert q.full() is True

    # close_all() MUST evict an old data item to enqueue the None sentinel
    bus.close_all()
    items = [q.get_nowait() for _ in range(q.qsize())]
    assert items[-1] is None


@pytest.mark.unit
@pytest.mark.security
def test_face_registry_invalidation_during_reload_prevents_stale_authorization(
    reloaded_modules, monkeypatch
):
    import sentinel.detector as detector_mod

    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    faces_dir: Path = reloaded_modules["paths"]["faces_dir"]
    faces_dir.mkdir(parents=True, exist_ok=True)
    img_auth = faces_dir / "alice_race.png"
    img_auth.write_bytes(b"1")

    face_id, _ = db.register_face("Alice Race", img_auth.name, "authorized")
    registry = detector_mod.FaceRegistry()
    invoked = {"count": 0}

    def racy_load_image(path):
        invoked["count"] += 1
        if invoked["count"] == 1:
            # Mid-reload: admin revokes Alice's authorization and invalidates cache
            db.update_face_access_level(face_id, "banned")
            registry.invalidate()
        return path

    fake_fr = MagicMock()
    fake_fr.load_image_file.side_effect = racy_load_image
    fake_fr.face_locations.return_value = [(10, 60, 60, 10)]
    fake_fr.face_encodings.return_value = [np.array([1.0, 0.0])]
    fake_fr.face_distance.return_value = np.array([0.0])

    monkeypatch.setattr(detector_mod, "face_recognition", fake_fr)
    monkeypatch.setattr(cfg, "BIOMETRICS_ENABLED", True)

    assert registry.reload() is True
    # Must have retried and committed 'banned', NEVER the stale 'authorized'!
    assert invoked["count"] == 2
    assert registry.names == ["Alice Race"]
    assert registry.levels == ["banned"]


@pytest.mark.unit
def test_storage_retention_active_grace_protects_recent_files(reloaded_modules):
    from sentinel.storage import run_retention_sweep

    db = reloaded_modules["db"]
    footage_dir: Path = reloaded_modules["paths"]["footage_dir"]
    footage_dir.mkdir(parents=True, exist_ok=True)

    fresh_clip = footage_dir / "fresh_clip.mp4"
    stale_clip = footage_dir / "stale_clip.mp4"
    fresh_clip.write_bytes(b"F" * 4096)
    stale_clip.write_bytes(b"S" * 4096)

    now = time.time()
    os.utime(fresh_clip, (now - 5, now - 5))
    os.utime(stale_clip, (now - 600, now - 600))
    db.index_footage(
        "CAM-01", fresh_clip.name, "continuous", "2026-01-01 00:00:00", "2026-01-01 00:01:00", 4
    )
    db.index_footage(
        "CAM-01", stale_clip.name, "continuous", "2026-01-01 00:00:00", "2026-01-01 00:01:00", 4
    )

    # Even with tiny quota (1 KB), active_grace_sec=120 protects fresh_clip while pruning stale_clip
    res = run_retention_sweep(
        active_files=[],
        retention_days=30,
        max_footage_bytes=1024,
        active_grace_sec=120,
    )
    assert res["deleted_footage"] == 1
    assert fresh_clip.exists()
    assert not stale_clip.exists()
    remaining_rows = db.get_all_footage_index()
    assert len(remaining_rows) == 1
    assert remaining_rows[0]["filepath"] == fresh_clip.name


@pytest.mark.unit
def test_face_recognize_threat_pipeline_overlays_and_health_telemetry(
    reloaded_modules, monkeypatch
):
    from sentinel.camera import CameraWorker, CooldownTracker, FrameEnhancer
    import sentinel.detector as detector_mod
    from sentinel.events import EventBus
    from sentinel.health import HeartbeatReporter, collect_system_health
    import sentinel.notifier as notifier_mod

    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]

    # 1. CooldownTracker deduplication & bounded eviction
    tracker = CooldownTracker(default_secs=5, max_entries=100)
    assert tracker.allow("k1") is True
    assert tracker.allow("k1") is False

    # 2. FrameEnhancer night-vision & motion detection on raw grayscale
    enhancer = FrameEnhancer()
    dark_frame = np.full((120, 160, 3), 10, dtype=np.uint8)
    out1, night1, motion1 = enhancer.process(dark_frame, check_motion=True)
    assert night1 is True
    assert motion1 is False
    moved_frame = dark_frame.copy()
    moved_frame[10:110, 10:150] = 220
    _out2, night2, motion2 = enhancer.process(moved_frame, check_motion=True)
    assert night2 is False
    assert motion2 is True

    # 3. ModelManager missing-file graceful fallback & mock detection parsing
    mm = detector_mod.ModelManager()
    missing_model = str(reloaded_modules["paths"]["tmp_path"] / "nope.pt")
    monkeypatch.setattr(cfg, "YOLO_MODEL_PATH", missing_model)
    assert mm.load() is False
    assert mm.get_capabilities()["status"] == "unavailable"

    class FakeBox:
        def __init__(self, cls_idx: int, conf: float, coords: list[int]) -> None:
            self.cls = [cls_idx]
            self.conf = [conf]
            self.xyxy = [np.array(coords)]

    class FakeResult:
        def __init__(self, boxes) -> None:
            self.boxes = boxes

    class FakeModel:
        names = {0: "person", 1: "knife", 2: "car"}

        def __call__(self, *args, **kwargs):
            return [
                FakeResult(
                    [
                        FakeBox(0, 0.91, [10, 20, 110, 220]),
                        FakeBox(1, 0.85, [30, 40, 90, 100]),
                        FakeBox(2, 0.80, [120, 120, 240, 200]),
                    ]
                )
            ]

    mm.primary_model = FakeModel()
    mm.primary_classes = ["person", "knife", "car"]
    mm._primary_loaded = True
    mm.status = "ready"
    dets = mm.detect(np.zeros((240, 320, 3), dtype=np.uint8))
    labels = {d.label for d in dets}
    assert {"person", "knife", "car"}.issubset(labels)
    assert any(d.is_threat and d.severity == "CRITICAL" for d in dets)

    # 4. FaceRegistry.recognize covers authorized, watchlist, unknown, and unhealthy states
    faces_dir: Path = reloaded_modules["paths"]["faces_dir"]
    faces_dir.mkdir(parents=True, exist_ok=True)
    (faces_dir / "a.png").write_bytes(b"1")
    (faces_dir / "b.png").write_bytes(b"2")
    db.register_face("Auth User", "a.png", "authorized")
    db.register_face("Watch User", "b.png", "criminal")

    fake_fr = MagicMock()
    fake_fr.load_image_file.side_effect = lambda p: p
    fake_fr.face_locations.return_value = [(10, 50, 50, 10)]
    fake_fr.face_encodings.side_effect = lambda img, locs, num_jitters=1: (
        [np.array([1.0, 0.0])] if isinstance(img, str) and img.endswith("a.png")
        else [np.array([0.0, 1.0])] if isinstance(img, str) and img.endswith("b.png")
        else [np.array([1.0, 0.0])]
    )
    fake_fr.face_distance.side_effect = lambda encs, target: np.array(
        [float(np.linalg.norm(e - target)) for e in encs]
    )
    monkeypatch.setattr(detector_mod, "face_recognition", fake_fr)
    monkeypatch.setattr(cfg, "BIOMETRICS_ENABLED", True)

    reg = detector_mod.FaceRegistry()
    assert reg.reload() is True
    recognized = reg.recognize(np.zeros((120, 160, 3), dtype=np.uint8))
    assert len(recognized) == 1
    assert recognized[0][4] == "Auth User"
    assert recognized[0][6] == "authorized"

    # 5. CameraWorker overlays + notification worker consumer delivery
    bus = EventBus()
    worker_notif = notifier_mod.NotificationWorker(max_queue_size=8, alarm_debounce_sec=0.5)
    monkeypatch.setattr(cfg, "NTFY_ENABLED", True)
    monkeypatch.setattr(cfg, "NTFY_URL", "https://ntfy.sh")
    monkeypatch.setattr(cfg, "NTFY_TOPIC", "sentinel-unit")
    monkeypatch.setattr(notifier_mod, "send_ntfy_sync", MagicMock(return_value=True))
    worker_notif.start()
    try:
        assert worker_notif.send_alert("Threat", "Knife detected", critical=True) is True
        time.sleep(0.15)
        assert worker_notif.stats()["sent"] >= 1
    finally:
        worker_notif.stop()

    cam_worker = CameraWorker(
        {"id": 0, "name": "CAM-OVERLAY", "type": "webcam"},
        model_manager=mm,
        face_registry=reg,
        notifier=worker_notif,
        cooldowns=tracker,
        bus=bus,
    )
    rendered = cam_worker._draw_overlays(
        np.zeros((240, 320, 3), dtype=np.uint8),
        dets,
        recognized,
        night=True,
        motion=True,
    )
    assert rendered.shape == (240, 320, 3)

    # 6. HeartbeatReporter + collect_system_health with active heartbeat
    hb = HeartbeatReporter(camera_manager=None, model_manager=mm, bus=bus, enable_ai=True)
    hb.beat_once()
    health = collect_system_health(camera_manager=None, model_manager=mm, notifier=worker_notif)
    assert health["engine"]["status"] == "online"
    assert health["models"]["primary_loaded"] is True
    bus.close_all()


@pytest.mark.unit
def test_launcher_run_and_retention_scheduler_lifecycle(reloaded_modules, monkeypatch):
    import sentinel.launcher as launcher_mod
    from sentinel.storage import RetentionScheduler
    import waitress.server as waitress_server

    closed = {"flag": False}

    class FakeServer:
        def run(self):
            time.sleep(0.05)

        def close(self):
            closed["flag"] = True

    monkeypatch.setattr(waitress_server, "create_server", lambda *a, **kw: FakeServer())
    assert launcher_mod.main(["--no-ai"]) == 0
    assert closed["flag"] is True

    sched = RetentionScheduler(get_active_files=lambda: (), interval_sec=5)
    sched.start()
    sched.stop()


@pytest.mark.unit
def test_camera_worker_ai_loop_records_threat_and_face_alerts(reloaded_modules, monkeypatch):
    from sentinel.camera import CameraWorker, CooldownTracker
    from sentinel.detector import Detection
    from sentinel.events import EventBus
    from sentinel.notifier import NotificationWorker

    cfg = reloaded_modules["config"]
    db = reloaded_modules["db"]
    monkeypatch.setattr(cfg, "BIOMETRICS_ENABLED", True)
    monkeypatch.setattr(cfg, "FACE_RECOGNITION_INTERVAL", 1)

    class FakeModelMgr:
        def detect(self, frame):
            return [
                Detection(10, 10, 80, 80, "knife", 0.93, (0, 0, 255), True, "CRITICAL"),
            ]

    class FakeFaceReg:
        def recognize(self, frame):
            return [(5, 50, 50, 5, "UNKNOWN", (0, 0, 255), "unknown")]

    bus = EventBus()
    sub_id, q = bus.subscribe()
    notifier = NotificationWorker(max_queue_size=16)
    worker = CameraWorker(
        {"id": 0, "name": "CAM-AI-UNIT", "type": "webcam", "enabled": True},
        model_manager=FakeModelMgr(),
        face_registry=FakeFaceReg(),
        notifier=notifier,
        cooldowns=CooldownTracker(default_secs=60),
        bus=bus,
    )
    # Submit one frame to _ai_loop directly
    with worker._ai_lock:
        worker._ai_frame_in = np.full((120, 160, 3), 64, dtype=np.uint8)

    import threading

    ai_t = threading.Thread(target=worker._ai_loop, daemon=True)
    ai_t.start()
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and q.qsize() < 2:
            time.sleep(0.02)
    finally:
        worker._stop_event.set()
        ai_t.join(timeout=2.0)

    alerts = db.get_alerts(limit=10)
    labels = {a["label"] for a in alerts}
    assert "knife" in labels
    assert "intruder" in labels
    assert q.qsize() >= 2
    bus.unsubscribe(sub_id)
    bus.close_all()
