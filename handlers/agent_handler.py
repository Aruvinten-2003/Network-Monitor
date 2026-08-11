"""Authenticated metric-ingestion endpoint for the optional host agent."""

from __future__ import annotations

import math
import secrets
from datetime import datetime, timezone
from typing import Any

import tornado.web

import config
from handlers import JsonHandler, mongo_identifier, public_device
from services import MonitoringResult


ALLOWED_METRICS = {
    "cpu_percent",
    "memory_percent",
    "memory_used_bytes",
    "memory_available_bytes",
    "disk_percent",
    "disk_used_bytes",
    "disk_free_bytes",
    "uptime_seconds",
    "bytes_sent_total",
    "bytes_received_total",
    "packets_sent_total",
    "packets_received_total",
    "network_errors_in",
    "network_errors_out",
    "network_drops_in",
    "network_drops_out",
    "upload_bytes_per_second",
    "download_bytes_per_second",
    "upload_mbps",
    "download_mbps",
}


class AgentMetricsApiHandler(JsonHandler):
    def check_xsrf_cookie(self) -> None:
        # Agent requests use bearer authentication instead of browser cookies.
        return

    async def post(self) -> None:
        if len(self.request.body) > config.AGENT_MAX_PAYLOAD_BYTES:
            raise tornado.web.HTTPError(413, reason="Agent payload is too large")
        authorization = self.request.headers.get("Authorization", "")
        expected = f"Bearer {self.settings['agent_api_token']}"
        if not secrets.compare_digest(authorization, expected):
            raise tornado.web.HTTPError(401, reason="Invalid agent token")

        device_id = str(self.json_body.get("device_id", "")).strip()
        if not device_id:
            raise tornado.web.HTTPError(400, reason="device_id is required")
        device = await self.db.devices.find_one({"_id": mongo_identifier(device_id)})
        if not device:
            raise tornado.web.HTTPError(404, reason="Device not found")
        if not device.get("enabled", True):
            raise tornado.web.HTTPError(409, reason="Monitoring is disabled for this device")
        if "agent" not in device.get("methods", []):
            raise tornado.web.HTTPError(409, reason="Agent monitoring is not enabled for this device")

        raw_metrics = self.json_body.get("metrics")
        if not isinstance(raw_metrics, dict) or not raw_metrics:
            raise tornado.web.HTTPError(400, reason="metrics must be a non-empty object")
        metrics: dict[str, float] = {}
        for key, value in raw_metrics.items():
            if key not in ALLOWED_METRICS:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise tornado.web.HTTPError(400, reason=f"Metric {key} must be numeric")
            numeric = float(value)
            if not math.isfinite(numeric):
                raise tornado.web.HTTPError(400, reason=f"Metric {key} must be finite")
            metrics[key] = numeric
        if not metrics:
            raise tornado.web.HTTPError(400, reason="No supported metrics were provided")

        now = datetime.now(timezone.utc)
        result = MonitoringResult(
            device_id=device_id,
            method="agent",
            status="up",
            timestamp=now,
            metrics=metrics,
        )
        await self.runtime.monitoring.record_result(result, device=device)
        agent_fields: dict[str, Any] = {
            "agent_last_seen": now,
            "agent_version": str(self.json_body.get("agent_version", ""))[:40],
            "agent_hostname": str(self.json_body.get("hostname", ""))[:255],
            "agent_platform": str(self.json_body.get("platform", ""))[:255],
        }
        interface = self.json_body.get("interface")
        if interface:
            agent_fields["agent_interface"] = str(interface)[:255]
        await self.db.devices.update_one(
            {"_id": device["_id"]},
            {"$set": agent_fields},
        )
        updated = await self.db.devices.find_one({"_id": device["_id"]})
        settings_document = await self.db.settings.find_one({"key": "application"})
        application_settings = (
            settings_document.get("value", {}) if settings_document else {}
        )
        next_interval = int(
            device.get(
                "poll_interval",
                application_settings.get(
                    "poll_interval",
                    config.DEFAULT_SETTINGS["poll_interval"],
                ),
            )
        )
        self.write_json(
            {
                "accepted": True,
                "device": public_device(updated or device),
                "server_time": now.isoformat(),
                "next_interval": next_interval,
            },
            status=202,
        )
