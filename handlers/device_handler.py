"""Device pages and MongoDB-backed CRUD APIs."""

from __future__ import annotations

import asyncio
import ipaddress
import re
from datetime import datetime, timezone
from typing import Any

import tornado.web
from pymongo.errors import DuplicateKeyError

from handlers import (
    BaseHandler,
    JsonHandler,
    mongo_identifier,
    public_alert,
    public_device,
    range_start,
    record_event,
    utc_now,
)
from handlers.websocket_handler import broadcast


HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
DEVICE_TYPES = {"router", "switch", "server", "workstation", "printer", "firewall", "access-point", "other"}
MONITORING_METHODS = {"ping", "snmp", "agent"}
EDITABLE_FIELDS = {"name", "address", "type", "location", "methods", "enabled", "poll_interval"}


def validate_address(value: str) -> str:
    address = value.strip()
    if not address:
        raise tornado.web.HTTPError(400, reason="Device address is required")
    try:
        ipaddress.ip_address(address)
    except ValueError:
        if not HOSTNAME_RE.fullmatch(address):
            raise tornado.web.HTTPError(400, reason="Enter a valid IP address or hostname")
    return address


def normalize_device_payload(
    payload: dict[str, Any],
    current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = {key: current[key] for key in EDITABLE_FIELDS if current and key in current}
    if "name" in payload or current is None:
        name = str(payload.get("name", "")).strip()
        if not name:
            raise tornado.web.HTTPError(400, reason="Device name is required")
        result["name"] = name[:120]
    if "address" in payload or current is None:
        result["address"] = validate_address(str(payload.get("address", "")))
    if "type" in payload or current is None:
        device_type = str(payload.get("type", "other")).strip().lower()
        result["type"] = device_type if device_type in DEVICE_TYPES else "other"
    if "location" in payload:
        result["location"] = str(payload.get("location", "")).strip()[:160]
    elif current is None:
        result["location"] = ""
    if "methods" in payload or current is None:
        raw_methods = payload.get("methods", ["ping"])
        methods = raw_methods if isinstance(raw_methods, list) else []
        result["methods"] = list(
            dict.fromkeys(
                str(method).lower()
                for method in methods
                if str(method).lower() in MONITORING_METHODS
            )
        )
    if "enabled" in payload or current is None:
        result["enabled"] = bool(payload.get("enabled", True))
    if "poll_interval" in payload:
        interval = int(payload["poll_interval"])
        if not 10 <= interval <= 3600:
            raise tornado.web.HTTPError(400, reason="Polling interval must be 10-3600 seconds")
        result["poll_interval"] = interval
    return result


class DevicesPageHandler(BaseHandler):
    @tornado.web.authenticated
    def get(self) -> None:
        self.render("devices.html")


class DeviceDetailPageHandler(BaseHandler):
    @tornado.web.authenticated
    async def get(self, device_id: str) -> None:
        if not await self.db.devices.find_one({"_id": mongo_identifier(device_id)}, {"_id": 1}):
            raise tornado.web.HTTPError(404)
        self.render("device_detail.html")


class DeviceCollectionApiHandler(JsonHandler):
    @tornado.web.authenticated
    async def get(self) -> None:
        cursor = self.db.devices.find({}).sort("name", 1)
        devices = [public_device(device) for device in await cursor.to_list(length=5000)]
        self.write_json({"devices": devices, "updated_at": utc_now()})

    @tornado.web.authenticated
    async def post(self) -> None:
        device = normalize_device_payload(self.json_body)
        now = datetime.now(timezone.utc)
        device.update(
            {
                "status": "unknown",
                "latency_ms": None,
                "packet_loss": None,
                "last_checked": None,
                "created_at": now,
                "updated_at": now,
                "user_id": mongo_identifier(self.current_user),
            }
        )
        try:
            inserted = await self.db.devices.insert_one(device)
        except DuplicateKeyError as error:
            raise tornado.web.HTTPError(409, reason="A device with this address already exists") from error
        device["_id"] = inserted.inserted_id
        await record_event(
            self.db,
            "info",
            "Device added",
            device_id=inserted.inserted_id,
            device_name=device["name"],
            user_id=self.current_user,
        )
        await self.runtime.reschedule_device(device)
        public = public_device(device)
        broadcast(self.app_state, {"type": "device_status", "device": public})
        self.write_json({"device": public}, status=201)


class DeviceItemApiHandler(JsonHandler):
    async def _get_device(self, device_id: str) -> dict[str, Any]:
        device = await self.db.devices.find_one({"_id": mongo_identifier(device_id)})
        if not device:
            raise tornado.web.HTTPError(404, reason="Device not found")
        return device

    @tornado.web.authenticated
    async def get(self, device_id: str) -> None:
        device = await self._get_device(device_id)
        start = range_start(self.get_query_argument("range", "1h"))
        metric_cursor = (
            self.db.metrics.find(
                {"device_id": device["_id"], "timestamp": {"$gte": start}}
            )
            .sort("timestamp", -1)
            .limit(1000)
        )
        metric_documents = list(reversed(await metric_cursor.to_list(length=1000)))
        latency = [
            {"timestamp": item.get("timestamp"), "latency_ms": item.get("latency_ms")}
            for item in metric_documents
            if item.get("latency_ms") is not None
            and str(item.get("method", "")).lower() in {"ping", "snmp"}
        ]
        packet_loss = [
            {"timestamp": item.get("timestamp"), "packet_loss": item.get("metrics", {}).get("packet_loss")}
            for item in metric_documents
            if item.get("metrics", {}).get("packet_loss") is not None
        ]
        checks = len(metric_documents)
        online_checks = sum(
            1 for item in metric_documents if str(item.get("status", "")).lower() in {"up", "online", "ok"}
        )
        public = public_device(device)
        public["availability_percent"] = round((online_checks / checks) * 100, 1) if checks else 0.0
        alert_cursor = self.db.alerts.find({"device_id": device["_id"]}).sort("opened_at", -1).limit(100)
        alerts = [public_alert(alert) for alert in await alert_cursor.to_list(length=100)]
        self.write_json(
            {
                "device": public,
                "alerts": alerts,
                "metrics": {"latency": latency, "packet_loss": packet_loss},
            }
        )

    @tornado.web.authenticated
    async def put(self, device_id: str) -> None:
        device = await self._get_device(device_id)
        updates = normalize_device_payload(self.json_body, current=device)
        updates["updated_at"] = datetime.now(timezone.utc)
        try:
            await self.db.devices.update_one({"_id": device["_id"]}, {"$set": updates})
        except DuplicateKeyError as error:
            raise tornado.web.HTTPError(409, reason="A device with this address already exists") from error
        updated = await self.db.devices.find_one({"_id": device["_id"]})
        if updated is None:
            raise tornado.web.HTTPError(404, reason="Device not found")
        await record_event(
            self.db,
            "info",
            "Device updated",
            device_id=device["_id"],
            device_name=updated["name"],
            user_id=self.current_user,
        )
        await self.runtime.reschedule_device(updated)
        public = public_device(updated)
        broadcast(self.app_state, {"type": "device_status", "device": public})
        self.write_json({"device": public})

    @tornado.web.authenticated
    async def delete(self, device_id: str) -> None:
        device = await self._get_device(device_id)
        await self.runtime.monitoring.cancel_all_for_device(str(device["_id"]))
        await asyncio.gather(
            self.db.devices.delete_one({"_id": device["_id"]}),
            self.db.metrics.delete_many({"device_id": device["_id"]}),
            self.db.alerts.delete_many({"device_id": device["_id"]}),
        )
        await record_event(
            self.db,
            "warning",
            "Device deleted",
            device_id=device["_id"],
            device_name=device["name"],
            user_id=self.current_user,
        )
        broadcast(self.app_state, {"type": "device_status", "device_id": device_id, "deleted": True})
        self.write_json({"deleted": True, "id": device_id})


class DeviceCheckApiHandler(JsonHandler):
    @tornado.web.authenticated
    async def post(self, device_id: str) -> None:
        device = await self.db.devices.find_one({"_id": mongo_identifier(device_id)})
        if not device:
            raise tornado.web.HTTPError(404, reason="Device not found")
        methods = [method for method in device.get("methods", []) if method in self.runtime.monitoring.adapters]
        if not methods:
            raise tornado.web.HTTPError(
                409,
                reason="This device only uses the push agent; run the agent to send a new sample",
            )
        async def run_checks() -> None:
            await asyncio.gather(
                *(self.runtime.monitoring.check_device(device_id, method) for method in methods),
                return_exceptions=True,
            )

        task = asyncio.create_task(
            run_checks(),
            name=f"manual-check:{device_id}",
        )
        self.runtime.track_task(task)
        await record_event(
            self.db,
            "info",
            "Manual check queued",
            device_id=device["_id"],
            device_name=device["name"],
            user_id=self.current_user,
            details={"methods": methods},
        )
        self.write_json({"queued": True, "methods": methods, "device": public_device(device)}, status=202)
