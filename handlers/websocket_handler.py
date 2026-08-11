"""Authenticated live dashboard WebSocket handler."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

import tornado.websocket


def broadcast(app_state: dict[str, Any], message: dict[str, Any]) -> None:
    stale = []
    encoded = json.dumps(message, ensure_ascii=False)
    for client in set(app_state.get("websockets", set())):
        try:
            client.write_message(encoded)
        except tornado.websocket.WebSocketClosedError:
            stale.append(client)
    for client in stale:
        app_state["websockets"].discard(client)


class StatusWebSocketHandler(tornado.websocket.WebSocketHandler):
    @property
    def app_state(self) -> dict[str, Any]:
        return self.settings["app_state"]

    def check_origin(self, origin: str) -> bool:
        return urlparse(origin).netloc == self.request.host

    def open(self) -> None:
        if not self.get_secure_cookie("network_monitor_user"):
            self.close(code=4001, reason="Authentication required")
            return
        self.set_nodelay(True)
        self.app_state["websockets"].add(self)
        self.write_message(json.dumps({"type": "connected", "message": "Live updates connected"}))

    def on_message(self, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return
        if payload.get("type") == "ping":
            self.write_message(json.dumps({"type": "pong", "timestamp": payload.get("timestamp")}))

    def on_close(self) -> None:
        self.app_state["websockets"].discard(self)
