"""Alert page and MongoDB-backed alert APIs."""

from __future__ import annotations

import tornado.web

from handlers import BaseHandler, JsonHandler, public_alert, record_event, utc_now
from handlers.websocket_handler import broadcast


class AlertsPageHandler(BaseHandler):
    @tornado.web.authenticated
    def get(self) -> None:
        self.render("alerts.html")


class AlertsApiHandler(JsonHandler):
    @tornado.web.authenticated
    async def get(self) -> None:
        alerts = await self.services["alerts"].get_alerts(limit=1000)
        missing_names = {
            str(alert.get("device_id"))
            for alert in alerts
            if alert.get("device_id") and not alert.get("device_name")
        }
        if missing_names:
            devices = await self.db.devices.find({}).to_list(length=5000)
            names = {str(device["_id"]): device.get("name", "") for device in devices}
            for alert in alerts:
                alert.setdefault("device_name", names.get(str(alert.get("device_id")), ""))
        self.write_json(
            {"alerts": [public_alert(alert) for alert in alerts], "updated_at": utc_now()}
        )


class AlertStatusApiHandler(JsonHandler):
    @tornado.web.authenticated
    async def patch(self) -> None:
        ids = self.json_body.get("ids", [])
        status = str(self.json_body.get("status", "")).lower()
        if not isinstance(ids, list) or status not in {"open", "acknowledged", "resolved"}:
            raise tornado.web.HTTPError(400, reason="Provide alert ids and a valid status")
        updated: list[str] = []
        for alert_id in ids[:1000]:
            if await self.services["alerts"].update_status(str(alert_id), status):
                updated.append(str(alert_id))
        await record_event(
            self.db,
            "info",
            f"{len(updated)} alert(s) marked {status}",
            user_id=self.current_user,
        )
        broadcast(self.app_state, {"type": "alert_updated", "ids": updated, "status": status})
        self.write_json({"updated": updated, "status": status})
