"""Bounded structured diagnostics without payloads or secret material."""
from __future__ import annotations

import threading
import time
from collections import deque


class MeshEventLog:
    def __init__(self, max_events=1000):
        self._events = deque(maxlen=int(max_events))
        self._lock = threading.Lock()

    def record(self, event: str, *, node_id="", route_id="", code="", reason=""):
        # Deliberately no message/payload/exception text fields: exception
        # strings can contain sensitive route or authentication information.
        with self._lock:
            self._events.append({
                "timestamp": time.time(), "event": str(event)[:64],
                "node_id": str(node_id)[:64], "route_id": str(route_id)[:64],
                "code": str(code)[:64], "reason": str(reason)[:160],
            })

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [dict(event) for event in self._events]
