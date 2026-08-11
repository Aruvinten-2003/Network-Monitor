"""Shared Tornado handler helpers."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import tornado.web
from bson import ObjectId

from database import MongoDatabase, serialize_document


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def mongo_identifier(value: str | ObjectId) -> str | ObjectId:
    if isinstance(value, ObjectId):
        return value
    return ObjectId(value) if ObjectId.is_valid(value) else value


def range_start(value: str) -> datetime:
    delta = {"1h": timedelta(hours=1), "24h": timedelta(days=1), "7d": timedelta(days=7)}.get(
        value,
        timedelta(hours=1),
    )
    return utc_now() - delta


def _format_uptime(seconds: Any) -> str | None:
    try:
        total = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return None
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _ = divmod(remainder, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def public_device(device: dict[str, Any]) -> dict[str, Any]:
    serialized = serialize_document(device)
    public = {key: value for key, value in serialized.items() if not key.startswith("_")}
    public["id"] = str(serialized.get("_id", serialized.get("id", "")))
    public["methods"] = list(public.get("methods", public.get("monitoring_methods", [])) or [])
    status = str(public.get("status", "unknown")).lower()
    public["status"] = {"up": "online", "down": "offline", "error": "offline"}.get(status, status)
    if "last_checked" not in public and "last_checked_at" in public:
        public["last_checked"] = public["last_checked_at"]
    latest = public.get("latest_metrics") if isinstance(public.get("latest_metrics"), dict) else {}
    for key in ("packet_loss", "cpu_percent", "memory_percent", "disk_percent"):
        if key not in public and key in latest:
            public[key] = latest[key]
    uptime_seconds = public.get("uptime_seconds", latest.get("uptime_seconds"))
    if uptime_seconds is not None:
        public["uptime_seconds"] = uptime_seconds
        public["uptime"] = _format_uptime(uptime_seconds)
    return public


def public_alert(alert: dict[str, Any]) -> dict[str, Any]:
    serialized = serialize_document(alert)
    serialized["id"] = str(serialized.get("_id", serialized.get("id", "")))
    return serialized


async def record_event(
    db: MongoDatabase,
    event_type: str,
    message: str,
    *,
    device_id: str | ObjectId | None = None,
    device_name: str | None = None,
    user_id: str | ObjectId | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    event: dict[str, Any] = {
        "type": event_type,
        "message": message,
        "timestamp": utc_now(),
        "created_at": utc_now(),
    }
    optional = {
        "device_id": mongo_identifier(device_id) if device_id is not None else None,
        "device_name": device_name,
        "user_id": mongo_identifier(user_id) if user_id is not None else None,
        "details": details,
    }
    event.update({key: value for key, value in optional.items() if value is not None})
    await db.logs.insert_one(event)


class BaseHandler(tornado.web.RequestHandler):
    def prepare(self) -> None:
        if self.request.method == "GET" and not self.request.path.startswith("/api/"):
            _ = self.xsrf_token

    @property
    def app_state(self) -> dict[str, Any]:
        return self.settings["app_state"]

    @property
    def db(self) -> MongoDatabase:
        return self.settings["database"]

    @property
    def services(self) -> dict[str, Any]:
        return self.settings["services"]

    @property
    def runtime(self) -> Any:
        return self.settings["runtime"]

    def get_current_user(self) -> str | None:
        value = self.get_secure_cookie("network_monitor_user")
        return value.decode("utf-8") if value else None


class JsonHandler(BaseHandler):
    def prepare(self) -> None:
        super().prepare()
        self.json_body: dict[str, Any] = {}
        if not self.request.body:
            return
        content_type = self.request.headers.get("Content-Type", "")
        if "application/json" not in content_type:
            raise tornado.web.HTTPError(415, reason="Content-Type must be application/json")
        try:
            parsed = json.loads(self.request.body)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise tornado.web.HTTPError(400, reason="Request body must be valid JSON") from error
        if not isinstance(parsed, dict):
            raise tornado.web.HTTPError(400, reason="JSON request body must be an object")
        self.json_body = parsed

    def write_json(self, payload: Any, status: int = 200) -> None:
        self.set_status(status)
        self.set_header("Content-Type", "application/json; charset=UTF-8")
        self.finish(json.dumps(serialize_document(payload), ensure_ascii=False))

    def write_error(self, status_code: int, **kwargs: Any) -> None:
        reason = self._reason or "Request failed"
        self.set_header("Content-Type", "application/json; charset=UTF-8")
        self.finish(json.dumps({"error": reason, "status": status_code}))
