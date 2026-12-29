"""Detection regions, privacy masks, camera source validation, and schedules."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import ipaddress
import logging
import math
import re
import socket
import threading
import time
import urllib.parse
from typing import Any

import cv2
import numpy as np

import config

logger = logging.getLogger("sentinel.zones")
_PROBE_SEMAPHORE = threading.BoundedSemaphore(4)

ZONE_TYPES = ("roi", "restricted", "privacy_mask")
VALID_DETECTION_CATEGORIES = ("person", "vehicle", "animal", "object", "motion")
VEHICLE_CLASSES = frozenset({"bicycle", "car", "motorcycle", "bus", "truck"})
ANIMAL_CLASSES = frozenset({"bird", "cat", "dog", "horse", "sheep", "cow", "bear"})

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_CAMERA_NAME_RE = re.compile(r"^[A-Za-z0-9 _().-]{1,80}$")
_ZONE_NAME_RE = re.compile(r"^[A-Za-z0-9 _().-]{1,64}$")

DEFAULT_CAMERA_SETTINGS: dict[str, Any] = {
    "person_conf": float(config.PERSON_DETECTION_CONF),
    "general_conf": float(config.GENERAL_OBJECT_CONF),
    "motion_sensitivity": 0.5,
    "detection_categories": ["person", "vehicle", "object", "motion"],
    "reconnect_delay": float(config.CAMERA_RECONNECT_DELAY),
    "monitoring_schedule": {
        "enabled": False,
        "start": "00:00",
        "end": "23:59",
        "days": [0, 1, 2, 3, 4, 5, 6],
    },
    "recording_schedule": {
        "enabled": False,
        "start": "00:00",
        "end": "23:59",
        "days": [0, 1, 2, 3, 4, 5, 6],
    },
}


def validate_camera_name(name: Any) -> str:
    clean = str(name or "").strip()
    if not clean or not _CAMERA_NAME_RE.fullmatch(clean):
        raise ValueError(
            "Camera name must be 1-80 characters using letters, numbers, spaces, or _ . - ( )."
        )
    return clean


def validate_zone_name(name: Any) -> str:
    clean = str(name or "").strip()
    if not clean or not _ZONE_NAME_RE.fullmatch(clean):
        raise ValueError(
            "Zone name must be 1-64 characters using letters, numbers, spaces, or _ . - ( )."
        )
    return clean


def validate_zone_type(zone_type: Any) -> str:
    norm = str(zone_type or "").strip().lower()
    if norm not in ZONE_TYPES:
        raise ValueError(f"zone_type must be one of {', '.join(ZONE_TYPES)}.")
    return norm


def validate_polygon(points: Any) -> list[list[float]]:
    """Validate a normalized [0.0, 1.0] polygon with 3 to 24 vertices."""
    if not isinstance(points, list) or len(points) < 3 or len(points) > 24:
        raise ValueError("Polygon must contain between 3 and 24 vertices.")

    cleaned: list[list[float]] = []
    xs: list[float] = []
    ys: list[float] = []
    for pt in points:
        if isinstance(pt, dict):
            raw_x, raw_y = pt.get("x"), pt.get("y")
        elif isinstance(pt, (list, tuple)) and len(pt) == 2:
            raw_x, raw_y = pt[0], pt[1]
        else:
            raise ValueError("Each polygon vertex must be a [x, y] pair.")
        if isinstance(raw_x, bool) or isinstance(raw_y, bool):
            raise ValueError("Polygon coordinates must be numeric.")
        try:
            x = float(raw_x)
            y = float(raw_y)
        except (TypeError, ValueError) as exc:
            raise ValueError("Polygon coordinates must be numeric.") from exc
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("Polygon coordinates must be finite numbers.")
        if x < 0.0 or x > 1.0 or y < 0.0 or y > 1.0:
            raise ValueError("Polygon coordinates must be normalized between 0.0 and 1.0.")
        rx = round(x, 4)
        ry = round(y, 4)
        cleaned.append([rx, ry])
        xs.append(rx)
        ys.append(ry)

    if (max(xs) - min(xs)) < 0.01 or (max(ys) - min(ys)) < 0.01:
        raise ValueError("Polygon area is too small; draw a larger region.")
    return cleaned


def _denormalize_polygon(points: list[list[float]], width: int, height: int) -> np.ndarray:
    coords = [
        [
            max(0, min(width - 1, int(round(float(px) * width)))),
            max(0, min(height - 1, int(round(float(py) * height)))),
        ]
        for px, py in points
    ]
    return np.array(coords, dtype=np.int32).reshape((-1, 1, 2))


def apply_privacy_masks(frame: Any, zones: list[dict[str, Any]]) -> Any:
    """
    Apply all enabled privacy_mask polygons to a frame BEFORE any streaming,
    recording, snapshot, analytics, or external notification sees the pixels.
    Returns a fresh masked copy if any privacy mask is active.
    """
    if frame is None or not zones:
        return frame
    masks = [
        z
        for z in zones
        if z.get("enabled", True)
        and str(z.get("zone_type", "")).lower() == "privacy_mask"
        and isinstance(z.get("points"), list)
        and len(z["points"]) >= 3
    ]
    if not masks:
        return frame

    out = frame.copy()
    height, width = out.shape[:2]
    for zone in masks:
        poly = _denormalize_polygon(zone["points"], width, height)
        cv2.fillPoly(out, [poly], (14, 17, 22))
    return out


def point_in_polygon(nx: float, ny: float, polygon: list[list[float]]) -> bool:
    """Ray-casting point-in-polygon check in normalized [0.0, 1.0] coordinates."""
    if len(polygon) < 3:
        return False
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = float(polygon[i][0]), float(polygon[i][1])
        xj, yj = float(polygon[j][0]), float(polygon[j][1])
        # Treat exact vertex/edge hits conservatively as inside
        if abs(nx - xi) < 1e-6 and abs(ny - yi) < 1e-6:
            return True
        intersects = ((yi > ny) != (yj > ny)) and (
            nx < (xj - xi) * (ny - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def evaluate_detection_zones(
    bbox: tuple[int, int, int, int],
    frame_shape: tuple[int, ...],
    zones: list[dict[str, Any]],
) -> tuple[bool, str | None, bool]:
    """
    Evaluate a pixel bounding box against enabled camera zones.

    Returns (keep_detection, matched_zone_name, is_restricted_breach).
    - Detections centered inside an enabled privacy_mask are suppressed.
    - Detections inside an enabled restricted zone are kept and flagged as breach.
    - If one or more enabled roi zones exist, detections outside all ROIs are filtered out.
    """
    if not zones or len(frame_shape) < 2:
        return True, None, False

    height, width = int(frame_shape[0]), int(frame_shape[1])
    if width <= 0 or height <= 0:
        return True, None, False

    x1, y1, x2, y2 = bbox
    cx = max(0.0, min(1.0, ((x1 + x2) * 0.5) / width))
    cy = max(0.0, min(1.0, ((y1 + y2) * 0.5) / height))
    foot_y = max(0.0, min(1.0, float(y2) / height))

    enabled_zones = [
        z
        for z in zones
        if z.get("enabled", True)
        and isinstance(z.get("points"), list)
        and len(z["points"]) >= 3
    ]
    if not enabled_zones:
        return True, None, False

    for zone in enabled_zones:
        ztype = str(zone.get("zone_type", "")).lower()
        if ztype == "privacy_mask" and point_in_polygon(cx, cy, zone["points"]):
            return False, None, False

    for zone in enabled_zones:
        ztype = str(zone.get("zone_type", "")).lower()
        if ztype == "restricted":
            if point_in_polygon(cx, cy, zone["points"]) or point_in_polygon(
                cx, foot_y, zone["points"]
            ):
                return True, str(zone.get("name") or "Restricted Zone"), True

    roi_zones = [
        z for z in enabled_zones if str(z.get("zone_type", "")).lower() == "roi"
    ]
    if roi_zones:
        for zone in roi_zones:
            if point_in_polygon(cx, cy, zone["points"]) or point_in_polygon(
                cx, foot_y, zone["points"]
            ):
                return True, str(zone.get("name") or "ROI"), False
        return False, None, False

    return True, None, False


def draw_zone_overlays(frame: Any, zones: list[dict[str, Any]]) -> Any:
    """Draw subtle surveillance zone outlines on stream frames."""
    if frame is None or not zones:
        return frame
    height, width = frame.shape[:2]
    for zone in zones:
        if not zone.get("enabled", True):
            continue
        pts = zone.get("points")
        if not isinstance(pts, list) or len(pts) < 3:
            continue
        poly = _denormalize_polygon(pts, width, height)
        ztype = str(zone.get("zone_type", "roi")).lower()
        name = str(zone.get("name") or ztype.upper())[:28]

        if ztype == "privacy_mask":
            color = (72, 82, 96)
            label = f"MASK: {name}"
        elif ztype == "restricted":
            color = (68, 68, 239)
            label = f"RESTRICTED: {name}"
        else:
            color = (232, 165, 59)
            label = f"ROI: {name}"

        cv2.polylines(frame, [poly], isClosed=True, color=color, thickness=2)
        anchor_x = int(poly[0][0][0])
        anchor_y = max(48, int(poly[0][0][1]) - 6)
        cv2.putText(
            frame,
            label,
            (anchor_x + 2, anchor_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.44,
            color,
            1,
            cv2.LINE_AA,
        )
    return frame


def classify_detection_category(label: str) -> str:
    norm = (label or "").strip().lower()
    if norm == "person":
        return "person"
    if norm in VEHICLE_CLASSES:
        return "vehicle"
    if norm in ANIMAL_CLASSES:
        return "animal"
    if norm == "motion":
        return "motion"
    return "object"


_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_BLOCKED_EXACT_IPS = frozenset(
    {
        ipaddress.ip_address("fd00:ec2::254"),  # AWS IPv6 IMDS
    }
)
_OBFUSCATED_IPV4_RE = re.compile(
    r"^(?:0x[0-9a-f]+|0[0-7]*|[0-9]+)(?:\.(?:0x[0-9a-f]+|0[0-7]*|[0-9]+)){0,3}$",
    re.IGNORECASE,
)


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Block loopback, metadata, CGNAT, reserved, 6to4/Teredo, scope-ID, and multicast IPs."""
    if getattr(ip_obj, "scope_id", None):
        return True
    if ip_obj in _BLOCKED_EXACT_IPS:
        return True
    if (
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_unspecified
        or ip_obj.is_multicast
        or ip_obj.is_reserved
    ):
        return True
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None and _is_disallowed_ip(ip_obj.ipv4_mapped):
            return True
        if ip_obj.sixtofour is not None and _is_disallowed_ip(ip_obj.sixtofour):
            return True
        if ip_obj.teredo is not None:
            server_ip, client_ip = ip_obj.teredo
            if _is_disallowed_ip(server_ip) or _is_disallowed_ip(client_ip):
                return True
    return False


def _parse_ip_or_reject_obfuscated(
    host: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse canonical IPv4/IPv6 literal or reject zone IDs and obfuscated IPv4 forms."""
    if "%" in host:
        raise ValueError("IPv6 zone/scope identifiers are not allowed.")
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        if _OBFUSCATED_IPV4_RE.fullmatch(host):
            raise ValueError("Non-canonical or obfuscated IP literals are not allowed.") from None
        return None


def pin_rtsp_url_to_ip(raw_url: str, pinned_ip: str | None) -> str:
    """Rewrite plain rtsp:// hostname to its pre-validated IP to close FFmpeg DNS-rebinding TOCTOU.

    Leaves rtsps:// unchanged so TLS SNI and hostname certificate verification continue to work.
    """
    if not pinned_ip or "://" not in raw_url:
        return raw_url
    scheme_sep = raw_url.index("://")
    scheme = raw_url[:scheme_sep].lower()
    if scheme != "rtsp":
        return raw_url
    rest = raw_url[scheme_sep + 3 :]
    slash_idx = rest.find("/")
    authority = rest if slash_idx == -1 else rest[:slash_idx]
    suffix = "" if slash_idx == -1 else rest[slash_idx:]
    userinfo = ""
    hostport = authority
    if "@" in authority:
        userinfo, hostport = authority.rsplit("@", 1)
        userinfo = f"{userinfo}@"
    port_part = ""
    if hostport.startswith("["):
        end_bracket = hostport.find("]")
        if end_bracket != -1:
            port_part = hostport[end_bracket + 1 :]
    elif ":" in hostport:
        _, port_num = hostport.rsplit(":", 1)
        port_part = f":{port_num}"
    formatted_ip = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    return f"{raw_url[:scheme_sep]}://{userinfo}{formatted_ip}{port_part}{suffix}"


def _validated_port(parsed: urllib.parse.ParseResult, default_port: int, label: str) -> int:
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"{label} port must be between 1 and 65535.") from exc
    if port is None:
        return default_port
    if not (1 <= port <= 65535):
        raise ValueError(f"{label} port must be between 1 and 65535.")
    return int(port)


def resolve_https_webhook_target(
    url: str,
    *,
    resolve_dns: bool = True,
    fail_on_dns_error: bool = True,
) -> tuple[str, str, int, list[str]]:
    """Validate an HTTPS outbound notification URL and return (url, host, port, pinned_ips)."""
    raw = str(url or "").strip()
    if not raw or any(ord(ch) < 32 or ch == " " for ch in raw):
        raise ValueError("Webhook URL contains invalid characters.")
    parsed = urllib.parse.urlparse(raw)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or "@" in (parsed.path or "")
    ):
        raise ValueError("Webhook URL must be a clean https:// URL without embedded credentials.")
    port = _validated_port(parsed, 443, "Webhook")
    host = parsed.hostname.strip().lower().rstrip(".")
    if host in ("localhost", "localhost.localdomain", "metadata.google.internal"):
        raise ValueError("Webhook destination host is not allowed.")
    ip_obj = _parse_ip_or_reject_obfuscated(host)
    pinned_ips: list[str] = []
    if ip_obj is not None:
        if _is_disallowed_ip(ip_obj) or ip_obj.is_private:
            raise ValueError("Webhook destination IP is restricted.")
        pinned_ips = [str(ip_obj)]
    elif resolve_dns:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            for _fam, _type, _proto, _canon, sockaddr in infos:
                resolved_ip = ipaddress.ip_address(sockaddr[0])
                if _is_disallowed_ip(resolved_ip) or resolved_ip.is_private:
                    raise ValueError("Webhook hostname resolves to a restricted address.")
                ip_str = str(resolved_ip)
                if ip_str not in pinned_ips:
                    pinned_ips.append(ip_str)
            if not pinned_ips and fail_on_dns_error:
                raise ValueError("Webhook hostname could not be resolved.")
        except socket.gaierror as exc:
            if fail_on_dns_error:
                raise ValueError("Webhook hostname could not be resolved.") from exc
    return raw, host, port, pinned_ips


def validate_https_webhook_url(
    url: str,
    *,
    resolve_dns: bool = True,
    fail_on_dns_error: bool = False,
) -> str:
    """Validate an HTTPS outbound notification URL and block loopback/metadata/internal SSRF."""
    validated, _host, _port, _pinned = resolve_https_webhook_target(
        url,
        resolve_dns=resolve_dns,
        fail_on_dns_error=fail_on_dns_error,
    )
    return validated


def resolve_camera_target(
    source: Any,
    camera_type: str = "webcam",
    *,
    resolve_dns: bool = True,
    fail_on_dns_error: bool = False,
) -> tuple[int | str, str, list[str]]:
    """Validate camera source and return (validated_source, normalized_type, pinned_ips)."""
    norm_type = str(camera_type or "webcam").strip().lower()
    if norm_type not in ("webcam", "rtsp"):
        raise ValueError("Camera type must be 'webcam' or 'rtsp'.")

    raw = str(source if source is not None else "").strip()
    if not raw:
        raise ValueError("Camera source is required.")

    if norm_type == "webcam":
        try:
            idx = int(raw)
        except ValueError as exc:
            raise ValueError("Webcam source must be a device index between 0 and 15.") from exc
        if idx < 0 or idx > 15:
            raise ValueError("Webcam device index must be between 0 and 15.")
        return idx, "webcam", []

    # RTSP / RTSPS validation
    if any(ord(ch) < 32 or ch == " " for ch in raw):
        raise ValueError("RTSP URL contains invalid whitespace or control characters.")

    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() not in ("rtsp", "rtsps"):
        raise ValueError("Network cameras must use an rtsp:// or rtsps:// URL.")
    if not parsed.hostname:
        raise ValueError("RTSP URL must include a valid hostname or IP address.")
    if (
        "@" in (parsed.path or "")
        or "@" in (parsed.query or "")
        or "@" in (parsed.fragment or "")
    ):
        raise ValueError(
            "RTSP URL contains unencoded '@' outside credentials; "
            "percent-encode special characters in username/password."
        )

    host = parsed.hostname.strip().lower().rstrip(".")
    if host in ("localhost", "localhost.localdomain", "metadata.google.internal"):
        raise ValueError("RTSP destination host is not allowed.")

    default_port = 322 if parsed.scheme.lower() == "rtsps" else 554
    port = _validated_port(parsed, default_port, "RTSP")

    ip_obj = _parse_ip_or_reject_obfuscated(host)
    pinned_ips: list[str] = []
    if ip_obj is not None:
        if _is_disallowed_ip(ip_obj):
            raise ValueError(
                "RTSP destination IP is restricted (loopback, link-local, or multicast)."
            )
        pinned_ips = [str(ip_obj)]
    elif resolve_dns:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            for _fam, _type, _proto, _canon, sockaddr in infos:
                resolved_ip = ipaddress.ip_address(sockaddr[0])
                if _is_disallowed_ip(resolved_ip):
                    raise ValueError("RTSP hostname resolves to a restricted address.")
                ip_str = str(resolved_ip)
                if ip_str not in pinned_ips:
                    pinned_ips.append(ip_str)
            if not pinned_ips and fail_on_dns_error:
                raise ValueError("RTSP hostname could not be resolved.")
        except socket.gaierror as exc:
            if fail_on_dns_error:
                raise ValueError("RTSP hostname could not be resolved.") from exc

    return raw, "rtsp", pinned_ips


def validate_camera_source(
    source: Any,
    camera_type: str = "webcam",
    *,
    resolve_dns: bool = True,
    fail_on_dns_error: bool = False,
) -> tuple[int | str, str]:
    """
    Validate a USB webcam index (0..15) or RTSP/RTSPS URL while preventing SSRF
    and local file access (blocks file://, http://, metadata IPs, loopback).
    Returns (validated_source, normalized_type).
    """
    validated, norm_type, _pinned = resolve_camera_target(
        source,
        camera_type,
        resolve_dns=resolve_dns,
        fail_on_dns_error=fail_on_dns_error,
    )
    return validated, norm_type


def _validate_schedule(raw: Any, fallback: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return deepcopy(fallback)
    raw_enabled = raw.get("enabled", fallback["enabled"])
    if not isinstance(raw_enabled, bool):
        raise ValueError("Schedule enabled must be a boolean.")
    enabled = raw_enabled
    start = str(raw.get("start", fallback["start"])).strip()
    end = str(raw.get("end", fallback["end"])).strip()
    if not _HHMM_RE.fullmatch(start) or not _HHMM_RE.fullmatch(end):
        raise ValueError("Schedule start and end times must use HH:MM 24-hour format.")
    raw_days = raw.get("days", fallback["days"])
    if not isinstance(raw_days, list):
        raise ValueError("Schedule days must be a list of weekday indices (0=Mon .. 6=Sun).")
    days: list[int] = []
    for item in raw_days:
        if isinstance(item, bool):
            raise ValueError("Schedule days must be integers 0..6.")
        try:
            d = int(item)
        except (TypeError, ValueError) as exc:
            raise ValueError("Schedule days must be integers 0..6.") from exc
        if d < 0 or d > 6:
            raise ValueError("Schedule days must be between 0 (Mon) and 6 (Sun).")
        if d not in days:
            days.append(d)
    days.sort()
    return {
        "enabled": enabled,
        "start": start,
        "end": end,
        "days": days or [0, 1, 2, 3, 4, 5, 6],
    }


def validate_camera_settings(raw: Any, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and merge per-camera detection, motion, reconnect, and schedule settings."""
    base = deepcopy(DEFAULT_CAMERA_SETTINGS)
    if isinstance(existing, dict):
        base.update(deepcopy(existing))
    if not isinstance(raw, dict):
        return base

    def _float_bound(key: str, low: float, high: float) -> float:
        val = raw.get(key, base[key])
        if isinstance(val, bool):
            raise ValueError(f"{key} must be a number.")
        try:
            parsed = float(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} must be a number.") from exc
        if not math.isfinite(parsed) or parsed < low or parsed > high:
            raise ValueError(f"{key} must be between {low} and {high}.")
        return round(parsed, 2)

    person_conf = _float_bound("person_conf", 0.10, 0.95)
    general_conf = _float_bound("general_conf", 0.10, 0.95)
    motion_sensitivity = _float_bound("motion_sensitivity", 0.10, 1.00)
    reconnect_delay = _float_bound("reconnect_delay", 0.50, 30.00)

    raw_cats = raw.get("detection_categories", base["detection_categories"])
    if not isinstance(raw_cats, list):
        raise ValueError("detection_categories must be a list.")
    categories: list[str] = []
    for item in raw_cats:
        norm = str(item or "").strip().lower()
        if norm not in VALID_DETECTION_CATEGORIES:
            opts = ", ".join(VALID_DETECTION_CATEGORIES)
            raise ValueError(f"Invalid detection category {norm!r}; valid options: {opts}.")
        if norm not in categories:
            categories.append(norm)

    monitoring_schedule = _validate_schedule(
        raw.get("monitoring_schedule"), base["monitoring_schedule"]
    )
    recording_schedule = _validate_schedule(
        raw.get("recording_schedule"), base["recording_schedule"]
    )

    return {
        "person_conf": person_conf,
        "general_conf": general_conf,
        "motion_sensitivity": motion_sensitivity,
        "detection_categories": categories,
        "reconnect_delay": reconnect_delay,
        "monitoring_schedule": monitoring_schedule,
        "recording_schedule": recording_schedule,
    }


def is_schedule_active(schedule: dict[str, Any] | None, now: datetime | None = None) -> bool:
    """Return True if a monitoring or recording schedule permits activity at `now`."""
    if not isinstance(schedule, dict) or not schedule.get("enabled"):
        return True
    current = now or datetime.now()
    days = schedule.get("days")

    start = str(schedule.get("start") or "00:00")
    end = str(schedule.get("end") or "23:59")
    m_start = _HHMM_RE.fullmatch(start)
    m_end = _HHMM_RE.fullmatch(end)
    if not m_start or not m_end:
        return True

    cur_min = current.hour * 60 + current.minute
    start_min = int(m_start.group(1)) * 60 + int(m_start.group(2))
    end_min = int(m_end.group(1)) * 60 + int(m_end.group(2))

    if start_min <= end_min:
        if isinstance(days, list) and days and current.weekday() not in days:
            return False
        return start_min <= cur_min <= end_min
    # Overnight wrap-around schedule (e.g., 22:00 -> 06:00)
    if cur_min >= start_min:
        return not (isinstance(days, list) and days and current.weekday() not in days)
    if cur_min <= end_min:
        prev_day = (current.weekday() - 1) % 7
        return not (isinstance(days, list) and days and prev_day not in days)
    return False


def test_camera_connection(
    source: int | str,
    camera_type: str = "webcam",
    timeout_sec: float = 3.0,
) -> dict[str, Any]:
    """
    Probe a validated camera source within a bounded timeout and concurrency cap.
    Never echoes raw RTSP credentials in messages.
    """
    norm_kind = str(camera_type or "webcam").strip().lower()
    validated_source, norm_type, pinned_ips = resolve_camera_target(
        source,
        norm_kind,
        resolve_dns=(norm_kind == "rtsp"),
        fail_on_dns_error=(norm_kind == "rtsp"),
    )
    safe_source = config.redact_camera_source(validated_source)
    bounded_timeout = max(0.5, min(float(timeout_sec), 6.0))
    started = time.perf_counter()
    capture_target: int | str = validated_source

    # Fast bounded TCP reachability pre-check iterating all validated IPs (dual-stack safe)
    if norm_type == "rtsp":
        parsed = urllib.parse.urlparse(str(validated_source))
        port = parsed.port or (322 if parsed.scheme.lower() == "rtsps" else 554)
        candidates = pinned_ips or [(parsed.hostname or "").strip()]
        reachable_ip: str | None = None
        for candidate_ip in candidates:
            if not candidate_ip:
                continue
            try:
                with socket.create_connection(
                    (candidate_ip, port), timeout=min(bounded_timeout, 2.5)
                ):
                    reachable_ip = candidate_ip
                    break
            except OSError:
                continue
        if reachable_ip is None:
            return {
                "reachable": False,
                "source": safe_source,
                "type": norm_type,
                "width": 0,
                "height": 0,
                "latency_ms": int(round((time.perf_counter() - started) * 1000)),
                "message": "Unable to reach RTSP host/port within timeout.",
            }
        capture_target = pin_rtsp_url_to_ip(str(validated_source), reachable_ip)

    if not _PROBE_SEMAPHORE.acquire(blocking=False):
        return {
            "reachable": False,
            "source": safe_source,
            "type": norm_type,
            "width": 0,
            "height": 0,
            "latency_ms": 0,
            "message": "Too many camera connection tests running concurrently. Try again shortly.",
        }

    lock = threading.Lock()
    state: dict[str, Any] = {
        "reachable": False,
        "width": 0,
        "height": 0,
        "message": "Connection test timed out.",
    }

    def _probe() -> None:
        cap = None
        local_reachable = False
        local_w = 0
        local_h = 0
        local_msg = "Camera connection probe failed."
        try:
            open_to = getattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC", None)
            read_to = getattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC", None)
            ms = max(500, int(bounded_timeout * 1000))
            if norm_type == "rtsp" and open_to is not None and read_to is not None:
                try:
                    cap = cv2.VideoCapture(
                        capture_target,
                        cv2.CAP_FFMPEG,
                        [open_to, ms, read_to, ms],
                    )
                except TypeError:
                    cap = cv2.VideoCapture(capture_target)
            else:
                cap = cv2.VideoCapture(capture_target)
            if open_to is not None:
                cap.set(open_to, ms)
            if read_to is not None:
                cap.set(read_to, ms)
            if not cap.isOpened():
                local_msg = "Unable to open camera source."
            else:
                ok, frame = cap.read()
                if ok and frame is not None:
                    h, w = frame.shape[:2]
                    local_reachable = True
                    local_w = int(w)
                    local_h = int(h)
                    local_msg = f"Connected ({w}x{h} frame received)."
                else:
                    local_msg = "Camera opened, but no frame was returned."
        except Exception:
            local_msg = "Camera connection probe failed."
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception as rel_exc:
                    logger.debug("Camera probe release error: %s", rel_exc)
            with lock:
                state["reachable"] = local_reachable
                state["width"] = local_w
                state["height"] = local_h
                state["message"] = local_msg
            _PROBE_SEMAPHORE.release()

    worker = threading.Thread(target=_probe, name="sentinel-cam-probe", daemon=True)
    worker.start()
    worker.join(timeout=max(0.5, min(float(timeout_sec), 6.0)))
    with lock:
        snapshot = dict(state)
    return {
        "reachable": snapshot["reachable"],
        "source": safe_source,
        "type": norm_type,
        "width": snapshot["width"],
        "height": snapshot["height"],
        "latency_ms": int(round((time.perf_counter() - started) * 1000)),
        "message": snapshot["message"],
    }
