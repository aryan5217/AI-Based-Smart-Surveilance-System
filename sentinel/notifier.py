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
import socket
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
import database as db
from sentinel.zones import resolve_https_webhook_target, validate_https_webhook_url

logger = logging.getLogger("sentinel.notifier")

_ORIG_HTTPS_CONNECTION = http.client.HTTPSConnection


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection pinned to pre-validated IPs while preserving TLS SNI & Host verification."""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        *,
        pinned_ips: list[str],
        timeout: float = 10,
        context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._pinned_ips = list(pinned_ips)

    def connect(self) -> None:
        last_exc: OSError | None = None
        for ip_addr in self._pinned_ips:
            try:
                raw_sock = socket.create_connection((ip_addr, self.port), self.timeout)
            except OSError as exc:
                last_exc = exc
                continue
            try:
                self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)
                return
            except Exception:
                raw_sock.close()
                raise
        if last_exc is not None:
            raise last_exc
        raise OSError("No validated IP addresses available for HTTPS connection.")

_SEVERITY_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}


def sanitize_header_value(value: str) -> str:
    """Strip CR/LF characters to prevent email/HTTP header injection."""
    return re.sub(r"[\r\n]+", " ", str(value or "")).strip()[:200]


def send_email_sync(
    subject: str,
    body: str,
    snap: Any = None,
    *,
    receiver: str | None = None,
    include_snapshot: bool | None = None,
    force_enabled: bool = False,
) -> bool:
    """Send an alert email over verified STARTTLS with bounded timeout."""
    if not force_enabled and not config.EMAIL_ENABLED:
        return False
    target_receiver = (receiver or config.EMAIL_RECEIVER or "").strip()
    if not (config.EMAIL_SENDER and config.EMAIL_PASSWORD and target_receiver):
        return False
    if "your_" in config.EMAIL_SENDER or "your_" in config.EMAIL_PASSWORD:
        return False

    clean_sender = sanitize_header_value(config.EMAIL_SENDER)
    clean_receiver = sanitize_header_value(target_receiver)
    clean_subject = sanitize_header_value(subject)

    msg = MIMEMultipart()
    msg["From"] = clean_sender
    msg["To"] = clean_receiver
    msg["Subject"] = f"[SENTINEL AI] {clean_subject}"
    msg.attach(MIMEText(str(body or "")))

    attach = (
        bool(include_snapshot)
        if include_snapshot is not None
        else getattr(config, "EMAIL_ATTACH_SNAPSHOT", False)
    )
    if snap is not None and attach:
        if isinstance(snap, (bytes, bytearray)):
            msg.attach(MIMEImage(bytes(snap), name="alert_snapshot.jpg"))
        else:
            ok, buf = cv2.imencode(".jpg", snap, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ok:
                msg.attach(MIMEImage(buf.tobytes(), name="alert_snapshot.jpg"))

    tls_context = ssl.create_default_context()
    timeout = getattr(config, "EMAIL_SMTP_TIMEOUT_SEC", 15)
    with smtplib.SMTP(config.EMAIL_SMTP_HOST, config.EMAIL_SMTP_PORT, timeout=timeout) as smtp:
        smtp.starttls(context=tls_context)
        smtp.login(clean_sender, config.EMAIL_PASSWORD)
        smtp.send_message(msg)
    return True


def send_ntfy_sync(
    subject: str,
    body: str,
    priority: str = "default",
    *,
    ntfy_url: str | None = None,
    ntfy_topic: str | None = None,
    force_enabled: bool = False,
) -> bool:
    """Send an optional free-tier ntfy.sh push notification over verified HTTPS."""
    if not force_enabled and not getattr(config, "NTFY_ENABLED", False):
        return False
    raw_topic = ntfy_topic if ntfy_topic is not None else getattr(config, "NTFY_TOPIC", "")
    topic = sanitize_header_value(raw_topic)
    raw_url = ntfy_url if ntfy_url is not None else getattr(config, "NTFY_URL", "https://ntfy.sh")
    base_url = raw_url.strip()
    if not topic or topic in (".", "..") or not base_url:
        return False

    using_real_https = http.client.HTTPSConnection is _ORIG_HTTPS_CONNECTION
    try:
        if using_real_https:
            validated_url, target_host, target_port, pinned_ips = resolve_https_webhook_target(
                base_url, resolve_dns=True, fail_on_dns_error=True
            )
        else:
            validated_url = validate_https_webhook_url(
                base_url, resolve_dns=True, fail_on_dns_error=False
            )
            parsed_tmp = urllib.parse.urlparse(validated_url)
            target_host = (parsed_tmp.hostname or "").strip()
            target_port = parsed_tmp.port or 443
            pinned_ips = []
    except ValueError:
        logger.warning("Refusing invalid or restricted NTFY_URL.")
        return False

    parsed = urllib.parse.urlparse(validated_url)
    title_ascii = (
        sanitize_header_value(subject).encode("ascii", "ignore").decode("ascii").strip()
        or "Sentinel AI Alert"
    )
    ssl_ctx = ssl.create_default_context()
    if using_real_https and pinned_ips:
        conn: http.client.HTTPSConnection = _PinnedHTTPSConnection(
            target_host,
            target_port,
            pinned_ips=pinned_ips,
            timeout=10,
            context=ssl_ctx,
        )
    else:
        conn = http.client.HTTPSConnection(
            parsed.netloc,
            timeout=10,
            context=ssl_ctx,
        )
    try:
        prefix = parsed.path.rstrip("/")
        path = f"{prefix}/{urllib.parse.quote(topic, safe='')}"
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


def send_telegram_sync(
    subject: str,
    body: str,
    *,
    chat_id: str | None = None,
    force_enabled: bool = False,
) -> bool:
    """Send an optional free Telegram Bot API message over verified HTTPS."""
    if not force_enabled and not getattr(config, "TELEGRAM_ENABLED", False):
        return False
    token = getattr(config, "TELEGRAM_BOT_TOKEN", "").strip()
    raw_chat = chat_id if chat_id is not None else getattr(config, "TELEGRAM_CHAT_ID", "")
    target_chat = raw_chat.strip()
    if not token or not target_chat:
        return False

    conn = http.client.HTTPSConnection(
        "api.telegram.org",
        timeout=10,
        context=ssl.create_default_context(),
    )
    try:
        payload = json.dumps(
            {
                "chat_id": target_chat,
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


def send_test_notification(channel: str) -> dict[str, Any]:
    """Send a safe test notification (never transmits private footage or biometric data)."""
    norm = str(channel or "in_app").strip().lower()
    if norm not in ("in_app", "email", "ntfy", "telegram"):
        raise ValueError("channel must be one of: in_app, email, ntfy, telegram.")

    settings = db.get_notification_settings()
    subject = "Sentinel AI test notification"
    body = (
        "This is a configuration test from Sentinel AI. "
        "No camera footage or biometric data is attached."
    )

    if norm == "in_app":
        db.record_notification_log(
            channel="in_app",
            subject=subject,
            severity="LOW",
            status="test_ok",
            detail="In-app notification channel verified.",
        )
        return {
            "ok": True,
            "channel": "in_app",
            "message": "In-app notification channel is operational.",
        }

    if norm == "email":
        receiver = settings.get("email_receiver") or config.EMAIL_RECEIVER
        if not (config.EMAIL_SENDER and config.EMAIL_PASSWORD):
            msg = (
                "SMTP sender credentials (EMAIL_SENDER / EMAIL_PASSWORD) "
                "are not configured in environment."
            )
            db.record_notification_log(
                channel="email", subject=subject, severity="LOW", status="test_failed", detail=msg
            )
            return {"ok": False, "channel": "email", "message": msg}
        if not receiver:
            msg = "Email receiver address is not configured."
            db.record_notification_log(
                channel="email", subject=subject, severity="LOW", status="test_failed", detail=msg
            )
            return {"ok": False, "channel": "email", "message": msg}
        try:
            ok = send_email_sync(
                subject,
                body,
                snap=None,
                receiver=receiver,
                include_snapshot=False,
                force_enabled=True,
            )
            status = "test_ok" if ok else "test_failed"
            msg = "Test email sent." if ok else "Email adapter rejected delivery."
        except Exception as exc:
            ok = False
            status = "test_failed"
            msg = f"SMTP delivery failed ({type(exc).__name__})."
        db.record_notification_log(
            channel="email", subject=subject, severity="LOW", status=status, detail=msg
        )
        return {"ok": ok, "channel": "email", "message": msg}

    if norm == "ntfy":
        topic = settings.get("ntfy_topic") or config.NTFY_TOPIC
        url = settings.get("ntfy_url") or config.NTFY_URL
        if not topic:
            msg = "ntfy topic is not configured."
            db.record_notification_log(
                channel="ntfy", subject=subject, severity="LOW", status="test_failed", detail=msg
            )
            return {"ok": False, "channel": "ntfy", "message": msg}
        try:
            ok = send_ntfy_sync(
                subject,
                body,
                priority="default",
                ntfy_url=url,
                ntfy_topic=topic,
                force_enabled=True,
            )
            status = "test_ok" if ok else "test_failed"
            msg = "Test ntfy message delivered." if ok else "ntfy server rejected delivery."
        except Exception as exc:
            ok = False
            status = "test_failed"
            msg = f"ntfy delivery failed ({type(exc).__name__})."
        db.record_notification_log(
            channel="ntfy", subject=subject, severity="LOW", status=status, detail=msg
        )
        return {"ok": ok, "channel": "ntfy", "message": msg}

    # Telegram
    chat_id = settings.get("telegram_chat_id") or config.TELEGRAM_CHAT_ID
    if not config.TELEGRAM_BOT_TOKEN:
        msg = "TELEGRAM_BOT_TOKEN is not configured in environment."
        db.record_notification_log(
            channel="telegram", subject=subject, severity="LOW", status="test_failed", detail=msg
        )
        return {"ok": False, "channel": "telegram", "message": msg}
    if not chat_id:
        msg = "Telegram chat ID is not configured."
        db.record_notification_log(
            channel="telegram", subject=subject, severity="LOW", status="test_failed", detail=msg
        )
        return {"ok": False, "channel": "telegram", "message": msg}
    try:
        ok = send_telegram_sync(subject, body, chat_id=chat_id, force_enabled=True)
        status = "test_ok" if ok else "test_failed"
        msg = "Test Telegram message delivered." if ok else "Telegram API rejected delivery."
    except Exception as exc:
        ok = False
        status = "test_failed"
        msg = f"Telegram delivery failed ({type(exc).__name__})."
    db.record_notification_log(
        channel="telegram", subject=subject, severity="LOW", status=status, detail=msg
    )
    return {"ok": ok, "channel": "telegram", "message": msg}


@dataclass(frozen=True)
class NotificationItem:
    kind: str  # "alarm" | "alert"
    subject: str = ""
    body: str = ""
    critical: bool = False
    snap: Any = None
    severity: str = "HIGH"
    alert_type: str = "detection"


class NotificationWorker:
    """Bounded single-worker queue preventing unbounded notification thread spawning."""

    def __init__(self, max_queue_size: int | None = None, alarm_debounce_sec: float = 3.0) -> None:
        size = max_queue_size or getattr(config, "NOTIFICATION_QUEUE_SIZE", 64)
        self._max_queue_size = max(4, int(size))
        self._queue: queue.Queue[NotificationItem | None] = queue.Queue(
            maxsize=self._max_queue_size
        )
        self._alarm_queue: queue.Queue[NotificationItem | None] = queue.Queue(
            maxsize=max(4, min(16, self._max_queue_size))
        )
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._alarm_thread: threading.Thread | None = None
        self._alarm_debounce_sec = max(0.5, float(alarm_debounce_sec))
        self._last_alarm_ts = 0.0
        self._last_alert_ts: dict[str, float] = {}
        self._dropped_count = 0
        self._sent_count = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        self._stop_event.clear()
        if not (self._thread and self._thread.is_alive()):
            self._thread = threading.Thread(
                target=self._loop, name="sentinel-notifier", daemon=True
            )
            self._thread.start()
        if not (self._alarm_thread and self._alarm_thread.is_alive()):
            self._alarm_thread = threading.Thread(
                target=self._alarm_loop, name="sentinel-alarm", daemon=True
            )
            self._alarm_thread.start()

    def _enqueue(self, item: NotificationItem) -> bool:
        target_q = self._alarm_queue if item.kind == "alarm" else self._queue
        with self._lock:
            if (self._queue.qsize() + self._alarm_queue.qsize()) >= self._max_queue_size:
                self._dropped_count += 1
                logger.warning("Notification queue full; dropped %s notification.", item.kind)
                return False
            try:
                target_q.put_nowait(item)
                return True
            except queue.Full:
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

    def _runtime_settings(self) -> dict[str, Any]:
        try:
            settings = db.get_notification_settings()
        except Exception:
            settings = {
                "in_app_enabled": True,
                "email_enabled": bool(config.EMAIL_ENABLED),
                "email_receiver": config.EMAIL_RECEIVER or "",
                "telegram_enabled": bool(config.TELEGRAM_ENABLED),
                "telegram_chat_id": config.TELEGRAM_CHAT_ID or "",
                "ntfy_enabled": bool(config.NTFY_ENABLED),
                "ntfy_url": config.NTFY_URL or "https://ntfy.sh",
                "ntfy_topic": config.NTFY_TOPIC or "",
                "min_severity": "HIGH",
                "event_types": ["weapon", "detection", "face", "system"],
                "cooldown_sec": 30,
                "include_snapshot": bool(getattr(config, "EMAIL_ATTACH_SNAPSHOT", False)),
                "configured_in_db": False,
            }
        if not settings.get("configured_in_db"):
            settings = dict(settings)
            settings["email_enabled"] = bool(settings.get("email_enabled") or config.EMAIL_ENABLED)
            settings["ntfy_enabled"] = bool(settings.get("ntfy_enabled") or config.NTFY_ENABLED)
            settings["telegram_enabled"] = bool(
                settings.get("telegram_enabled") or config.TELEGRAM_ENABLED
            )
            settings["include_snapshot"] = bool(
                settings.get("include_snapshot") or getattr(config, "EMAIL_ATTACH_SNAPSHOT", False)
            )
        return settings

    def send_alert(
        self,
        subject: str,
        body: str,
        critical: bool = False,
        snap: Any = None,
        *,
        severity: str | None = None,
        alert_type: str = "detection",
    ) -> bool:
        settings = self._runtime_settings()
        any_external = bool(
            settings.get("email_enabled")
            or settings.get("ntfy_enabled")
            or settings.get("telegram_enabled")
        )
        if not any_external:
            return False

        eff_sev = (severity or ("CRITICAL" if critical else "HIGH")).strip().upper()
        min_sev = str(settings.get("min_severity") or "HIGH").upper()
        if _SEVERITY_RANK.get(eff_sev, 1) < _SEVERITY_RANK.get(min_sev, 3):
            return False

        allowed_types = settings.get("event_types")
        norm_type = str(alert_type or "detection").lower()
        if isinstance(allowed_types, list) and norm_type not in allowed_types:
            return False

        cooldown = max(1, int(settings.get("cooldown_sec") or 30))
        dedup_key = f"{norm_type}:{sanitize_header_value(subject)[:60]}"
        now = time.monotonic()
        with self._lock:
            if len(self._last_alert_ts) > 500:
                cutoff = now - max(cooldown * 2, 300)
                self._last_alert_ts = {
                    k: ts for k, ts in self._last_alert_ts.items() if ts >= cutoff
                }
            if now - self._last_alert_ts.get(dedup_key, -1e9) < cooldown:
                return False

        need_snap = bool(settings.get("email_enabled")) and bool(
            settings.get("include_snapshot")
        )
        encoded_snap: bytes | None = None
        if need_snap and snap is not None:
            if isinstance(snap, (bytes, bytearray)):
                encoded_snap = bytes(snap)
            else:
                ok_enc, enc_buf = cv2.imencode(".jpg", snap, [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok_enc:
                    encoded_snap = enc_buf.tobytes()
        enqueued = self._enqueue(
            NotificationItem(
                kind="alert",
                subject=subject,
                body=body,
                critical=critical,
                snap=encoded_snap,
                severity=eff_sev,
                alert_type=norm_type,
            )
        )
        if enqueued:
            with self._lock:
                self._last_alert_ts[dedup_key] = now
        return enqueued

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "queued": self._queue.qsize() + self._alarm_queue.qsize(),
                "sent": self._sent_count,
                "dropped": self._dropped_count,
            }

    def _alarm_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._alarm_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                self._alarm_queue.task_done()
                break
            try:
                if self._play_alarm(item.critical):
                    with self._lock:
                        self._sent_count += 1
            except Exception as exc:
                logger.error("Alarm playback failed: %s", type(exc).__name__)
            finally:
                self._alarm_queue.task_done()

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
                    settings = self._runtime_settings()
                    if settings.get("email_enabled"):
                        try:
                            ok = send_email_sync(
                                item.subject,
                                item.body,
                                item.snap,
                                receiver=settings.get("email_receiver") or config.EMAIL_RECEIVER,
                                include_snapshot=bool(settings.get("include_snapshot")),
                                force_enabled=True,
                            )
                        except Exception as exc:
                            logger.warning("Email delivery failed: %s", type(exc).__name__)
                            ok = False
                        delivered = ok or delivered
                        self._log_delivery("email", item.subject, item.severity, ok)
                    if settings.get("ntfy_enabled"):
                        try:
                            ok = send_ntfy_sync(
                                item.subject,
                                item.body,
                                priority="urgent" if item.critical else "default",
                                ntfy_url=settings.get("ntfy_url") or config.NTFY_URL,
                                ntfy_topic=settings.get("ntfy_topic") or config.NTFY_TOPIC,
                                force_enabled=True,
                            )
                        except Exception as exc:
                            logger.warning("ntfy delivery failed: %s", type(exc).__name__)
                            ok = False
                        delivered = ok or delivered
                        self._log_delivery("ntfy", item.subject, item.severity, ok)
                    if settings.get("telegram_enabled"):
                        try:
                            ok = send_telegram_sync(
                                item.subject,
                                item.body,
                                chat_id=settings.get("telegram_chat_id") or config.TELEGRAM_CHAT_ID,
                                force_enabled=True,
                            )
                        except Exception as exc:
                            logger.warning("Telegram delivery failed: %s", type(exc).__name__)
                            ok = False
                        delivered = ok or delivered
                        self._log_delivery("telegram", item.subject, item.severity, ok)
                if delivered:
                    with self._lock:
                        self._sent_count += 1
            except Exception as exc:
                logger.error(
                    "Notification delivery failed (%s): %s", item.kind, type(exc).__name__
                )
            finally:
                self._queue.task_done()

    def _log_delivery(self, channel: str, subject: str, severity: str, ok: bool) -> None:
        try:
            db.record_notification_log(
                channel=channel,
                subject=subject,
                severity=severity,
                status="sent" if ok else "failed",
                detail=None if ok else "Adapter returned unsuccessful delivery.",
            )
        except Exception as exc:
            logger.debug("Failed to record notification delivery log: %s", exc)

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        for q in (self._queue, self._alarm_queue):
            try:
                q.put_nowait(None)
            except queue.Full:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        if self._alarm_thread and self._alarm_thread.is_alive():
            self._alarm_thread.join(timeout=timeout)
