"""Phase 4 Flask REST routes: RBAC users, cameras, zones, alerts, notifications, demo."""

from __future__ import annotations

import csv
import io
import os
import re
import threading
import time
from typing import Any, Callable

from flask import Flask, Response, jsonify, request, session

import config
import database as db
from sentinel import demo as demo_engine
from sentinel.crypto import CredentialKeyError
from sentinel.events import event_bus
from sentinel.notifier import send_test_notification
from sentinel.zones import test_camera_connection

_DEMO_STREAM_SEMAPHORE = threading.BoundedSemaphore(4)


_LEADING_WS_OR_BOM_RE = re.compile(r"^[\s\ufeff]+")


def _safe_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula/DDE prefixes (=, +, -, @, |, tab, CR, BOM) on CSV export."""
    text = str("" if value is None else value)
    if text and text[0] in ("=", "+", "-", "@", "|", "\t", "\r", "\ufeff"):
        return "'" + text
    stripped = _LEADING_WS_OR_BOM_RE.sub("", text)
    if stripped and stripped[0] in ("=", "+", "-", "@", "|"):
        return "'" + text
    return text


def _parse_bool_field(data: dict[str, Any], key: str, default: bool) -> bool:
    if key not in data:
        return default
    val = data[key]
    if not isinstance(val, bool):
        raise ValueError(f"{key} must be a boolean.")
    return val


def register_phase4_routes(
    flask_app: Flask,
    *,
    camera_manager: Any,
    audit_fn: Callable[..., None],
    require_roles_fn: Callable[..., tuple[Response, int] | None],
    current_actor_fn: Callable[[], str],
    current_role_fn: Callable[[], str],
    current_user_id_fn: Callable[[], int | None],
    allowed_cameras_scope_fn: Callable[[], list[str] | None],
    can_access_camera_fn: Callable[[str], bool],
    session_still_valid_fn: Callable[[str | None], bool],
    stream_semaphore: Any,
    make_stream_guard_fn: Callable[..., Callable[[], None]],
    send_video_file_fn: Callable[[str], Response],
) -> None:
    """Attach all Phase 4 routes to the hardened Sentinel AI Flask application."""

    # ── USER MANAGEMENT & RBAC (ADMIN ONLY) ──────────────────
    @flask_app.route("/api/users", methods=["GET"])
    def list_users_route():
        denied = require_roles_fn("admin")
        if denied:
            return denied
        users = db.list_users()
        return jsonify(
            {
                "users": users,
                "count": len(users),
                "primary_admin": config.ADMIN_ID,
                "roles": list(db.VALID_ROLES),
            }
        )

    @flask_app.route("/api/users", methods=["POST"])
    def create_user_route():
        denied = require_roles_fn("admin")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        try:
            is_active = _parse_bool_field(data, "is_active", True)
            created = db.create_user(
                username=data.get("username", ""),
                password=data.get("password", ""),
                role=data.get("role", "viewer"),
                is_active=is_active,
                allowed_cameras=data.get("allowed_cameras", []),
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        audit_fn(
            "user_create",
            "success",
            resource=f"/api/users/{created['id']}",
            detail=f"username={created['username']} role={created['role']}",
        )
        return jsonify({"status": "created", "user": created}), 201

    @flask_app.route("/api/users/<int:user_id>", methods=["PATCH"])
    def update_user_route(user_id: int):
        denied = require_roles_fn("admin")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400

        acting_uid = current_user_id_fn()
        if acting_uid is not None and acting_uid == user_id:
            if data.get("is_active") is False:
                return jsonify({"error": "Cannot deactivate your own active account."}), 400
            if "role" in data and str(data["role"]).strip().lower() != "admin":
                return (
                    jsonify({"error": "Cannot demote your own active administrator account."}),
                    400,
                )

        try:
            next_active = (
                _parse_bool_field(data, "is_active", True) if "is_active" in data else None
            )
            updated, sessions_revoked = db.update_user(
                user_id,
                role=data["role"] if "role" in data else None,
                is_active=next_active,
                allowed_cameras=data["allowed_cameras"] if "allowed_cameras" in data else None,
                password=data["password"] if ("password" in data and data["password"]) else None,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        if not updated:
            return jsonify({"error": "User not found"}), 404

        audit_fn(
            "user_update",
            "success",
            resource=f"/api/users/{user_id}",
            detail=(
                f"username={updated['username']} role={updated['role']} "
                f"active={updated['is_active']} sessions_revoked={sessions_revoked}"
            ),
        )
        return jsonify(
            {
                "status": "updated",
                "user": updated,
                "sessions_revoked": sessions_revoked,
            }
        )

    @flask_app.route("/api/users/<int:user_id>", methods=["DELETE"])
    def delete_user_route(user_id: int):
        denied = require_roles_fn("admin")
        if denied:
            return denied
        acting_uid = current_user_id_fn()
        if acting_uid is not None and acting_uid == user_id:
            return jsonify({"error": "Cannot delete your own active account."}), 400

        existing = db.get_user_by_id(user_id)
        if not existing:
            return jsonify({"error": "User not found"}), 404
        db.delete_user(user_id)
        audit_fn(
            "user_delete",
            "success",
            resource=f"/api/users/{user_id}",
            detail=f"username={existing['username']}",
        )
        return jsonify({"status": "deleted", "id": user_id})

    # ── ADVANCED CAMERA MANAGEMENT (ADMIN ONLY) ──────────────
    @flask_app.route("/api/cameras", methods=["POST"])
    def create_camera_route():
        denied = require_roles_fn("admin")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400

        name = str(data.get("name") or "").strip()
        if "settings" in data and data["settings"] is not None and not isinstance(
            data["settings"], dict
        ):
            return jsonify({"error": "settings must be a JSON object."}), 400

        try:
            cam_enabled = _parse_bool_field(data, "enabled", True)
            saved = db.upsert_camera_config(
                name=name,
                source=data.get("source"),
                camera_type=str(data.get("type") or data.get("camera_type") or "webcam"),
                settings=data.get("settings"),
                enabled=cam_enabled,
                only_create=True,
            )
        except FileExistsError as exc:
            return jsonify({"error": str(exc)}), 409
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except CredentialKeyError as exc:
            return jsonify({"error": str(exc)}), 503

        if camera_manager is not None:
            camera_manager.add_or_update_camera(saved["name"])

        event_bus.publish(
            "camera_status",
            {
                "camera_name": saved["name"],
                "enabled": saved["enabled"],
                "status": saved.get("status", "connecting"),
            },
        )
        audit_fn(
            "camera_create",
            "success",
            resource=f"/api/cameras/{saved['name']}",
            detail=f"type={saved.get('camera_type')} source={saved.get('source')}",
        )
        return jsonify({"status": "created", "camera": saved}), 201

    @flask_app.route("/api/cameras/<path:cam_name>", methods=["PUT", "PATCH"])
    def update_camera_route(cam_name: str):
        denied = require_roles_fn("admin")
        if denied:
            return denied
        decoded_name = cam_name.strip()
        existing = db.get_camera_by_name(decoded_name)
        if not existing:
            return jsonify({"error": "Camera not found"}), 404

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        if "settings" in data and data["settings"] is not None and not isinstance(
            data["settings"], dict
        ):
            return jsonify({"error": "settings must be a JSON object."}), 400

        new_name = str(data.get("name") or decoded_name).strip()
        new_type = str(
            data.get("type") or data.get("camera_type") or existing.get("camera_type") or "webcam"
        )
        incoming_source = data.get("source")
        incoming_str = "" if incoming_source is None else str(incoming_source).strip()
        existing_display = str(existing.get("source") or "").strip()
        preserving_source = (
            incoming_source is None
            or incoming_str == ""
            or incoming_str == existing_display
            or config.redact_camera_source(incoming_str).lower() == existing_display.lower()
            and "@" not in incoming_str
        )

        try:
            enabled = _parse_bool_field(data, "enabled", bool(existing["enabled"]))
            saved = db.upsert_camera_config(
                name=new_name,
                source=incoming_source,
                camera_type=new_type,
                settings=data.get("settings"),
                enabled=enabled,
                existing_name=decoded_name,
                preserve_existing_source=preserving_source,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except CredentialKeyError as exc:
            return jsonify({"error": str(exc)}), 503

        if camera_manager is not None:
            camera_manager.add_or_update_camera(saved["name"], old_name=decoded_name)

        event_bus.publish(
            "camera_status",
            {
                "camera_name": saved["name"],
                "enabled": saved["enabled"],
                "status": saved.get("status", "connecting"),
            },
        )
        audit_fn(
            "camera_update",
            "success",
            resource=f"/api/cameras/{saved['name']}",
            detail=f"type={saved.get('camera_type')} source={saved.get('source')}",
        )
        return jsonify({"status": "updated", "camera": saved})

    @flask_app.route("/api/cameras/<path:cam_name>", methods=["DELETE"])
    def delete_camera_route(cam_name: str):
        denied = require_roles_fn("admin")
        if denied:
            return denied
        decoded_name = cam_name.strip()
        if not db.delete_camera_config(decoded_name):
            return jsonify({"error": "Camera not found"}), 404
        if camera_manager is not None:
            camera_manager.remove_camera(decoded_name)
        audit_fn("camera_delete", "success", resource=f"/api/cameras/{decoded_name}")
        return jsonify({"status": "deleted", "camera_name": decoded_name})

    @flask_app.route("/api/cameras/test", methods=["POST"])
    def test_camera_route():
        denied = require_roles_fn("admin")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400

        source = data.get("source")
        cam_type = str(data.get("type") or data.get("camera_type") or "webcam")
        try:
            probe = test_camera_connection(source, cam_type, timeout_sec=3.0)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        audit_fn(
            "camera_test",
            "success" if probe["reachable"] else "unreachable",
            detail=f"type={probe['type']} source={probe['source']}",
        )
        return jsonify(probe)

    # ── DETECTION REGIONS & PRIVACY ZONES ────────────────────
    @flask_app.route("/api/zones", methods=["GET"])
    def list_zones_route():
        camera_filter = request.args.get("camera")
        scope = allowed_cameras_scope_fn()
        if camera_filter and scope is not None and camera_filter not in scope:
            return jsonify({"error": "Forbidden"}), 403
        zones = db.list_zones(camera_name=camera_filter, allowed_cameras=scope)
        return jsonify({"zones": zones, "count": len(zones)})

    @flask_app.route("/api/zones", methods=["POST"])
    def create_zone_route():
        denied = require_roles_fn("admin")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        try:
            zone_enabled = _parse_bool_field(data, "enabled", True)
            zone = db.create_zone(
                camera_name=data.get("camera_name", ""),
                name=data.get("name", ""),
                zone_type=data.get("zone_type", "roi"),
                points=data.get("points"),
                enabled=zone_enabled,
            )
        except LookupError as exc:
            return jsonify({"error": str(exc)}), 404
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        if camera_manager is not None:
            camera_manager.reload_camera_config(zone["camera_name"])
        audit_fn(
            "zone_create",
            "success",
            resource=f"/api/zones/{zone['id']}",
            detail=f"camera={zone['camera_name']} type={zone['zone_type']} name={zone['name']}",
        )
        return jsonify({"status": "created", "zone": zone}), 201

    @flask_app.route("/api/zones/<int:zone_id>", methods=["PATCH"])
    def update_zone_route(zone_id: int):
        denied = require_roles_fn("admin")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        try:
            zone_enabled = (
                _parse_bool_field(data, "enabled", True) if "enabled" in data else None
            )
            zone = db.update_zone(
                zone_id,
                name=data["name"] if "name" in data else None,
                zone_type=data["zone_type"] if "zone_type" in data else None,
                points=data["points"] if "points" in data else None,
                enabled=zone_enabled,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        if not zone:
            return jsonify({"error": "Zone not found"}), 404
        if camera_manager is not None:
            camera_manager.reload_camera_config(zone["camera_name"])
        audit_fn(
            "zone_update",
            "success",
            resource=f"/api/zones/{zone_id}",
            detail=(
                f"camera={zone['camera_name']} type={zone['zone_type']} "
                f"enabled={zone['enabled']}"
            ),
        )
        return jsonify({"status": "updated", "zone": zone})

    @flask_app.route("/api/zones/<int:zone_id>", methods=["DELETE"])
    def delete_zone_route(zone_id: int):
        denied = require_roles_fn("admin")
        if denied:
            return denied
        deleted, cam_name = db.delete_zone(zone_id)
        if not deleted:
            return jsonify({"error": "Zone not found"}), 404
        if camera_manager is not None and cam_name:
            camera_manager.reload_camera_config(cam_name)
        audit_fn(
            "zone_delete",
            "success",
            resource=f"/api/zones/{zone_id}",
            detail=f"camera={cam_name}",
        )
        return jsonify({"status": "deleted", "id": zone_id})

    # ── ADVANCED ALERT LIFECYCLE & EXPORT ────────────────────
    @flask_app.route("/api/alerts/<int:alert_id>/status", methods=["PATCH"])
    def update_alert_status_route(alert_id: int):
        denied = require_roles_fn("admin", "operator")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        try:
            updated = db.update_alert_status(
                alert_id,
                status=str(data.get("status") or ""),
                actor=current_actor_fn(),
                note=data.get("note"),
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not updated:
            return jsonify({"error": "Alert not found"}), 404

        event_bus.publish(
            "alert_updated",
            {
                "id": alert_id,
                "camera_name": updated["camera_name"],
                "status": updated.get("status", "acknowledged"),
                "reviewed_by": updated.get("reviewed_by"),
            },
        )
        audit_fn(
            "alert_status",
            "success",
            resource=f"/api/alerts/{alert_id}",
            detail=f"status={updated.get('status')}",
        )
        return jsonify({"status": "updated", "alert": updated})

    @flask_app.route("/api/alerts/<int:alert_id>/notes", methods=["POST"])
    def add_alert_note_route(alert_id: int):
        denied = require_roles_fn("admin", "operator")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        try:
            entry = db.add_alert_note(
                alert_id,
                actor=current_actor_fn(),
                note=str(data.get("note") or ""),
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not entry:
            return jsonify({"error": "Alert not found"}), 404

        audit_fn("alert_note", "success", resource=f"/api/alerts/{alert_id}")
        return jsonify({"status": "created", "entry": entry}), 201

    @flask_app.route("/api/alerts/<int:alert_id>/history", methods=["GET"])
    def get_alert_history_route(alert_id: int):
        alert = db.get_alert_by_id(alert_id)
        if not alert:
            return jsonify({"error": "Alert not found"}), 404
        if not can_access_camera_fn(str(alert.get("camera_name") or "")):
            return jsonify({"error": "Forbidden"}), 403
        history = db.get_alert_history(alert_id)
        return jsonify({"history": history, "count": len(history)})

    @flask_app.route("/api/alerts/bulk-acknowledge", methods=["POST"])
    def bulk_acknowledge_route():
        denied = require_roles_fn("admin", "operator")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("ids"), list):
            return jsonify({"error": "JSON object with list 'ids' required"}), 400
        count = db.bulk_acknowledge_alerts(
            data["ids"],
            actor=current_actor_fn(),
            note=data.get("note"),
        )
        audit_fn("alert_bulk_ack", "success", detail=f"updated={count}")
        return jsonify({"status": "acknowledged", "updated": count})

    @flask_app.route("/api/alerts/export", methods=["GET"])
    def export_alerts_route():
        scope = allowed_cameras_scope_fn()
        alerts, _total = db.query_alerts(
            limit=config.MAX_API_LIMIT,
            offset=0,
            severity=request.args.get("severity"),
            unacknowledged_only=request.args.get("unacknowledged", "false").lower() == "true",
            search=request.args.get("search"),
            camera_name=request.args.get("camera"),
            alert_type=request.args.get("type"),
            status=request.args.get("status"),
            date_from=request.args.get("from"),
            date_to=request.args.get("to"),
            allowed_cameras=scope,
        )
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "ID",
                "Timestamp",
                "Camera",
                "Label",
                "Type",
                "Severity",
                "Confidence",
                "Status",
                "Source",
                "Zone",
                "Reviewed By",
                "Resolution Note",
            ]
        )
        for item in alerts:
            writer.writerow(
                [
                    item.get("id"),
                    _safe_csv_cell(item.get("timestamp")),
                    _safe_csv_cell(item.get("camera_name")),
                    _safe_csv_cell(item.get("label")),
                    _safe_csv_cell(item.get("alert_type")),
                    _safe_csv_cell(item.get("severity")),
                    item.get("confidence"),
                    _safe_csv_cell(
                        item.get("status")
                        or ("acknowledged" if item.get("acknowledged") else "new")
                    ),
                    _safe_csv_cell(item.get("source_kind") or "ai_detection"),
                    _safe_csv_cell(item.get("zone_name") or ""),
                    _safe_csv_cell(item.get("reviewed_by") or ""),
                    _safe_csv_cell(item.get("resolution_note") or ""),
                ]
            )
        audit_fn("alerts_export", "success", detail=f"rows={len(alerts)}")
        return Response(
            buf.getvalue(),
            mimetype="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="sentinel-alerts-export.csv"',
                "Cache-Control": "no-store",
            },
        )

    # ── NOTIFICATION MANAGEMENT ──────────────────────────────
    @flask_app.route("/api/notifications/settings", methods=["GET"])
    def get_notification_settings_route():
        is_admin = current_role_fn() == "admin"
        settings = db.get_notification_settings()
        if not is_admin:
            # Redact destination addresses and bearer ntfy_topic for non-admin roles
            settings = {
                **settings,
                "email_receiver": "",
                "telegram_chat_id": "",
                "ntfy_url": "",
                "ntfy_topic": "",
            }
        return jsonify({"settings": settings, "can_edit": is_admin})

    @flask_app.route("/api/notifications/settings", methods=["PATCH"])
    def update_notification_settings_route():
        denied = require_roles_fn("admin")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        try:
            updated = db.update_notification_settings(data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        audit_fn(
            "notifications_update",
            "success",
            detail=(
                f"email={updated['email_enabled']} telegram={updated['telegram_enabled']} "
                f"ntfy={updated['ntfy_enabled']} min_sev={updated['min_severity']}"
            ),
        )
        return jsonify({"status": "updated", "settings": updated})

    @flask_app.route("/api/notifications/test", methods=["POST"])
    def test_notification_route():
        denied = require_roles_fn("admin")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        channel = str(data.get("channel") or "in_app")
        try:
            result = send_test_notification(channel)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        audit_fn(
            "notifications_test",
            "success" if result["ok"] else "failure",
            detail=f"channel={result['channel']}",
        )
        return jsonify(result)

    @flask_app.route("/api/notifications/logs", methods=["GET"])
    def list_notification_logs_route():
        denied = require_roles_fn("admin", "operator")
        if denied:
            return denied
        limit = request.args.get("limit", 50, type=int) or 50
        logs = db.get_notification_logs(limit=limit)
        return jsonify({"logs": logs, "count": len(logs)})

    # ── ISOLATED COLLEGE DEMONSTRATION MODE ──────────────────
    @flask_app.route("/api/demo/overview", methods=["GET"])
    def demo_overview_route():
        role_view = request.args.get("role", "admin")
        return jsonify(demo_engine.get_demo_overview(role_view=role_view))

    @flask_app.route("/api/demo/reset", methods=["POST"])
    def demo_reset_route():
        denied = require_roles_fn("admin", "operator")
        if denied:
            return denied
        overview = demo_engine.reset_demo_state()
        audit_fn("demo_reset", "success", detail="Reset isolated demo database")
        return jsonify({"status": "reset", **overview})

    @flask_app.route("/api/demo/simulate-event", methods=["POST"])
    def demo_simulate_route():
        denied = require_roles_fn("admin", "operator")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        cam_val = data.get("camera_name")
        lbl_val = data.get("label")
        sev_val = data.get("severity")
        created = demo_engine.simulate_demo_event(
            camera_name=cam_val if isinstance(cam_val, str) else None,
            label=lbl_val if isinstance(lbl_val, str) else "simulated_person",
            severity=sev_val if isinstance(sev_val, str) else "HIGH",
        )
        return jsonify({"status": "simulated", "alert": created, "simulated": True}), 201

    @flask_app.route("/api/demo/alerts/<int:alert_id>/status", methods=["PATCH"])
    def demo_alert_status_route(alert_id: int):
        denied = require_roles_fn("admin", "operator")
        if denied:
            return denied
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400
        raw_status = data.get("status")
        raw_note = data.get("note")
        if not isinstance(raw_status, str):
            return jsonify({"error": "status string required"}), 400
        try:
            updated = demo_engine.update_demo_alert_status(
                alert_id,
                status=raw_status,
                note=raw_note if isinstance(raw_note, str) else None,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not updated:
            return jsonify({"error": "Demo alert not found"}), 404
        return jsonify({"status": "updated", "alert": updated, "simulated": True})

    @flask_app.route("/api/demo/stream/<path:cam_name>", methods=["GET"])
    def demo_stream_route(cam_name: str):
        decoded = cam_name.strip()
        valid_names = {c["name"] for c in demo_engine.DEMO_CAMERAS}
        if decoded not in valid_names:
            return jsonify({"error": "Demo camera not found"}), 404

        if not _DEMO_STREAM_SEMAPHORE.acquire(blocking=False):
            return jsonify({"error": "Maximum concurrent demo stream viewers reached"}), 503

        sid = session.get("sid")
        check_interval = max(0.25, float(config.STREAM_SESSION_CHECK_INTERVAL_SEC))
        last_check = [0.0]
        released = [False]
        rel_lock = threading.Lock()

        def release_demo() -> None:
            with rel_lock:
                if released[0]:
                    return
                released[0] = True
            _DEMO_STREAM_SEMAPHORE.release()

        def is_active() -> bool:
            now = time.monotonic()
            if now - last_check[0] >= check_interval:
                last_check[0] = now
                return session_still_valid_fn(sid)
            return True

        def generate():
            try:
                yield from demo_engine.iter_demo_mjpeg(
                    decoded,
                    is_active_fn=is_active,
                    fps=5.0,
                )
            finally:
                release_demo()

        resp = Response(
            generate(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )
        resp.call_on_close(release_demo)
        return resp

    @flask_app.route("/api/demo/footage/<int:footage_id>", methods=["GET"])
    def demo_footage_route(footage_id: int):
        full_path = demo_engine.resolve_demo_footage_path(footage_id)
        if not full_path or not os.path.isfile(full_path):
            return jsonify({"error": "Demo recording not found"}), 404
        return send_video_file_fn(full_path)
