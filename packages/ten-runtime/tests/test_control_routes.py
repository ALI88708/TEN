from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request

import pytest

from tek_runtime.authproxy import AuthProxy
from tek_runtime.crypto import generate_secret, make_cookie_value
from tek_runtime.operations import OperationError


class Operations:
    def __init__(self):
        self.actions = []

    def start(self, action):
        if action == "bad":
            raise OperationError("UNKNOWN_ACTION", "Unknown action")
        self.actions.append(action)
        return {"operation_id": "op_1", "action": action, "status": "accepted", "details": {}}

    def status(self):
        return {"operation_id": "op_1", "action": "reset", "status": "completed", "details": {}}


@pytest.fixture
def proxy():
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("port 6080 busy")
    secret = generate_secret()
    instance = AuthProxy(secret=secret, operations=Operations())
    instance.start()
    instance.mark_ready("s_CONTROL", "{}", "control.example")
    try:
        yield instance, secret
    finally:
        instance.stop()


def request(method, path, *, secret=None, body=None, origin="https://control.example"):
    headers = {"Origin": origin, "Content-Type": "application/json"}
    if secret is not None:
        cookie = make_cookie_value(secret, "s_CONTROL", int(time.time()) + 900)
        headers["Cookie"] = f"tek_session={cookie}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("http://127.0.0.1:6080" + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_control_requires_authentication_and_valid_origin(proxy):
    _, secret = proxy
    assert request("POST", "/tek/control", body={"action": "reset"})[0] == 401
    assert request("POST", "/tek/control", secret=secret, body={"action": "reset"}, origin="https://evil.example")[0] == 403


def test_reset_is_accepted_and_status_is_not_fake_success(proxy):
    instance, secret = proxy
    code, body = request("POST", "/tek/control", secret=secret, body={"action": "reset"})
    assert code == 202
    assert body["status"] == "accepted"
    assert instance.operations.actions == ["reset"]
    code, body = request("GET", "/tek/control", secret=secret)
    assert code == 200 and body["status"] == "completed"


def test_unknown_action_and_unavailable_operations_are_safe_errors(proxy):
    _, secret = proxy
    assert request("POST", "/tek/control", secret=secret, body={"action": "bad"})[0] == 400
    assert request("POST", "/tek/control", secret=secret, body={"action": "reset"}, origin="")[0] == 202


def test_control_is_unavailable_when_runtime_has_no_operation_manager():
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("port 6080 busy")
    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.start()
    proxy.mark_ready("s_CONTROL", "{}", "control.example")
    try:
        assert request("POST", "/tek/control", secret=secret, body={"action": "reset"})[0] == 501
    finally:
        proxy.stop()
