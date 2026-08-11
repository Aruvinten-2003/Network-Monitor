"""Network Monitor Tornado application entry point."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import tornado.httpserver
import tornado.web

import config
from database import MongoDatabase, close_mongodb, connect_to_mongodb
from handlers.agent_handler import AgentMetricsApiHandler
from handlers.alert_handler import AlertStatusApiHandler, AlertsApiHandler, AlertsPageHandler
from handlers.auth_handler import LoginHandler, LogoutHandler
from handlers.dashboard_handler import DashboardApiHandler, DashboardPageHandler, HealthHandler, SettingsApiHandler, SettingsPageHandler
from handlers.device_handler import DeviceCheckApiHandler, DeviceCollectionApiHandler, DeviceDetailPageHandler, DeviceItemApiHandler, DevicesPageHandler
from handlers.websocket_handler import StatusWebSocketHandler, broadcast
from monitoring import PingMonitor, SNMPMonitor
from services import AlertService, AuthService, MonitoringService, ReportService


BASE_DIR = Path(__file__).resolve().parent


def initial_state() -> dict[str, Any]:
    return {"websockets": set()}


class ApplicationRuntime:
    """Own scheduled checks and short-lived background operations."""

    def __init__(self, db: MongoDatabase, monitoring: MonitoringService) -> None:
        self.db = db
        self.monitoring = monitoring
        self.background_tasks: set[asyncio.Task[Any]] = set()

    def track_task(self, task: asyncio.Task[Any]) -> None:
        self.background_tasks.add(task)
        task.add_done_callback(self.background_tasks.discard)

    async def reschedule_device(self, device: Mapping[str, Any]) -> None:
        device_id = str(device["_id"])
        await self.monitoring.cancel_all_for_device(device_id)
        if not device.get("enabled", True):
            return
        interval_value = device.get("poll_interval")
        if interval_value is None:
            settings_document = await self.db.settings.find_one({"key": "application"})
            application_settings = settings_document.get("value", {}) if settings_document else {}
            interval_value = application_settings.get(
                "poll_interval",
                config.DEFAULT_SETTINGS["poll_interval"],
            )
        interval = float(interval_value)
        for method in device.get("methods", []):
            if method in self.monitoring.adapters:
                self.monitoring.schedule_device(device_id, method, interval)

    async def reschedule_all(self) -> None:
        devices = await self.db.devices.find({"enabled": {"$ne": False}}).to_list(length=5000)
        for device in devices:
            await self.reschedule_device(device)

    async def shutdown(self) -> None:
        for task in list(self.background_tasks):
            task.cancel()
        if self.background_tasks:
            await asyncio.gather(*self.background_tasks, return_exceptions=True)
        self.background_tasks.clear()
        await self.monitoring.shutdown()


async def ensure_default_settings(db: MongoDatabase) -> None:
    now = datetime.now(timezone.utc)
    await db.settings.update_one(
        {"key": "application"},
        {"$setOnInsert": {"value": dict(config.DEFAULT_SETTINGS), "created_at": now}},
        upsert=True,
    )
    document = await db.settings.find_one({"key": "application"})
    settings = dict(config.DEFAULT_SETTINGS)
    if document and isinstance(document.get("value"), dict):
        settings.update(document["value"])
    await db.settings.update_one(
        {"key": "thresholds"},
        {"$set": {"value": config.monitoring_thresholds(settings), "updated_at": now}},
        upsert=True,
    )


def make_app(
    *,
    database: MongoDatabase,
    services: dict[str, Any],
    runtime: ApplicationRuntime,
    app_state: dict[str, Any] | None = None,
) -> tornado.web.Application:
    state = app_state or initial_state()
    return tornado.web.Application(
        [
            (r"/", DashboardPageHandler),
            (r"/login", LoginHandler),
            (r"/logout", LogoutHandler),
            (r"/devices", DevicesPageHandler),
            (r"/devices/([^/]+)", DeviceDetailPageHandler),
            (r"/alerts", AlertsPageHandler),
            (r"/settings", SettingsPageHandler),
            (r"/api/health", HealthHandler),
            (r"/api/dashboard", DashboardApiHandler),
            (r"/api/devices", DeviceCollectionApiHandler),
            (r"/api/devices/([^/]+)/check", DeviceCheckApiHandler),
            (r"/api/devices/([^/]+)", DeviceItemApiHandler),
            (r"/api/alerts", AlertsApiHandler),
            (r"/api/alerts/status", AlertStatusApiHandler),
            (r"/api/settings", SettingsApiHandler),
            (r"/api/agent/metrics", AgentMetricsApiHandler),
            (r"/ws/status", StatusWebSocketHandler),
        ],
        app_state=state,
        database=database,
        services=services,
        runtime=runtime,
        agent_api_token=config.AGENT_API_TOKEN,
        template_path=str(BASE_DIR / "templates"),
        static_path=str(BASE_DIR / "static"),
        cookie_secret=config.COOKIE_SECRET,
        xsrf_cookies=True,
        login_url="/login",
        debug=config.DEBUG,
        autoreload=config.DEBUG,
        compress_response=True,
    )


async def main() -> None:
    db = await connect_to_mongodb()
    if db is None:
        raise RuntimeError("MongoDB must be enabled for the wired Network Monitor application")
    await ensure_default_settings(db)

    state = initial_state()
    publish = lambda event: broadcast(state, event)
    snmp = SNMPMonitor(
        community=config.SNMP_COMMUNITY,
        port=config.SNMP_PORT,
        timeout_seconds=config.SNMP_TIMEOUT_SECONDS,
        retries=config.SNMP_RETRIES,
    )
    alerts = AlertService(db, publish_event=publish)
    monitoring = MonitoringService(
        db,
        alerts,
        adapters={
            "ping": PingMonitor(
                timeout_seconds=config.PING_TIMEOUT_SECONDS,
                packet_count=config.PING_PACKET_COUNT,
            ),
            "snmp": snmp,
        },
        publish_event=publish,
    )
    runtime = ApplicationRuntime(db, monitoring)
    services = {
        "auth": AuthService(db),
        "alerts": alerts,
        "monitoring": monitoring,
        "reports": ReportService(db),
    }
    app = make_app(database=db, services=services, runtime=runtime, app_state=state)
    server = app.listen(config.APP_PORT, address=config.APP_HOST)
    await runtime.reschedule_all()
    print(f"Network Monitor running at http://{config.APP_HOST}:{config.APP_PORT}", flush=True)
    print("Press Ctrl+C to stop the server.", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        server.stop()
        await runtime.shutdown()
        snmp.close()
        await close_mongodb()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nNetwork Monitor stopped.")
