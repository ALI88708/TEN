"""Route construction and end-to-end encrypted application sessions."""
from __future__ import annotations

import os

from cryptography.hazmat.primitives.asymmetric import x25519

from .crypto import SecureChannel, seal_for_node
from .identity import b64, canonical, identity_public, unb64
from .models import MeshError, Route
from .transport import _fresh_hello, _verify_hello, connect


class MeshApplication:
    """Endpoint-side E2E handshake plus an authenticated byte handler."""

    def __init__(self, identity, directory, handler=None, *, max_sessions=128):
        self.identity = identity
        self.directory = directory
        self.handler = handler or (lambda payload: payload)
        self.max_sessions = int(max_sessions)
        self._channels: dict[str, SecureChannel] = {}

    def _claim_session(self, route_id: str) -> None:
        import re
        import time

        if not re.fullmatch(r"[a-f0-9]{32}", route_id):
            raise MeshError("BAD_ROUTE", "Invalid endpoint route id.")
        expired = [
            key for key, channel in self._channels.items()
            if getattr(channel, "_expires", float("inf")) <= time.time()
        ]
        for key in expired:
            self._channels.pop(key, None)
        if route_id not in self._channels and len(self._channels) >= self.max_sessions:
            raise MeshError("SESSION_LIMIT", "The endpoint has reached its session capacity.")

    def __call__(self, route_id: str, message: dict) -> dict:
        kind = message["type"]
        if kind == "e2e_client_hello":
            self._claim_session(route_id)
            hello = message["hello"]
            client_id = hello["node_id"]
            # Revocation and trust are re-checked here: a node revoked after
            # opening its relay connection must not establish new E2E sessions.
            client_descriptor = self.directory.require_unrevoked(client_id)
            _verify_hello(identity_public(client_descriptor), hello)
            server_hello, private = _fresh_hello(self.identity, "server")
            server_hello.pop("signature")
            server_hello["signature"] = b64(self.identity.sign(
                canonical(hello) + canonical(server_hello)
            ))
            shared = private.exchange(
                x25519.X25519PublicKey.from_public_bytes(unb64(hello["ephemeral"]))
            )
            transcript = canonical(hello) + canonical(server_hello)
            self._channels[route_id] = SecureChannel.from_shared(
                shared, transcript, initiator=False,
            )
            return {"type": "e2e_server_hello", "hello": server_hello}
        if kind == "app_data":
            channel = self._channels.get(route_id)
            if channel is None:
                raise MeshError("NO_SESSION", "Complete the E2E handshake first.")
            payload = channel.decrypt(unb64(message["payload"]))
            response = self.handler(payload)
            if not isinstance(response, bytes):
                raise MeshError("BAD_HANDLER", "The endpoint handler must return bytes.")
            return {"type": "app_data", "payload": b64(channel.encrypt(response))}
        if kind == "close":
            self._channels.pop(route_id, None)
            return {"type": "closed"}
        raise MeshError("UNKNOWN_MESSAGE", f"Unsupported endpoint message: {kind}")


class MeshSession:
    """Controller-side route with an E2E channel hidden from every relay."""

    def __init__(self, identity, directory, route: Route, connection):
        self.identity = identity
        self.directory = directory
        self.route = route
        self.connection = connection
        self.route_id = os.urandom(16).hex()
        self.channel: SecureChannel | None = None
        self._cancelled = False
        self._last_error = ""

    def _send(self, message: dict, *, routed: bool = True) -> dict:
        # Provisioning uses route_begin/extend frames; application/E2E traffic
        # is wrapped in data frames that relays forward without interpretation.
        if routed:
            message = {"type": "data", "route_id": self.route_id, "message": message}
        else:
            message["route_id"] = self.route_id
        if self._cancelled:
            raise MeshError("CANCELLED", "This MESH session was cancelled.")
        try:
            self.connection.send_json(message)
            return self.connection.recv_json()
        except (OSError, TimeoutError) as exc:
            self._last_error = "CONNECTION_FAILED"
            raise MeshError(
                "CONNECTION_FAILED", "The MESH transport failed or timed out.",
            ) from exc

    def open(self) -> "MeshSession":
        if self.route.kind == "multi":
            relays = self.route.relay_ids
            first = self.directory.descriptor(relays[0])
            if self.connection is None:
                self.connection = connect(
                    self.identity, host=first["host"], port=first["port"],
                    peer_descriptor=first,
                )
            next_id = relays[1] if len(relays) > 1 else self.route.endpoint_id
            self._send({"type": "route_begin", "next_node": next_id}, routed=False)
            # The next extension is sealed for the newest tail relay, never
            # for an earlier hop that must merely forward it.
            current = next_id
            for index in range(1, len(relays)):
                next_node = (
                    relays[index + 1] if index + 1 < len(relays)
                    else self.route.endpoint_id
                )
                package = seal_for_node(
                    self.identity, self.directory.descriptor(current),
                    {"type": "route_begin", "route_id": self.route_id,
                     "next_node": next_node},
                )
                self._send({"type": "extend", "package": package}, routed=False)
                current = next_node
        self._open_e2e()
        return self

    def _open_e2e(self) -> None:
        hello, private = _fresh_hello(self.identity, "client")
        response = self._send({"type": "e2e_client_hello", "hello": hello})
        if response.get("type") != "e2e_server_hello":
            raise MeshError("HANDSHAKE_FAILED", "The endpoint did not complete the E2E handshake.")
        server_hello = response["hello"]
        endpoint = self.directory.require_unrevoked(self.route.endpoint_id)
        unsigned = {key: value for key, value in server_hello.items() if key != "signature"}
        identity_public(endpoint).verify(
            unb64(server_hello["signature"]), canonical(hello) + canonical(unsigned),
        )
        shared = private.exchange(
            x25519.X25519PublicKey.from_public_bytes(unb64(server_hello["ephemeral"]))
        )
        transcript = canonical(hello) + canonical(server_hello)
        self.channel = SecureChannel.from_shared(shared, transcript, initiator=True)

    def _assert_route_allowed(self) -> None:
        for node_id in (*self.route.relay_ids, self.route.endpoint_id):
            self.directory.require_unrevoked(node_id)

    def send(self, payload: bytes) -> bytes:
        if self.channel is None:
            raise MeshError("NO_SESSION", "Open the MESH session first.")
        self._assert_route_allowed()
        if not isinstance(payload, bytes):
            raise TypeError("MESH application payloads must be bytes")
        response = self._send({"type": "app_data", "payload": b64(self.channel.encrypt(payload))})
        if response.get("type") != "app_data":
            raise MeshError("CONNECTION_FAILED", "The endpoint did not return application data.")
        return self.channel.decrypt(unb64(response["payload"]))

    def cancel(self) -> None:
        """Cancellation is explicit and closes only this session's resources."""
        self._cancelled = True
        if self.connection is not None:
            self.connection.close()

    def status(self) -> dict:
        return {
            "kind": self.route.kind, "endpoint": self.route.endpoint_id,
            "relay_count": len(self.route.relay_ids), "open": not self._cancelled,
            "last_error": self._last_error,
        }

    def close(self) -> None:
        try:
            if self.connection is not None:
                self._send({"type": "close"})
        except Exception:
            pass
        if self.connection is not None:
            self.connection.close()
        self._cancelled = True


def open_direct(identity, directory, route: Route) -> MeshSession:
    descriptor = directory.require_unrevoked(route.endpoint_id)
    connection = connect(
        identity, host=descriptor["host"], port=descriptor["port"],
        peer_descriptor=descriptor,
    )
    return MeshSession(identity, directory, route, connection).open()


def open_multi(identity, directory, route: Route) -> MeshSession:
    return MeshSession(identity, directory, route, None).open()
