"""Local host CPU, memory, disk, and uptime monitoring."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from pathlib import Path
from time import perf_counter
from typing import Any

import psutil

from services.monitoring_service import MonitoringResult


class SystemMonitor:
    def __init__(
        self,
        *,
        sample_interval_seconds: float = 0.25,
        disk_path: str | None = None,
    ) -> None:
        self.sample_interval_seconds = max(0.0, float(sample_interval_seconds))
        self.disk_path = disk_path or Path.home().anchor or "/"

    async def check(self, device: Mapping[str, Any]) -> MonitoringResult:
        device_id = str(device.get("_id", device.get("id", "")))
        started = perf_counter()
        try:
            metrics = await asyncio.to_thread(self.collect_metrics)
            return MonitoringResult(
                device_id,
                "system",
                "up",
                latency_ms=(perf_counter() - started) * 1000,
                metrics=metrics,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            return MonitoringResult(
                device_id,
                "system",
                "down",
                latency_ms=(perf_counter() - started) * 1000,
                error=str(error),
            )

    def collect_metrics(self) -> dict[str, float]:
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(self.disk_path)
        return {
            "cpu_percent": float(psutil.cpu_percent(interval=self.sample_interval_seconds)),
            "memory_percent": float(memory.percent),
            "disk_percent": float(disk.percent),
            "uptime_seconds": float(max(0.0, time.time() - psutil.boot_time())),
        }
