"""Cross-platform asynchronous ping monitoring."""

from __future__ import annotations

import asyncio
import platform
import re
from collections.abc import Mapping
from typing import Any

from services.monitoring_service import MonitoringResult


class PingMonitor:
    def __init__(self, *, timeout_seconds: float = 2.0, packet_count: int = 2) -> None:
        if timeout_seconds <= 0 or packet_count < 1:
            raise ValueError("Ping timeout and packet count must be positive")
        self.timeout_seconds = float(timeout_seconds)
        self.packet_count = int(packet_count)

    async def check(self, device: Mapping[str, Any]) -> MonitoringResult:
        device_id = str(device.get("_id", device.get("id", "")))
        address = str(
            device.get("address")
            or device.get("ip_address")
            or device.get("hostname")
            or ""
        ).strip()
        if not address:
            return MonitoringResult(device_id, "ping", "error", error="Device address is missing")

        command = self.build_command(address)
        try:
            return_code, output, error_output = await self.execute_command(command)
        except TimeoutError:
            return MonitoringResult(
                device_id,
                "ping",
                "down",
                latency_ms=self.timeout_seconds * 1000,
                metrics={"packet_loss": 100.0},
                error="Ping timed out",
            )
        except OSError as error:
            return MonitoringResult(device_id, "ping", "error", error=str(error))

        latency = self.parse_latency(output) or 0.0
        packet_loss = self.parse_packet_loss(output)
        status = "up" if return_code == 0 else "down"
        error = "" if status == "up" else (error_output.strip() or output.strip()[-300:])
        return MonitoringResult(
            device_id=device_id,
            method="ping",
            status=status,
            latency_ms=latency,
            metrics={"packet_loss": packet_loss},
            error=error,
        )

    def build_command(self, address: str) -> list[str]:
        if platform.system().lower() == "windows":
            return [
                "ping",
                "-n",
                str(self.packet_count),
                "-w",
                str(int(self.timeout_seconds * 1000)),
                address,
            ]
        return [
            "ping",
            "-c",
            str(self.packet_count),
            "-W",
            str(max(1, int(self.timeout_seconds))),
            address,
        ]

    async def execute_command(self, command: list[str]) -> tuple[int, str, str]:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=(self.timeout_seconds * self.packet_count) + 3,
            )
        except asyncio.TimeoutError as error:
            process.kill()
            await process.communicate()
            raise TimeoutError("Ping command timed out") from error
        encoding = "utf-8"
        return (
            int(process.returncode or 0),
            stdout.decode(encoding, errors="replace"),
            stderr.decode(encoding, errors="replace"),
        )

    @staticmethod
    def parse_latency(output: str) -> float | None:
        windows_average = re.search(r"Average\s*=\s*(\d+(?:\.\d+)?)ms", output, re.IGNORECASE)
        if windows_average:
            # Windows reports sub-millisecond replies as an average of 0 ms.
            # Preserve a small real latency instead of treating zero as missing.
            return max(0.5, float(windows_average.group(1)))
        unix_average = re.search(
            r"(?:round-trip|rtt)[^=]*=\s*[\d.]+/([\d.]+)/",
            output,
            re.IGNORECASE,
        )
        if unix_average:
            return float(unix_average.group(1))
        samples = re.findall(r"time[=<]\s*(\d+(?:\.\d+)?)\s*ms", output, re.IGNORECASE)
        if samples:
            values = [float(value) for value in samples]
            return sum(values) / len(values)
        if re.search(r"time<\s*1\s*ms", output, re.IGNORECASE):
            return 0.5
        return None

    @staticmethod
    def parse_packet_loss(output: str) -> float:
        match = re.search(r"(\d+(?:\.\d+)?)%\s*(?:packet\s+)?loss", output, re.IGNORECASE)
        return float(match.group(1)) if match else 0.0
