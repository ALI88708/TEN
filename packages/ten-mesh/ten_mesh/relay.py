"""Local real-TCP relay node with sealed route extension and forwarding."""
from __future__ import annotations

import hashlib
import re
import socket
import threading
import time

from .identity import canonical

from .crypto import unseal_from_node
from .events import MeshEventLog
from .models import MeshError
from .transport import accept, connect

_ROUTE_ID = re.compile(r"^[a-f0-9]{32}$")


class RelayServer:
    def __init__(
        self, identity, directory, *, application=None,
        max_routes=128, max_handshakes=64, idle_timeout_s=300,
        events=None,
    ):
        self.identity = identity
        self.directory = directory
        self.application = application
        self.events = events or MeshEventLog()
        self.max_routes = int(max_routes)
        self.idle_timeout_s = float(idle_timeout_s)
        self._handshake_slots = threading.BoundedSemaphore(max_handshakes)
        self._listener = None
        self._stop = threading.Event()
        self._thread = None
        self._routes: dict[str, object] = {}
        self._route_owners: dict[str, object] = {}
        self._used_extends: dict[str, float] = {}
        self._used_hellos: dict[str, float] = {}
        self._lock = threading.RLock()

    @property
    def address(self) -> tuple[str, int]:
        return self.identity.host, self.identity.port

    def start(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.identity.host, self.identity.port))
        listener.listen(64)
        listener.settimeout(0.5)
        self.identity.port = listener.getsockname()[1]
        self._listener = listener
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                client, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self._handshake_slots.acquire(blocking=False):
                client.close()
                continue
            threading.Thread(target=self._handle_client_bounded, args=(client,), daemon=True).start()

    def _handle_client_bounded(self, client):
        try:
            self._handle_client(client)
        finally:
            self._handshake_slots.release()

    def _handle_client(self, client):
        try:
            connection = accept(
                self.identity, client, self.directory,
                replay_guard=self._claim_hello, idle_timeout_s=self.idle_timeout_s,
            )
        except Exception:
            return
        owned_routes = set()
        try:
            while True:
                message = connection.recv_json()
                kind = message["type"]
                if self.application is not None and kind in (
                    "e2e_client_hello", "app_data", "close",
                ) and kind != "data":
                    response = self.application(
                        message.get("route_id", ""), message.get("message", message),
                    )
                    connection.send_json(response)
                elif kind == "route_begin":
                    next_id = self._route_begin(message, owner=connection)
                    if next_id is not None:
                        owned_routes.add(message["route_id"])
                    connection.send_json({"type": "extended", "route_id": message["route_id"]})
                elif kind == "extend":
                    route_id = message["route_id"]
                    self._assert_route_owner(route_id, connection, allow_missing=True)
                    with self._lock:
                        next_connection = self._routes.get(route_id)
                    if next_connection is not None:
                        next_connection.send_json(message)
                        response = next_connection.recv_json()
                    else:
                        command = unseal_from_node(
                            self.identity, self.directory, message["package"],
                        )
                        self._validate_extend(route_id, command)
                        fingerprint = hashlib.sha256(canonical(message["package"])).hexdigest()
                        with self._lock:
                            self._used_extends = {
                                key: seen for key, seen in self._used_extends.items()
                                if time.time() - seen < 60
                            }
                            if fingerprint in self._used_extends:
                                raise MeshError("REPLAYED_EXTEND", "This route extension was already used.")
                            self._used_extends[fingerprint] = time.time()
                        self._route_begin(command, owner=connection)
                        owned_routes.add(route_id)
                        response = {"type": "extended", "route_id": route_id}
                    connection.send_json(response)
                elif kind == "data":
                    route_id = message["route_id"]
                    self._assert_route_owner(route_id, connection)
                    with self._lock:
                        next_connection = self._routes.get(route_id)
                    if next_connection is not None:
                        next_connection.send_json(message)
                        response = next_connection.recv_json()
                    elif self.application is not None:
                        response = self.application(route_id, message.get("message", message))
                    else:
                        raise MeshError("UNKNOWN_ROUTE", "This relay has no such route.")
                    connection.send_json(response)
                elif kind == "close":
                    self._assert_route_owner(message["route_id"], connection)
                    self._close_route(message["route_id"])
                    return
                elif kind == "ping":
                    connection.send_json({"type": "pong"})
                else:
                    raise MeshError("UNKNOWN_MESSAGE", f"Unsupported MESH message: {kind}")
        except MeshError as exc:
            self.events.record("relay_error", node_id=self.identity.node_id, code=exc.code)
        except (OSError, ValueError):
            self.events.record("relay_error", node_id=self.identity.node_id, code="MALFORMED_FRAME")
        finally:
            connection.close()
            for route_id in owned_routes:
                self._close_route(route_id)

    def _claim_hello(self, hello: dict) -> None:
        fingerprint = hashlib.sha256(canonical(hello)).hexdigest()
        with self._lock:
            self._used_hellos = {
                key: seen for key, seen in self._used_hellos.items()
                if time.time() - seen < 60
            }
            if fingerprint in self._used_hellos:
                raise MeshError("REPLAYED_HANDSHAKE", "This handshake was already used.")
            self._used_hellos[fingerprint] = time.time()

    @staticmethod
    def _validate_extend(route_id: str, command: dict) -> None:
        if command.get("route_id") != route_id:
            raise MeshError(
                "ROUTE_MISMATCH", "The sealed extension belongs to another route.",
            )

    def _assert_route_owner(self, route_id: str, connection, *, allow_missing=False) -> None:
        with self._lock:
            if route_id not in self._routes:
                if self.application is not None or allow_missing:
                    return  # direct endpoint session or first sealed extension
                raise MeshError("UNKNOWN_ROUTE", "This relay has no such route.")
            if self._route_owners.get(route_id) is not connection:
                raise MeshError(
                    "ROUTE_ACCESS_DENIED", "This route belongs to another MESH connection.",
                )

    def _route_begin(self, message: dict, *, owner=None):
        route_id = message.get("route_id", "")
        if not _ROUTE_ID.fullmatch(route_id):
            raise MeshError("BAD_ROUTE", "A route id must be 32 lowercase hex characters.")
        with self._lock:
            if route_id not in self._routes and len(self._routes) >= self.max_routes:
                raise MeshError("ROUTE_LIMIT", "This relay has reached its route capacity.")
        next_id = message.get("next_node")
        if next_id is None:
            with self._lock:
                self._routes[route_id] = None
                self._route_owners[route_id] = owner
            return None
        descriptor = self.directory.require_unrevoked(next_id)
        next_connection = connect(
            self.identity, host=descriptor["host"], port=descriptor["port"],
            peer_descriptor=descriptor,
        )
        with self._lock:
            if route_id in self._routes:
                next_connection.close()
                raise MeshError("ROUTE_EXISTS", "This route id is already in use.")
            self._routes[route_id] = next_connection
            self._route_owners[route_id] = owner
        self.events.record("route_ready", node_id=self.identity.node_id, route_id=route_id)
        return next_id

    def _close_route(self, route_id: str) -> None:
        with self._lock:
            connection = self._routes.pop(route_id, None)
            self._route_owners.pop(route_id, None)
        if connection is not None:
            connection.close()

    def stop(self) -> None:
        self._stop.set()
        if self._listener is not None:
            self._listener.close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        with self._lock:
            routes = list(self._routes.values())
            self._routes.clear()
            self._route_owners.clear()
        for connection in routes:
            if connection is not None:
                connection.close()
        self.events.record("relay_stopped", node_id=self.identity.node_id)
