from __future__ import annotations

import socket
import time

import pytest

from tek_controller.connect import (
    ConnectError,
    build_kickoff_url,
    control_vm,
    fetch_control,
    fetch_status,
)
from tek_controller.crypto import generate_secret, make_cookie_value
from tek_runtime.authproxy import AuthProxy
from tek_runtime.operations import OperationError

HOST = "127.0.0.1:6080"
SESSION = "s_CONTROL"


class Operations:
    def __init__(self):
        self.actions = []
        self.result = {"operation_id": "op_1", "action": "reset", "status": "completed", "details": {}}

    def start(self, action):
        if action == "unknown":
            raise OperationError("UNKNOWN_ACTION", "Unknown action")
        self.actions.append(action)
        return {"operation_id": "op_1", "action": action, "status": "accepted", "details": {}}

    def status(self):
        return self.result


@pytest.fixture
def proxy():
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("port 6080 busy")
    secret = generate_secret()
    instance = AuthProxy(secret=secret, operations=Operations())
    instance.start()
    instance.mark_ready(SESSION, "{}", "127.0.0.1:6080")
    try:
        yield instance, secret
    finally:
        instance.stop()


def cookie(secret):
    return make_cookie_value(secret, SESSION, int(time.time()) + 900)


def test_kickoff_supports_loopback_http_only():
    url = build_kickoff_url(generate_secret(), HOST, scheme="http")
    assert url.startswith("http://127.0.0.1:6080/tek/kickoff?")
    with pytest.raises(ValueError):
        build_kickoff_url(generate_secret(), "public.example", scheme="http")


def test_status_uses_the_authenticated_runtime_endpoint(proxy):
    _, secret = proxy
    status = fetch_status(secret, HOST, cookie(secret), scheme="http")
    assert status["state"] == "ready"
    with pytest.raises(ConnectError) as exc:
        fetch_status(secret, HOST, "bad-cookie", scheme="http")
    assert exc.value.code == "AUTH_FAILED"


def test_control_returns_accepted_not_false_completion_and_polls_real_status(proxy):
    instance, secret = proxy
    result = control_vm(secret, HOST, cookie(secret), "reset", scheme="http")
    assert result["status"] == "accepted"
    assert instance.operations.actions == ["reset"]
    status = fetch_control(secret, HOST, cookie(secret), scheme="http")
    assert status["status"] == "completed"


def test_control_surfaces_operation_failures(proxy):
    instance, secret = proxy
    instance.operations.result = {
        "operation_id": "op_2", "action": "export", "status": "failed",
        "details": {"code": "DISK_NOT_FOUND", "message": "No disk"},
    }
    status = fetch_control(secret, HOST, cookie(secret), scheme="http")
    assert status["status"] == "failed"
    assert status["details"]["code"] == "DISK_NOT_FOUND"


def test_control_rejects_unsupported_actions_before_network(secret=generate_secret()):
    with pytest.raises(ValueError):
        control_vm(secret, HOST, "cookie", "destroy", scheme="http")
