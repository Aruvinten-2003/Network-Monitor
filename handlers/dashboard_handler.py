"""Dashboard, settings, and health handlers backed by MongoDB."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import tornado.web

import config
from handlers import BaseHandler, JsonHandler, public_alert, public_device, range_start, record_event, utc_now


def _normalized_settings(value: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    allowed = set(config.DEFAULT_SETTINGS)
    result = dict(current)
    boolean_keys = {"auto_enable_devices", "browser_notifications", "email_notifications", "audit_changes"}
    integer_keys = {"poll_interval", "latency_warning", "packet_loss_warning", "cpu_warning", "memory_warning"}
    string_keys = {"metric_retention", "notification_email", "session_timeout", "audit_retention"}
    for key, item in value.items():
        if key not in allowed:
            continue
        if key in boolean_keys:
            result[key] = bool(item)
        elif key in integer_keys:
            result[key] = int(item)
        elif key in string_keys:
            result[key] = str(item).strip()[:320]
    result["poll_interval"] = max(10, min(3600, int(result["poll_interval"])))
    for key in ("packet_loss_warning", "cpu_warning", "memory_warning"):
        result[key] = max(1, min(100, int(result[key])))
    result["latency_warning"] = max(1, int(result["latency_warning"]))
    return result


async def load_application_settings(handler: BaseHandler) -> dict[str, Any]:
    document = await handler.db.settings.find_one({"key": "application"})
    settings = dict(config.DEFAULT_SETTINGS)
    if document and isinstance(document.get("value"), dict):
        settings.update(document["value"])
    return settings


class DashboardPageHandler(BaseHandler):
    @tornado.web.authenticated
    def get(self) -> None:
        self.render("dashboard.html")


class SettingsPageHandler(BaseHandler):
    @tornado.web.authenticated
    def get(self) -> None:
        self.render("settings.html")


class HealthHandler(JsonHandler):
    async def get(self) -> None:
        database = await self.db.health_check()
        healthy = bool(database.get("ok"))
        self.write_json(
            {
                "status": "ok" if healthy else "degraded",
                "service": "network-monitor",
                "database": database,
                "timestamp": utc_now(),
            },
            status=200 if healthy else 503,
        )


class DashboardApiHandler(JsonHandler):
    @tornado.web.authenticated
    async def get(self) -> None:
        device_documents = await self.db.devices.find({}).sort("name", 1).to_list(length=5000)
        devices = [public_device(device) for device in device_documents]
        alert_documents = await self.db.alerts.find({}).sort("opened_at", -1).limit(100).to_list(length=100)
        alerts = [public_alert(alert) for alert in alert_documents]
        events = await self.db.logs.find({}).sort("timestamp", -1).limit(20).to_list(length=20)

        start = range_start(self.get_query_argument("range", "1h"))
        metric_documents = await (
            self.db.metrics.find({"timestamp": {"$gte": start}})
            .sort("timestamp", -1)
            .limit(120)
            .to_list(length=120)
        )
        latency_points = [
            {"timestamp": item.get("timestamp"), "latency_ms": item.get("latency_ms")}
            for item in reversed(metric_documents)
            if item.get("latency_ms") is not None
            and str(item.get("method", "")).lower() in {"ping", "snmp"}
        ]

        online = sum(1 for device in devices if device.get("status") == "online")
        offline = sum(1 for device in devices if device.get("status") == "offline")
        enabled = sum(1 for device in devices if device.get("enabled", True))
        open_alerts = [alert for alert in alerts if alert.get("status") == "open"]
        availability = round((online / len(devices)) * 100, 1) if devices else 0.0
        self.write_json(
            {
                "summary": {
                    "total_devices": len(devices),
                    "enabled_devices": enabled,
                    "online_devices": online,
                    "offline_devices": offline,
                    "active_alerts": len(open_alerts),
                    "critical_alerts": sum(
                        1 for alert in open_alerts if alert.get("severity") == "critical"
                    ),
                    "availability_percent": availability,
                },
                "devices": devices,
                "alerts": alerts,
                "events": events,
                "metrics": {"latency": latency_points},
                "updated_at": utc_now(),
            }
        )


class SettingsApiHandler(JsonHandler):
    @tornado.web.authenticated
    async def get(self) -> None:
        self.write_json({"settings": await load_application_settings(self)})

    @tornado.web.authenticated
    async def put(self) -> None:
        current = await load_application_settings(self)
        settings = _normalized_settings(self.json_body, current)
        now = datetime.now(timezone.utc)
        await self.db.settings.update_one(
            {"key": "application"},
            {"$set": {"value": settings, "updated_at": now}},
            upsert=True,
        )
        await self.db.settings.update_one(
            {"key": "thresholds"},
            {"$set": {"value": config.monitoring_thresholds(settings), "updated_at": now}},
            upsert=True,
        )
        await record_event(
            self.db,
            "info",
            "Application settings updated",
            user_id=self.current_user,
        )
        await self.runtime.reschedule_all()
        self.write_json({"settings": settings})
