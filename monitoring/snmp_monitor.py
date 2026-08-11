"""Asynchronous SNMP v2c metric collection."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from time import perf_counter
from typing import Any

from pysnmp.hlapi.v3arch.asyncio import (
    CommunityData,
    ContextData,
    ObjectIdentity,
    ObjectType,
    SnmpEngine,
    UdpTransportTarget,
    get_cmd,
)

from services.monitoring_service import MonitoringResult


DEFAULT_OIDS = {
    "uptime_seconds": "1.3.6.1.2.1.1.3.0",
    "interface_count": "1.3.6.1.2.1.2.1.0",
}


class SNMPMonitor:
    def __init__(
        self,
        *,
        community: str = "public",
        port: int = 161,
        timeout_seconds: float = 2.0,
        retries: int = 1,
        oid_map: Mapping[str, str] | None = None,
    ) -> None:
        self.community = community
        self.port = int(port)
        self.timeout_seconds = float(timeout_seconds)
        self.retries = int(retries)
        self.oid_map = dict(oid_map or DEFAULT_OIDS)
        self.engine = SnmpEngine()

    async def check(self, device: Mapping[str, Any]) -> MonitoringResult:
        device_id = str(device.get("_id", device.get("id", "")))
        address = str(
            device.get("address")
            or device.get("ip_address")
            or device.get("hostname")
            or ""
        ).strip()
        if not address:
            return MonitoringResult(device_id, "snmp", "error", error="Device address is missing")

        started = perf_counter()
        try:
            metrics = await self._collect_metrics(address)
            return MonitoringResult(
                device_id,
                "snmp",
                "up",
                latency_ms=(perf_counter() - started) * 1000,
                metrics=metrics,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            return MonitoringResult(
                device_id,
                "snmp",
                "down",
                latency_ms=(perf_counter() - started) * 1000,
                error=str(error),
            )

    async def _read_oid(self, address: str, oid: str) -> float:
        target = await UdpTransportTarget.create(
            (address, self.port),
            timeout=self.timeout_seconds,
            retries=self.retries,
        )
        error_indication, error_status, error_index, variable_bindings = await get_cmd(
            self.engine,
            CommunityData(self.community, mpModel=1),
            target,
            ContextData(),
            ObjectType(ObjectIdentity(oid)),
        )
        if error_indication:
            raise RuntimeError(str(error_indication))
        if error_status:
            location = int(error_index or 0)
            raise RuntimeError(f"{error_status.prettyPrint()} at binding {location}")
        if not variable_bindings:
            raise RuntimeError(f"No value returned for OID {oid}")
        return self._coerce_number(variable_bindings[0][1])

    async def _collect_metrics(self, address: str) -> dict[str, float]:
        names = list(self.oid_map)
        values = await asyncio.gather(
            *(self._read_oid(address, self.oid_map[name]) for name in names)
        )
        metrics = dict(zip(names, values, strict=True))
        if "uptime_seconds" in metrics:
            metrics["uptime_seconds"] /= 100.0
        return metrics

    @staticmethod
    def _coerce_number(value: Any) -> float:
        try:
            return float(int(value))
        except (TypeError, ValueError):
            pass
        try:
            return float(value)
        except (TypeError, ValueError):
            pass
        if hasattr(value, "prettyPrint"):
            text = value.prettyPrint()
            try:
                return float(text)
            except ValueError as error:
                raise ValueError(f"SNMP value '{text}' is not numeric") from error
        raise ValueError(f"SNMP value '{value}' is not numeric")

    def close(self) -> None:
        self.engine.close_dispatcher()
