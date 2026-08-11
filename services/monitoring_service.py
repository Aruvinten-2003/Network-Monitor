"""Asynchronous device-monitoring orchestration."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import perf_counter
from typing import Any, Protocol, runtime_checkable

from bson import ObjectId

from database import MongoDatabase, serialize_document
from services.alert_service import AlertService


LOGGER = logging.getLogger(__name__)


def _mongo_identifier(value: str | ObjectId) -> str | ObjectId:
    if isinstance(value, ObjectId):
        return value
    return ObjectId(value) if ObjectId.is_valid(value) else value


def _online_status(status: str) -> bool:
    return status.strip().lower() in {"up", "online", "ok", "healthy"}


@dataclass(slots=True)
class MonitoringResult:
    device_id: str
    method: str
    status: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    latency_ms: float = 0.0
    metrics: dict[str, float] = field(default_factory=dict)
    error: str = ""

    def to_document(self) -> dict[str, Any]:
        return {
            "device_id": _mongo_identifier(self.device_id),
            "method": self.method.lower(),
            "status": self.status.lower(),
            "timestamp": self.timestamp,
            "latency_ms": float(self.latency_ms),
            "metrics": {key: float(value) for key, value in self.metrics.items()},
            "error": self.error,
        }


@runtime_checkable
class MonitoringAdapter(Protocol):
    def check(
        self,
        device: Mapping[str, Any],
    ) -> Awaitable[MonitoringResult | Mapping[str, Any]] | MonitoringResult | Mapping[str, Any]:
        ...


AdapterCallable = Callable[
    [Mapping[str, Any]],
    Awaitable[MonitoringResult | Mapping[str, Any] | bool | float]
    | MonitoringResult
    | Mapping[str, Any]
    | bool
    | float,
]


class MonitoringService:
    def __init__(
        self,
        db: MongoDatabase,
        alert_service: AlertService,
        adapters: Mapping[str, MonitoringAdapter | AdapterCallable] | None = None,
        publish_event: Callable[[dict[str, Any]], object] | None = None,
    ) -> None:
        self.db = db
        self.alert_service = alert_service
        self.adapters: dict[str, MonitoringAdapter | AdapterCallable] = dict(adapters or {})
        self.publish_event = publish_event
        self.monitoring_tasks: dict[str, asyncio.Task[None]] = {}

    def register_adapter(
        self,
        method: str,
        adapter: MonitoringAdapter | AdapterCallable,
    ) -> None:
        self.adapters[method.lower()] = adapter

    def schedule_device(
        self,
        device_id: str,
        method: str,
        interval: float,
    ) -> asyncio.Task[None]:
        if interval <= 0:
            raise ValueError("Monitoring interval must be greater than zero")
        method = method.lower()
        task_key = self._device_task_key(device_id, method)
        existing = self.monitoring_tasks.get(task_key)
        if existing and not existing.done():
            raise ValueError(f"Monitoring is already running for {device_id} ({method})")
        task = asyncio.create_task(
            self._monitor_loop(device_id, method, float(interval)),
            name=task_key,
        )
        self.monitoring_tasks[task_key] = task
        task.add_done_callback(lambda completed: self._discard_task(task_key, completed))
        return task

    async def cancel_device(self, device_id: str, method: str) -> bool:
        return await self._cancel_task(self._device_task_key(device_id, method.lower()))

    async def cancel_all_for_device(self, device_id: str) -> int:
        keys = [key for key in self.monitoring_tasks if key.startswith(f"device:{device_id}:")]
        results = await asyncio.gather(*(self._cancel_task(key) for key in keys))
        return sum(bool(result) for result in results)

    async def check_device(self, device_id: str, method: str) -> MonitoringResult:
        return await self.monitor_device(device_id, method.lower())

    async def check_all_devices(
        self,
        device_ids: list[str],
        method: str,
    ) -> list[MonitoringResult]:
        return list(
            await asyncio.gather(
                *(self.monitor_device(device_id, method.lower()) for device_id in device_ids)
            )
        )

    async def monitor_device(self, device_id: str, method: str) -> MonitoringResult:
        started = perf_counter()
        device = await self.db.devices.find_one({"_id": _mongo_identifier(device_id)})
        if device is None:
            result = MonitoringResult(device_id, method, "error", error="Device not found")
            await self.store_result(result)
            await self._publish_result(result)
            return result

        adapter = self.adapters.get(method)
        if adapter is None:
            result = MonitoringResult(
                device_id,
                method,
                "error",
                error=f"No adapter registered for method: {method}",
            )
        else:
            try:
                raw_result = await self._run_adapter(adapter, device)
                result = self._normalize_result(raw_result, device_id, method)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                result = MonitoringResult(device_id, method, "down", error=str(error))
        if result.latency_ms <= 0:
            result.latency_ms = (perf_counter() - started) * 1000
        await self.record_result(result, device=device)
        return result

    async def record_result(
        self,
        result: MonitoringResult,
        *,
        device: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        stored = await self.store_result(result)
        await self.update_device_status(result)
        if device is not None:
            await self.evaluate_alerts(
                result,
                thresholds_by_metric=device.get("thresholds"),
                user_id=device.get("user_id"),
                device_name=str(device.get("name", "")) or None,
            )
            if _online_status(result.status):
                await self.alert_service.resolve_device_alerts(
                    result.device_id,
                    metric_name="availability",
                )
            else:
                await self.alert_service.open_device_alert(
                    result.device_id,
                    device_name=str(device.get("name", "")) or None,
                    user_id=device.get("user_id"),
                    message=result.error or "Device is unreachable",
                    severity="high",
                )
        await self._publish_result(result)
        return stored

    async def store_result(self, result: MonitoringResult) -> dict[str, Any]:
        document = result.to_document()
        inserted = await self.db.metrics.insert_one(document)
        document["_id"] = inserted.inserted_id
        return serialize_document(document)

    async def update_device_status(self, result: MonitoringResult) -> bool:
        public_status = "online" if _online_status(result.status) else "offline"
        updates: dict[str, Any] = {
            "status": public_status,
            "last_checked": result.timestamp,
            "last_checked_at": result.timestamp,
            "latest_metrics": dict(result.metrics),
            "last_error": result.error,
            "updated_at": datetime.now(timezone.utc),
        }
        if result.method.lower() in {"ping", "snmp"}:
            updates["latency_ms"] = result.latency_ms
        if "packet_loss" in result.metrics:
            updates["packet_loss"] = result.metrics["packet_loss"]
        if "uptime_seconds" in result.metrics:
            updates["uptime_seconds"] = result.metrics["uptime_seconds"]
        updated = await self.db.devices.update_one(
            {"_id": _mongo_identifier(result.device_id)},
            {"$set": updates},
        )
        return updated.matched_count > 0

    async def evaluate_alerts(
        self,
        result: MonitoringResult,
        *,
        thresholds_by_metric: Mapping[str, Mapping[str, float]] | None = None,
        user_id: str | ObjectId | None = None,
        device_name: str | None = None,
    ) -> None:
        metric_values = dict(result.metrics)
        metric_values.setdefault("latency_ms", result.latency_ms)
        configured = thresholds_by_metric or {}
        for metric_name, value in metric_values.items():
            thresholds = configured.get(metric_name)
            if thresholds is None:
                thresholds = await self.get_thresholds_for_metric(metric_name)
            if thresholds:
                await self.alert_service.evaluate_metric(
                    metric_name,
                    float(value),
                    thresholds,
                    user_id=user_id,
                    device_id=result.device_id,
                    device_name=device_name,
                )

    async def get_thresholds_for_metric(self, metric_name: str) -> dict[str, float]:
        settings = await self.db.settings.find_one({"key": "thresholds"})
        if not settings:
            return {}
        configured = settings.get("value", settings.get("thresholds", {}))
        thresholds = configured.get(metric_name, {}) if isinstance(configured, Mapping) else {}
        if not isinstance(thresholds, Mapping):
            return {}
        return {str(key): float(value) for key, value in thresholds.items()}

    async def get_metric_value(self, metric_name: str) -> float:
        adapter = self.adapters.get(metric_name)
        if adapter is None:
            raise KeyError(f"No adapter registered for metric: {metric_name}")
        reader = getattr(adapter, "read", adapter)
        value = reader()  # type: ignore[operator]
        if inspect.isawaitable(value):
            value = await value
        return float(value)

    def start_monitoring(
        self,
        metric_name: str,
        thresholds: Mapping[str, float],
        callback: Callable[[str, str], object] | None = None,
        *,
        interval: float = 60,
    ) -> asyncio.Task[None]:
        if interval <= 0:
            raise ValueError("Monitoring interval must be greater than zero")
        task_key = f"metric:{metric_name}"
        existing = self.monitoring_tasks.get(task_key)
        if existing and not existing.done():
            raise ValueError(f"Monitoring for {metric_name} is already running")
        task = asyncio.create_task(
            self.monitor_metric(metric_name, thresholds, callback, interval=interval),
            name=task_key,
        )
        self.monitoring_tasks[task_key] = task
        task.add_done_callback(lambda completed: self._discard_task(task_key, completed))
        return task

    async def stop_monitoring(self, metric_name: str) -> bool:
        return await self._cancel_task(f"metric:{metric_name}")

    async def monitor_metric(
        self,
        metric_name: str,
        thresholds: Mapping[str, float],
        callback: Callable[[str, str], object] | None = None,
        *,
        interval: float = 60,
    ) -> None:
        while True:
            value = await self.get_metric_value(metric_name)
            await self.alert_service.evaluate_metric(metric_name, value, thresholds, callback)
            await asyncio.sleep(interval)

    async def shutdown(self) -> None:
        tasks = list(self.monitoring_tasks.values())
        self.monitoring_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _monitor_loop(self, device_id: str, method: str, interval: float) -> None:
        while True:
            try:
                await self.monitor_device(device_id, method)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("Scheduled %s check failed for device %s", method, device_id)
            await asyncio.sleep(interval)

    async def _run_adapter(
        self,
        adapter: MonitoringAdapter | AdapterCallable,
        device: Mapping[str, Any],
    ) -> MonitoringResult | Mapping[str, Any] | bool | float:
        runner = getattr(adapter, "check", adapter)
        raw_result = runner(device)  # type: ignore[operator]
        if inspect.isawaitable(raw_result):
            raw_result = await raw_result
        return raw_result

    @staticmethod
    def _normalize_result(
        raw_result: MonitoringResult | Mapping[str, Any] | bool | float,
        device_id: str,
        method: str,
    ) -> MonitoringResult:
        if isinstance(raw_result, MonitoringResult):
            raw_result.device_id = device_id
            raw_result.method = method
            raw_result.status = raw_result.status.lower()
            return raw_result
        if isinstance(raw_result, bool):
            return MonitoringResult(device_id, method, "up" if raw_result else "down")
        if isinstance(raw_result, (int, float)):
            return MonitoringResult(device_id, method, "up", latency_ms=float(raw_result))
        if isinstance(raw_result, Mapping):
            metrics = raw_result.get("metrics", {})
            if not isinstance(metrics, Mapping):
                raise TypeError("Adapter metrics must be a mapping")
            timestamp = raw_result.get("timestamp", datetime.now(timezone.utc))
            if not isinstance(timestamp, datetime):
                timestamp = datetime.now(timezone.utc)
            return MonitoringResult(
                device_id=device_id,
                method=method,
                status=str(raw_result.get("status", "up")).lower(),
                timestamp=timestamp,
                latency_ms=float(raw_result.get("latency_ms", 0.0)),
                metrics={str(key): float(value) for key, value in metrics.items()},
                error=str(raw_result.get("error", "")),
            )
        raise TypeError(f"Unsupported adapter result: {type(raw_result).__name__}")

    async def _publish_result(self, result: MonitoringResult) -> None:
        if self.publish_event is None:
            return
        event = {
            "type": "device_status",
            **serialize_document(result.to_document()),
            "status": "online" if _online_status(result.status) else "offline",
        }
        published = self.publish_event(event)
        if inspect.isawaitable(published):
            await published

    async def _cancel_task(self, task_key: str) -> bool:
        task = self.monitoring_tasks.pop(task_key, None)
        if task is None:
            return False
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        return True

    def _discard_task(self, task_key: str, task: asyncio.Task[None]) -> None:
        if self.monitoring_tasks.get(task_key) is task:
            self.monitoring_tasks.pop(task_key, None)
        if not task.cancelled():
            with suppress(Exception):
                task.exception()

    @staticmethod
    def _device_task_key(device_id: str, method: str) -> str:
        return f"device:{device_id}:{method}"
