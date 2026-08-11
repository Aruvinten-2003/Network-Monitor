"""Alert threshold evaluation and persistence."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from bson import ObjectId
from pymongo import ReturnDocument

from database import MongoDatabase, serialize_document


AlertSeverity = Literal["info", "warning", "high", "critical"]
AlertCallback = Callable[[str, str], object]


def _mongo_identifier(value: str | ObjectId | None) -> str | ObjectId | None:
    if value is None or isinstance(value, ObjectId):
        return value
    return ObjectId(value) if ObjectId.is_valid(value) else value


async def _call(callback: AlertCallback | None, metric_name: str, message: str) -> None:
    if callback is None:
        return
    result = callback(metric_name, message)
    if inspect.isawaitable(result):
        await result


@dataclass(frozen=True, slots=True)
class AlertDecision:
    triggered: bool
    severity: AlertSeverity | None = None
    threshold: float | None = None
    message: str = ""
    alert_id: str | None = None


class ThresholdEvaluator:
    """Evaluate upper-bound thresholds from highest to lowest severity."""

    _LEVELS: tuple[tuple[AlertSeverity, tuple[str, ...]], ...] = (
        ("critical", ("critical",)),
        ("high", ("high",)),
        ("warning", ("warning", "medium")),
        ("info", ("info", "low")),
    )

    def evaluate(
        self,
        metric_name: str,
        value: float,
        thresholds: Mapping[str, float],
    ) -> AlertDecision:
        numeric_value = float(value)
        for severity, aliases in self._LEVELS:
            threshold = next(
                (float(thresholds[key]) for key in aliases if key in thresholds),
                None,
            )
            if threshold is not None and numeric_value >= threshold:
                return AlertDecision(
                    True,
                    severity,
                    threshold,
                    f"{metric_name} is {numeric_value:g}; {severity} threshold is {threshold:g}",
                )
        return AlertDecision(False)


class AlertService:
    def __init__(
        self,
        db: MongoDatabase,
        publish_event: Callable[[dict[str, Any]], object] | None = None,
        evaluator: ThresholdEvaluator | None = None,
    ) -> None:
        self.db = db
        self.publish_event = publish_event
        self.evaluator = evaluator or ThresholdEvaluator()

    async def evaluate_metric(
        self,
        metric_name: str,
        value: float,
        thresholds: Mapping[str, float],
        callback: AlertCallback | None = None,
        *,
        user_id: str | ObjectId | None = None,
        device_id: str | ObjectId | None = None,
        device_name: str | None = None,
    ) -> AlertDecision:
        decision = self.evaluator.evaluate(metric_name, value, thresholds)
        if not decision.triggered or decision.severity is None:
            if device_id is not None:
                await self.resolve_device_alerts(device_id, metric_name=metric_name)
            return decision
        alert = await self._upsert_metric_alert(
            user_id=user_id,
            device_id=device_id,
            device_name=device_name,
            metric_name=metric_name,
            value=float(value),
            decision=decision,
        )
        await _call(callback, metric_name, decision.message)
        await self._publish({"type": "alert", "alert": alert})
        return AlertDecision(
            True,
            decision.severity,
            decision.threshold,
            decision.message,
            str(alert["_id"]),
        )

    async def open_device_alert(
        self,
        device_id: str | ObjectId,
        *,
        device_name: str | None = None,
        user_id: str | ObjectId | None = None,
        message: str = "Device is unreachable",
        severity: AlertSeverity = "high",
    ) -> dict[str, Any]:
        decision = AlertDecision(True, severity, 1.0, message)
        alert = await self._upsert_metric_alert(
            user_id=user_id,
            device_id=device_id,
            device_name=device_name,
            metric_name="availability",
            value=0.0,
            decision=decision,
        )
        await self._publish({"type": "alert", "alert": alert})
        return alert

    async def resolve_device_alerts(
        self,
        device_id: str | ObjectId,
        *,
        metric_name: str | None = None,
    ) -> int:
        query: dict[str, Any] = {
            "device_id": _mongo_identifier(device_id),
            "status": {"$in": ["open", "acknowledged"]},
        }
        if metric_name:
            query["metric_name"] = metric_name
        now = datetime.now(timezone.utc)
        result = await self.db.alerts.update_many(
            query,
            {"$set": {"status": "resolved", "resolved_at": now, "updated_at": now}},
        )
        if result.modified_count:
            await self._publish(
                {
                    "type": "alert_updated",
                    "device_id": str(device_id),
                    "status": "resolved",
                }
            )
        return result.modified_count

    async def create_alert(
        self,
        user_id: str | ObjectId | None,
        message: str,
        severity: AlertSeverity,
        *,
        device_id: str | ObjectId | None = None,
        device_name: str | None = None,
        metric_name: str | None = None,
        rule_name: str | None = None,
    ) -> dict[str, Any]:
        alert = await self._insert_alert(
            user_id=user_id,
            message=message,
            severity=severity,
            device_id=device_id,
            device_name=device_name,
            metric_name=metric_name,
            rule_name=rule_name,
        )
        await self._publish({"type": "alert", "alert": alert})
        return alert

    async def get_alerts(
        self,
        user_id: str | ObjectId | None = None,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {}
        if user_id is not None:
            query["user_id"] = _mongo_identifier(user_id)
        if status:
            query["status"] = status
        safe_limit = max(1, min(int(limit), 1000))
        cursor = self.db.alerts.find(query).sort("opened_at", -1).limit(safe_limit)
        return serialize_document(await cursor.to_list(length=safe_limit))

    async def mark_alert_as_read(self, alert_id: str | ObjectId) -> bool:
        result = await self.db.alerts.update_one(
            {"_id": _mongo_identifier(alert_id)},
            {"$set": {"read": True, "updated_at": datetime.now(timezone.utc)}},
        )
        return result.matched_count > 0

    async def update_status(self, alert_id: str | ObjectId, status: str) -> bool:
        if status not in {"open", "acknowledged", "resolved"}:
            raise ValueError("Status must be open, acknowledged, or resolved")
        now = datetime.now(timezone.utc)
        changes: dict[str, Any] = {"status": status, "updated_at": now}
        if status != "open":
            changes[f"{status}_at"] = now
        result = await self.db.alerts.update_one(
            {"_id": _mongo_identifier(alert_id)},
            {"$set": changes},
        )
        return result.matched_count > 0

    async def delete_alert(self, alert_id: str | ObjectId) -> bool:
        result = await self.db.alerts.delete_one({"_id": _mongo_identifier(alert_id)})
        return result.deleted_count > 0

    async def _insert_alert(
        self,
        *,
        user_id: str | ObjectId | None,
        message: str,
        severity: AlertSeverity,
        device_id: str | ObjectId | None = None,
        device_name: str | None = None,
        metric_name: str | None = None,
        rule_name: str | None = None,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        alert: dict[str, Any] = {
            "message": message,
            "severity": severity,
            "status": "open",
            "read": False,
            "opened_at": now,
            "updated_at": now,
        }
        optional = {
            "user_id": _mongo_identifier(user_id),
            "device_id": _mongo_identifier(device_id),
            "device_name": device_name,
            "metric_name": metric_name,
            "rule_name": rule_name,
        }
        alert.update({key: value for key, value in optional.items() if value is not None})
        result = await self.db.alerts.insert_one(alert)
        alert["_id"] = result.inserted_id
        return serialize_document(alert)

    async def _upsert_metric_alert(
        self,
        *,
        user_id: str | ObjectId | None,
        device_id: str | ObjectId | None,
        device_name: str | None,
        metric_name: str,
        value: float,
        decision: AlertDecision,
    ) -> dict[str, Any]:
        if device_id is None:
            return await self._insert_alert(
                user_id=user_id,
                message=decision.message,
                severity=decision.severity or "info",
                metric_name=metric_name,
                rule_name=f"{metric_name} threshold",
            )

        now = datetime.now(timezone.utc)
        changes: dict[str, Any] = {
            "message": decision.message,
            "severity": decision.severity,
            "value": value,
            "threshold": decision.threshold,
            "updated_at": now,
            "read": False,
            "rule_name": "Device availability" if metric_name == "availability" else f"{metric_name} threshold",
        }
        if user_id is not None:
            changes["user_id"] = _mongo_identifier(user_id)
        if device_name:
            changes["device_name"] = device_name
        alert = await self.db.alerts.find_one_and_update(
            {
                "device_id": _mongo_identifier(device_id),
                "metric_name": metric_name,
                "status": {"$in": ["open", "acknowledged"]},
            },
            {"$set": changes, "$setOnInsert": {"opened_at": now, "status": "open"}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        if alert is None:
            raise RuntimeError("MongoDB did not return the upserted alert")
        return serialize_document(alert)

    async def _publish(self, event: dict[str, Any]) -> None:
        if self.publish_event is None:
            return
        result = self.publish_event(event)
        if inspect.isawaitable(result):
            await result
