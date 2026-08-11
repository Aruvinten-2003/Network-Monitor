"""MongoDB-backed network monitoring reports and CSV export."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from database import MongoDatabase, serialize_document


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class ReportPeriod:
    """Inclusive UTC time window used by all report queries."""

    start: datetime
    end: datetime
    label: str = "Custom report"

    def __post_init__(self) -> None:
        start = _as_utc(self.start)
        end = _as_utc(self.end)
        if end < start:
            raise ValueError("Report end must not be before report start")
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)

    @classmethod
    def daily(cls, day: date | None = None) -> "ReportPeriod":
        selected = day or datetime.now(timezone.utc).date()
        return cls(
            start=datetime.combine(selected, time.min, tzinfo=timezone.utc),
            end=datetime.combine(selected, time.max, tzinfo=timezone.utc),
            label=f"Daily report: {selected.isoformat()}",
        )

    @classmethod
    def last_days(
        cls,
        days: int,
        *,
        now: datetime | None = None,
    ) -> "ReportPeriod":
        if days < 1:
            raise ValueError("Days must be at least one")
        end = _as_utc(now or datetime.now(timezone.utc))
        return cls(end - timedelta(days=days), end, f"Last {days} days")


class ReportService:
    """Build summary reports from metrics, alerts, and audit logs."""

    def __init__(self, db: MongoDatabase) -> None:
        self.db = db

    async def generate_report(self, period: ReportPeriod) -> dict[str, Any]:
        device_summary, latency_summary, alert_summary, activity = await asyncio.gather(
            self.device_summary(period),
            self.latency_summary(period),
            self.alert_summary(period),
            self.system_activity(period),
        )
        availability_summary = self._availability_from_devices(device_summary)
        return {
            "label": period.label,
            "start": period.start.isoformat(),
            "end": period.end.isoformat(),
            "device_summary": device_summary,
            "availability_summary": availability_summary,
            "latency_summary": latency_summary,
            "alert_summary": alert_summary,
            "system_activity": activity,
        }

    async def device_summary(self, period: ReportPeriod) -> list[dict[str, Any]]:
        return await self._aggregate(self.db.metrics, self.metric_pipeline(period))

    async def availability_summary(self, period: ReportPeriod) -> list[dict[str, Any]]:
        devices = await self.device_summary(period)
        return self._availability_from_devices(devices)

    async def latency_summary(self, period: ReportPeriod) -> list[dict[str, Any]]:
        pipeline = [
            {"$match": {"timestamp": {"$gte": period.start, "$lte": period.end}}},
            {
                "$group": {
                    "_id": "$device_id",
                    "samples": {"$sum": 1},
                    "average_latency_ms": {"$avg": "$latency_ms"},
                    "minimum_latency_ms": {"$min": "$latency_ms"},
                    "maximum_latency_ms": {"$max": "$latency_ms"},
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "device_id": "$_id",
                    "samples": 1,
                    "average_latency_ms": {"$round": ["$average_latency_ms", 2]},
                    "minimum_latency_ms": {"$round": ["$minimum_latency_ms", 2]},
                    "maximum_latency_ms": {"$round": ["$maximum_latency_ms", 2]},
                }
            },
            {"$sort": {"device_id": 1}},
        ]
        return await self._aggregate(self.db.metrics, pipeline)

    async def alert_summary(self, period: ReportPeriod) -> list[dict[str, Any]]:
        return await self._aggregate(self.db.alerts, self.alert_pipeline(period))

    async def system_activity(
        self,
        period: ReportPeriod,
        *,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 5000))
        cursor = (
            self.db.logs.find(
                {"timestamp": {"$gte": period.start, "$lte": period.end}}
            )
            .sort("timestamp", -1)
            .limit(safe_limit)
        )
        return serialize_document(await cursor.to_list(length=safe_limit))

    @staticmethod
    def to_csv(data: list[dict[str, Any]]) -> str:
        if not data:
            return ""
        rows = [serialize_document(row) for row in data]
        fieldnames = list(dict.fromkeys(key for row in rows for key in row))
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    key: json.dumps(value, separators=(",", ":"))
                    if isinstance(value, (dict, list))
                    else value
                    for key, value in row.items()
                }
            )
        return output.getvalue()

    @staticmethod
    def metric_pipeline(period: ReportPeriod) -> list[dict[str, Any]]:
        return [
            {"$match": {"timestamp": {"$gte": period.start, "$lte": period.end}}},
            {
                "$group": {
                    "_id": "$device_id",
                    "checks": {"$sum": 1},
                    "up_checks": {
                        "$sum": {"$cond": [{"$eq": ["$status", "up"]}, 1, 0]}
                    },
                    "down_checks": {
                        "$sum": {
                            "$cond": [
                                {"$in": ["$status", ["down", "error"]]},
                                1,
                                0,
                            ]
                        }
                    },
                    "average_latency_ms": {"$avg": "$latency_ms"},
                    "first_check": {"$min": "$timestamp"},
                    "last_check": {"$max": "$timestamp"},
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "device_id": "$_id",
                    "checks": 1,
                    "up_checks": 1,
                    "down_checks": 1,
                    "average_latency_ms": {"$round": ["$average_latency_ms", 2]},
                    "first_check": 1,
                    "last_check": 1,
                }
            },
            {"$sort": {"device_id": 1}},
        ]

    @staticmethod
    def alert_pipeline(period: ReportPeriod) -> list[dict[str, Any]]:
        return [
            {"$match": {"opened_at": {"$gte": period.start, "$lte": period.end}}},
            {
                "$group": {
                    "_id": {"severity": "$severity", "status": "$status"},
                    "count": {"$sum": 1},
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "severity": "$_id.severity",
                    "status": "$_id.status",
                    "count": 1,
                }
            },
            {"$sort": {"severity": 1, "status": 1}},
        ]

    @staticmethod
    async def _aggregate(collection: Any, pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cursor = await collection.aggregate(pipeline)
        return serialize_document(await cursor.to_list(length=None))

    @staticmethod
    def _availability_from_devices(
        device_summary: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        availability: list[dict[str, Any]] = []
        for device in device_summary:
            checks = int(device.get("checks", 0))
            up_checks = int(device.get("up_checks", 0))
            availability.append(
                {
                    "device_id": device.get("device_id"),
                    "checks": checks,
                    "availability_percent": round((up_checks / checks) * 100, 2)
                    if checks
                    else 0.0,
                }
            )
        return availability
