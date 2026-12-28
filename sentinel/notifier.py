"""Bounded notification worker: debounced alarms, verified TLS SMTP, optional Telegram/ntfy."""

from __future__ import annotations

from dataclasses import dataclass
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import http.client
import json
import logging
import queue
import re
import smtplib
import ssl
import threading
import time
import urllib.parse
from typing import Any

import cv2

try:
    import winsound
except ImportError:
    winsound = None

import config

logger = logging.getLogger("sentinel.notifier")


def sanitize_header_value(value: str) -> str:
    """Strip CR/LF characters to prevent email/HTTP header injection."""
    return re.sub(r"[\r\n]+", " ", str(value or "")).strip()[:200]


def send_email_sync(subject: str, body: str, snap: Any = None) -> bool:
    """Send an alert email over verified STARTTLS with bounded timeout."""
    if not config.EMAIL_ENABLED:
        return False
    if not (config.EMAIL_SENDER and config.EMAIL_PASSWORD and config.EMAIL_RECEIVER):
        return False
    if "your_" in config.EMAIL_SENDER or "your_" in config.EMAIL_PASSWORD:
        return False

    clean_sender = sanitize_header_value(config.EMAIL_SENDER)
    clean_receiver = sanitize_header_value(config.EMAIL_RECEIVER)
    clean_subject = sanitize_header_value(subject)

    msg = MIMEMultipart()
    msg["From"] = clean_sender
    msg["To"] = clean_receiver
    msg["Subject"] = f"[SENTINEL AI] {clean_subject}"
    msg.attach(MIMEText(str(body or "")))

    if snap is not None and getattr(config, "EMAIL_ATTACH_SNAPSHOT", False):
        ok, buf = cv2.imencode(".jpg", snap)
        if ok:
            msg.attach(MIMEImage(buf.tobytes(), name="alert_snapshot.jpg"))

    tls_context = ssl.create_default_context()
    timeout = getattr(config, "EMAIL_SMTP_TIMEOUT_SEC", 15)
    with smtplib.SMTP(config.EMAIL_SMTP_HOST, config.EMAIL_SMTP_PORT, timeout=timeout) as smtp:
        smtp.starttls(context=tls_context)
        smtp.login(clean_sender, config.EMAIL_PASSWORD)
        smtp.send_message(msg)
    return True


def send_ntfy_sync(subject: str, body: str, priority: str = "default") -> bool:
    """Send an optional free-tier ntfy.sh push notification over verified HTTPS."""
    if not getattr(config, "NTFY_ENABLED", False):
        return False
    topic = sanitize_header_value(getattr(config, "NTFY_TOPIC", ""))
    base_url = getattr(config, "NTFY_URL", "https://ntfy.sh").strip()
    if not topic or not base_url:
        return False

    parsed = urllib.parse.urlparse(base_url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        logger.warning("Refusing invalid or non-HTTPS NTFY_URL.")
        return False

    title_ascii = (
        sanitize_header_value(subject).encode("ascii", "ignore").decode("ascii").strip()
        or "Sentinel AI Alert"
    )
    conn = http.client.HTTPSConnection(
        parsed.netloc,
        timeout=10,
        context=ssl.create_default_context(),
    )
    try:
        path = f"/{urllib.parse.quote(topic, safe='')}"
        conn.request(
            "POST",
            path,
            body=str(body or "").encode("utf-8"),
            headers={
                "Title": title_ascii,
                "Priority": sanitize_header_value(priority),
                "Content-Type": "text/plain; charset=utf-8",
            },
        )
        resp = conn.getresponse()
        resp.read(4096)
        return 200 <= resp.status < 300
    finally:
        conn.close()


def send_telegram_sync(subject: str, body: str) -> bool:
    """Send an optional free Telegram Bot API message over verified HTTPS."""
    if not getattr(config, "TELEGRAM_ENABLED", False):
        return False
    token = getattr(config, "TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = getattr(config, "TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False

    conn = http.client.HTTPSConnection(
        "api.telegram.org",
        timeout=10,
        context=ssl.create_default_context(),
    )
    try:
        payload = json.dumps(
            {
                "chat_id": chat_id,
                "text": f"[SENTINEL AI] {sanitize_header_value(subject)}\n{body}",
            }
        ).encode("utf-8")
        conn.request(
            "POST",
            f"/bot{urllib.parse.quote(token, safe=':')}/sendMessage",
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        resp.read(4096)
        return 200 <= resp.status < 300
    finally:
        conn.close()


@dataclass(frozen=True)
class NotificationItem:
    kind: str  # "alarm" | "alert"
    subject: str = ""
    body: str = ""
    critical: bool = False
    snap: Any = None


class NotificationWorker:
    """Bounded single-worker queue preventing unbounded notification thread spawning."""

    def __init__(self, max_queue_size: int | None = None, alarm_debounce_sec: float = 3.0) -> None:
        size = max_queue_size or getattr(config, "NOTIFICATION_QUEUE_SIZE", 64)
        self._queue: queue.Queue[NotificationItem | None] = queue.Queue(maxsize=max(4, int(size)))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._alarm_debounce_sec = max(0.5, float(alarm_debounce_sec))
        self._last_alarm_ts = 0.0
        self._dropped_count = 0
        self._sent_count = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop, name="sentinel-notifier", daemon=True
        )
        self._thread.start()

    def _enqueue(self, item: NotificationItem) -> bool:
        try:
            self._queue.put_nowait(item)
            return True
        except queue.Full:
            with self._lock:
                self._dropped_count += 1
            logger.warning("Notification queue full; dropped %s notification.", item.kind)
            return False

    def trigger_alarm(self, critical: bool = False) -> bool:
        if not config.ALARM_ENABLED:
            return False
        now = time.monotonic()
        with self._lock:
            if now - self._last_alarm_ts < self._alarm_debounce_sec:
                return False
            self._last_alarm_ts = now
        return self._enqueue(NotificationItem(kind="alarm", critical=critical))

    def send_alert(self, subject: str, body: str, critical: bool = False, snap: Any = None) -> bool:
        if not (
            config.EMAIL_ENABLED
            or getattr(config, "NTFY_ENABLED", False)
            or getattr(config, "TELEGRAM_ENABLED", False)
        ):
            return False
        need_snap = config.EMAIL_ENABLED and getattr(config, "EMAIL_ATTACH_SNAPSHOT", False)
        copied_snap = (
            snap.copy() if (need_snap and snap is not None and hasattr(snap, "copy")) else None
        )
        return self._enqueue(
            NotificationItem(
                kind="alert",
                subject=subject,
                body=body,
                critical=critical,
                snap=copied_snap,
            )
        )

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "queued": self._queue.qsize(),
                "sent": self._sent_count,
                "dropped": self._dropped_count,
            }

    def _play_alarm(self, critical: bool) -> bool:
        if winsound is None:
            logger.debug("winsound unavailable on this platform; skipping audio beep.")
            return False
        if critical:
            for _ in range(4):
                if self._stop_event.is_set():
                    break
                winsound.Beep(1900, 120)
                if self._stop_event.wait(0.03):
                    break
                winsound.Beep(700, 120)
                if self._stop_event.wait(0.03):
                    break
        else:
            for _ in range(2):
                if self._stop_event.is_set():
                    break
                winsound.Beep(1100, 220)
                if self._stop_event.wait(0.08):
                    break
        return True

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                self._queue.task_done()
                break
            try:
                delivered = False
                if item.kind == "alarm":
                    delivered = self._play_alarm(item.critical)
                elif item.kind == "alert":
                    if config.EMAIL_ENABLED:
                        delivered = send_email_sync(item.subject, item.body, item.snap) or delivered
                    if getattr(config, "NTFY_ENABLED", False):
                        delivered = (
                            send_ntfy_sync(
                                item.subject,
                                item.body,
                                priority="urgent" if item.critical else "default",
                            )
                            or delivered
                        )
                    if getattr(config, "TELEGRAM_ENABLED", False):
                        delivered = (
                            send_telegram_sync(item.subject, item.body) or delivered
                        )
                if delivered:
                    with self._lock:
                        self._sent_count += 1
            except Exception as exc:
                logger.error(
                    "Notification delivery failed (%s): %s", item.kind, type(exc).__name__
                )
            finally:
                self._queue.task_done()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
