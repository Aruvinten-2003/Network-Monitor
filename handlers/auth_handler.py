"""MongoDB-backed login and logout handlers."""

from __future__ import annotations

from datetime import datetime, timezone

import tornado.web

from handlers import BaseHandler, record_event


class LoginHandler(BaseHandler):
    def get(self) -> None:
        if self.current_user:
            self.redirect("/")
            return
        self.render("login.html", error="")

    async def post(self) -> None:
        username_input = self.get_body_argument("username", "").strip()
        password = self.get_body_argument("password", "")
        if not username_input or not password:
            self.set_status(400)
            self.render("login.html", error="Username and password are required")
            return

        auth_service = self.services["auth"]
        user = await self.db.users.find_one(
            {"$or": [{"username": username_input}, {"email": username_input.lower()}]}
        )
        if user is None and await self.db.users.count_documents({}) == 0:
            email = username_input.lower() if "@" in username_input else f"{username_input}@localhost"
            created = await auth_service.create_user(username_input, email, password)
            await auth_service.set_role(created["_id"], "admin")
            user = await self.db.users.find_one({"_id": self._as_user_id(created["_id"])})

        authenticated = bool(
            user
            and await auth_service.authenticate_user(str(user.get("username", "")), password)
        )
        if not authenticated or user is None:
            self.set_status(401)
            self.render("login.html", error="Invalid username or password")
            return

        await self.db.users.update_one(
            {"_id": user["_id"]},
            {"$set": {"last_login": datetime.now(timezone.utc)}},
        )
        await record_event(
            self.db,
            "info",
            "User signed in",
            user_id=user["_id"],
            details={"username": user.get("username")},
        )
        remember = self.get_body_argument("remember", "") == "true"
        self.set_secure_cookie(
            "network_monitor_user",
            str(user["_id"]),
            expires_days=30 if remember else None,
            httponly=True,
            samesite="Lax",
            secure=self.request.protocol == "https",
        )
        self.redirect(self.get_argument("next", "/"))

    @staticmethod
    def _as_user_id(value: str):
        from bson import ObjectId

        return ObjectId(value)


class LogoutHandler(BaseHandler):
    async def get(self) -> None:
        user_id = self.current_user
        self.clear_cookie("network_monitor_user")
        if user_id:
            await record_event(self.db, "info", "User signed out", user_id=user_id)
        self.redirect("/login")
