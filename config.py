"""Local configuration for Network Monitor."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Any

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


APP_HOST = os.getenv("APP_HOST", "127.0.0.1")
APP_PORT = int(os.getenv("APP_PORT", "8888"))
DEBUG = _as_bool(os.getenv("DEBUG"), default=True)
COOKIE_SECRET = os.getenv("COOKIE_SECRET") or secrets.token_urlsafe(48)

MONGODB_ENABLED = _as_bool(os.getenv("MONGODB_ENABLED"), default=True)
MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://127.0.0.1:27017")
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "network_monitor")
MONGODB_SERVER_SELECTION_TIMEOUT_MS = int(os.getenv("MONGODB_SERVER_SELECTION_TIMEOUT_MS", "5000"))
MONGODB_CONNECT_TIMEOUT_MS = int(os.getenv("MONGODB_CONNECT_TIMEOUT_MS", "5000"))
MONGODB_MAX_POOL_SIZE = int(os.getenv("MONGODB_MAX_POOL_SIZE", "50"))
MONGODB_MIN_POOL_SIZE = int(os.getenv("MONGODB_MIN_POOL_SIZE", "1"))
METRIC_RETENTION_DAYS = int(os.getenv("METRIC_RETENTION_DAYS", "30"))
AUDIT_LOG_RETENTION_DAYS = int(os.getenv("AUDIT_LOG_RETENTION_DAYS", "90"))

PING_TIMEOUT_SECONDS = float(os.getenv("PING_TIMEOUT_SECONDS", "2"))
PING_PACKET_COUNT = int(os.getenv("PING_PACKET_COUNT", "2"))
SNMP_COMMUNITY = os.getenv("SNMP_COMMUNITY", "public")
SNMP_PORT = int(os.getenv("SNMP_PORT", "161"))
SNMP_TIMEOUT_SECONDS = float(os.getenv("SNMP_TIMEOUT_SECONDS", "2"))
SNMP_RETRIES = int(os.getenv("SNMP_RETRIES", "1"))

# A dedicated AGENT_API_TOKEN is recommended. COOKIE_SECRET is a secure local
# fallback so an existing installation works without writing another secret.
AGENT_API_TOKEN = os.getenv("AGENT_API_TOKEN") or COOKIE_SECRET
AGENT_MAX_PAYLOAD_BYTES = int(os.getenv("AGENT_MAX_PAYLOAD_BYTES", "65536"))

DEFAULT_SETTINGS: dict[str, Any] = {
    "poll_interval": 60,
    "metric_retention": "30",
    "auto_enable_devices": True,
    "latency_warning": 150,
    "packet_loss_warning": 10,
    "cpu_warning": 85,
    "memory_warning": 90,
    "browser_notifications": True,
    "email_notifications": False,
    "notification_email": "",
    "session_timeout": "30",
    "audit_retention": "90",
    "audit_changes": True,
}


def monitoring_thresholds(settings: dict[str, Any]) -> dict[str, dict[str, float]]:
    latency = float(settings.get("latency_warning", 150))
    packet_loss = float(settings.get("packet_loss_warning", 10))
    cpu = float(settings.get("cpu_warning", 85))
    memory = float(settings.get("memory_warning", 90))
    return {
        "latency_ms": {"warning": latency, "high": latency * 2, "critical": latency * 4},
        "packet_loss": {"warning": packet_loss, "high": min(100.0, packet_loss * 3), "critical": min(100.0, packet_loss * 6)},
        "cpu_percent": {"warning": cpu, "high": min(100.0, cpu + 10), "critical": min(100.0, cpu + 14)},
        "memory_percent": {"warning": memory, "high": min(100.0, memory + 7), "critical": min(100.0, memory + 9)},
    }
