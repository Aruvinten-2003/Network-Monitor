"""Authentication and authorization operations backed by MongoDB."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import bcrypt
from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from database import MongoDatabase, serialize_document


ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "admin": frozenset({"*"}),
    "operator": frozenset(
        {
            "alerts:read",
            "alerts:update",
            "devices:read",
            "devices:update",
            "reports:read",
        }
    ),
    "viewer": frozenset({"alerts:read", "devices:read", "reports:read"}),
}


def _as_object_id(value: str | ObjectId) -> ObjectId:
    if isinstance(value, ObjectId):
        return value
    if not ObjectId.is_valid(value):
        raise ValueError("Invalid user id")
    return ObjectId(value)


def _public_user(user: dict[str, Any]) -> dict[str, Any]:
    safe_user = dict(user)
    safe_user.pop("password", None)
    return serialize_document(safe_user)


class AuthService:
    """Create users, verify credentials, and enforce role permissions."""

    def __init__(self, db: MongoDatabase) -> None:
        self.db = db

    async def create_user(
        self,
        username: str,
        email: str,
        password: str,
    ) -> dict[str, Any]:
        username = username.strip()
        email = email.strip().lower()
        if not username or not email or not password:
            raise ValueError("Username, email, and password are required")

        now = datetime.now(timezone.utc)
        user: dict[str, Any] = {
            "username": username,
            "email": email,
            "password": self.hash_password(password),
            "role": "viewer",
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        }
        try:
            result = await self.db.users.insert_one(user)
        except DuplicateKeyError as error:
            raise ValueError("Username or email already exists") from error

        user["_id"] = result.inserted_id
        return _public_user(user)

    async def authenticate_user(self, username: str, password: str) -> bool:
        user = await self.db.users.find_one({"username": username.strip()})
        if not user or user.get("is_active", True) is False:
            return False
        password_hash = user.get("password")
        return isinstance(password_hash, bytes) and self.verify_password(
            password,
            password_hash,
        )

    async def get_user(self, user_id: str | ObjectId) -> dict[str, Any] | None:
        user = await self.db.users.find_one({"_id": _as_object_id(user_id)})
        return _public_user(user) if user else None

    async def change_password(self, user_id: str | ObjectId, new_password: str) -> bool:
        if not new_password:
            raise ValueError("New password is required")
        result = await self.db.users.update_one(
            {"_id": _as_object_id(user_id)},
            {
                "$set": {
                    "password": self.hash_password(new_password),
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
        return result.matched_count > 0

    async def set_role(self, user_id: str | ObjectId, role: str) -> bool:
        role = role.strip().lower()
        if role not in ROLE_PERMISSIONS:
            raise ValueError(f"Unknown role: {role}")
        result = await self.db.users.update_one(
            {"_id": _as_object_id(user_id)},
            {"$set": {"role": role, "updated_at": datetime.now(timezone.utc)}},
        )
        return result.matched_count > 0

    async def set_active(self, user_id: str | ObjectId, is_active: bool) -> bool:
        result = await self.db.users.update_one(
            {"_id": _as_object_id(user_id)},
            {
                "$set": {
                    "is_active": bool(is_active),
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
        return result.matched_count > 0

    async def has_permission(self, user_id: str | ObjectId, permission: str) -> bool:
        user = await self.db.users.find_one(
            {"_id": _as_object_id(user_id), "is_active": {"$ne": False}},
            {"role": 1},
        )
        if not user:
            return False
        permissions = ROLE_PERMISSIONS.get(str(user.get("role", "viewer")), frozenset())
        return "*" in permissions or permission in permissions

    @staticmethod
    def hash_password(password: str) -> bytes:
        if not password:
            raise ValueError("Password is required")
        return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())

    @staticmethod
    def verify_password(password: str, hashed_password: bytes) -> bool:
        try:
            return bcrypt.checkpw(password.encode("utf-8"), hashed_password)
        except (TypeError, ValueError):
            return False
