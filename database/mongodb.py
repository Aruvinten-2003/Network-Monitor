"""Asynchronous MongoDB connection and collection management."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING, AsyncMongoClient
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError


COLLECTION_NAMES = (
    "users",
    "devices",
    "metrics",
    "alerts",
    "logs",
    "settings",
)


def serialize_document(value: Any) -> Any:
    """Convert BSON values into structures accepted by JSON encoders."""
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: serialize_document(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [serialize_document(item) for item in value]
    return value


class MongoDatabase:
    """Own one AsyncMongoClient and expose the application's collections."""

    def __init__(
        self,
        uri: str,
        database_name: str,
        *,
        server_selection_timeout_ms: int = 5000,
        connect_timeout_ms: int = 5000,
        max_pool_size: int = 50,
        min_pool_size: int = 1,
        metric_retention_days: int = 30,
        audit_log_retention_days: int = 90,
    ) -> None:
        self.uri = uri
        self.database_name = database_name
        self.server_selection_timeout_ms = server_selection_timeout_ms
        self.connect_timeout_ms = connect_timeout_ms
        self.max_pool_size = max_pool_size
        self.min_pool_size = min_pool_size
        self.metric_retention_days = metric_retention_days
        self.audit_log_retention_days = audit_log_retention_days
        self._client: AsyncMongoClient[dict[str, Any]] | None = None
        self._database: AsyncDatabase[dict[str, Any]] | None = None
        self._lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._client is not None and self._database is not None

    @property
    def client(self) -> AsyncMongoClient[dict[str, Any]]:
        if self._client is None:
            raise RuntimeError("MongoDB has not been connected")
        return self._client

    @property
    def database(self) -> AsyncDatabase[dict[str, Any]]:
        if self._database is None:
            raise RuntimeError("MongoDB has not been connected")
        return self._database

    def collection(self, name: str) -> AsyncCollection[dict[str, Any]]:
        if name not in COLLECTION_NAMES:
            raise KeyError(f"Unknown Network Monitor collection: {name}")
        return self.database[name]

    @property
    def users(self) -> AsyncCollection[dict[str, Any]]:
        return self.collection("users")

    @property
    def devices(self) -> AsyncCollection[dict[str, Any]]:
        return self.collection("devices")

    @property
    def metrics(self) -> AsyncCollection[dict[str, Any]]:
        return self.collection("metrics")

    @property
    def alerts(self) -> AsyncCollection[dict[str, Any]]:
        return self.collection("alerts")

    @property
    def logs(self) -> AsyncCollection[dict[str, Any]]:
        return self.collection("logs")

    @property
    def settings(self) -> AsyncCollection[dict[str, Any]]:
        return self.collection("settings")

    async def connect(self, *, create_indexes: bool = True) -> AsyncDatabase[dict[str, Any]]:
        """Connect, verify the server, and optionally ensure required indexes."""
        async with self._lock:
            if self.connected:
                return self.database

            client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(
                self.uri,
                appname="NetworkMonitor",
                tz_aware=True,
                serverSelectionTimeoutMS=self.server_selection_timeout_ms,
                connectTimeoutMS=self.connect_timeout_ms,
                maxPoolSize=self.max_pool_size,
                minPoolSize=self.min_pool_size,
                retryReads=True,
                retryWrites=True,
            )
            try:
                await client.admin.command("ping")
                self._client = client
                self._database = client[self.database_name]
                if create_indexes:
                    await self.ensure_indexes()
                return self.database
            except Exception:
                self._client = None
                self._database = None
                await client.close()
                raise

    async def disconnect(self) -> None:
        """Close the client and release its connection pool."""
        async with self._lock:
            client = self._client
            self._client = None
            self._database = None
            if client is not None:
                await client.close()

    async def health_check(self) -> dict[str, Any]:
        """Return a JSON-safe connection health result."""
        if not self.connected:
            return {"ok": False, "database": self.database_name, "error": "not connected"}
        try:
            result = await self.client.admin.command("ping")
            return {"ok": result.get("ok") == 1.0, "database": self.database_name}
        except PyMongoError as error:
            return {"ok": False, "database": self.database_name, "error": str(error)}

    async def ensure_indexes(self) -> None:
        """Create idempotent indexes used by the planned application queries."""
        metric_ttl = max(1, self.metric_retention_days) * 86400
        audit_ttl = max(1, self.audit_log_retention_days) * 86400
        await asyncio.gather(
            self.users.create_index("username", unique=True, name="users_username_unique"),
            self.users.create_index("email", unique=True, sparse=True, name="users_email_unique"),
            self.devices.create_index("address", unique=True, name="devices_address_unique"),
            self.devices.create_index([("status", ASCENDING), ("enabled", ASCENDING)], name="devices_status_enabled"),
            self.metrics.create_index([("device_id", ASCENDING), ("timestamp", DESCENDING)], name="metrics_device_timestamp"),
            self.metrics.create_index("timestamp", expireAfterSeconds=metric_ttl, name="metrics_timestamp_ttl"),
            self.alerts.create_index([("status", ASCENDING), ("opened_at", DESCENDING)], name="alerts_status_opened"),
            self.alerts.create_index([("device_id", ASCENDING), ("opened_at", DESCENDING)], name="alerts_device_opened"),
            self.logs.create_index("timestamp", expireAfterSeconds=audit_ttl, name="logs_timestamp_ttl"),
            self.settings.create_index("key", unique=True, name="settings_key_unique"),
        )


_manager: MongoDatabase | None = None


def get_mongodb() -> MongoDatabase:
    """Return the process-wide MongoDB manager configured from environment."""
    global _manager
    if _manager is None:
        import config

        _manager = MongoDatabase(
            config.MONGODB_URI,
            config.MONGODB_DATABASE,
            server_selection_timeout_ms=config.MONGODB_SERVER_SELECTION_TIMEOUT_MS,
            connect_timeout_ms=config.MONGODB_CONNECT_TIMEOUT_MS,
            max_pool_size=config.MONGODB_MAX_POOL_SIZE,
            min_pool_size=config.MONGODB_MIN_POOL_SIZE,
            metric_retention_days=config.METRIC_RETENTION_DAYS,
            audit_log_retention_days=config.AUDIT_LOG_RETENTION_DAYS,
        )
    return _manager


async def connect_to_mongodb() -> MongoDatabase | None:
    """Connect the global manager when MongoDB is enabled."""
    import config

    if not config.MONGODB_ENABLED:
        return None
    manager = get_mongodb()
    await manager.connect()
    return manager


async def close_mongodb() -> None:
    """Close the global manager if it was created."""
    if _manager is not None:
        await _manager.disconnect()

