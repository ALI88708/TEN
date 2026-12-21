from __future__ import annotations

import pytest

from tek_core.capabilities import CapabilityLevel, Feature
from tek_core.providers.base import ProviderError
from tek_core.providers.notebook import NotebookProviderAdapter
from tek_core.providers.registry import ProviderRegistry
from tek_core.providers.ssh import SSHProviderAdapter
from tek_core.tuel import ExecutionRequest, ExecutionResult, ExecutionStatus


def test_registry_rejects_accidental_replacement():
    registry = ProviderRegistry()
    adapter = NotebookProviderAdapter("notebook-a", "Notebook A")
    registry.register(adapter)
    assert registry.names() == ("notebook-a",)
    assert registry.get("notebook-a") is adapter
    with pytest.raises(ProviderError) as exc:
        registry.register(adapter)
    assert exc.value.code == "PROVIDER_ALREADY_REGISTERED"
    with pytest.raises(ProviderError) as exc:
        registry.get("missing")
    assert exc.value.code == "PROVIDER_NOT_FOUND"


def test_notebook_execution_is_honestly_manual_and_does_not_invent_resources():
    adapter = NotebookProviderAdapter("hosted-x", "Hosted X")
    caps = adapter.inspect()
    assert caps.execution_method == "manual-notebook"
    assert caps.level(Feature.API) is CapabilityLevel.MANUAL
    assert caps.level(Feature.KVM) is CapabilityLevel.UNKNOWN
    assert caps.resources == {}
    with pytest.raises(ProviderError) as exc:
        adapter.execute(ExecutionRequest(argv=("echo", "hello")))
    assert exc.value.code == "MANUAL_EXECUTION_REQUIRED"
    assert "notebook" in exc.value.message.lower()


class FakeTuel:
    def __init__(self):
        self.requests = []

    def execute(self, request):
        self.requests.append(request)
        return ExecutionResult(
            execution_id="exec_fake", status=ExecutionStatus.COMPLETED,
            exit_code=0, stdout="ok", stderr="", duration_s=0.01,
            session_id=request.session_id,
        )


def test_ssh_adapter_quotes_remote_arguments_and_preserves_session_and_input():
    tuel = FakeTuel()
    adapter = SSHProviderAdapter(
        "server-a", "Server A", host="example.org", user="alice", port=2222,
        ssh_path="/usr/bin/ssh", tuel=tuel,
    )
    result = adapter.execute(ExecutionRequest(
        argv=("printf", "%s", "two words;$(harmless)"), session_id="s9",
        input_text="payload", timeout_s=12,
    ))
    assert result.ok
    sent = tuel.requests[0]
    assert sent.session_id == "s9"
    assert sent.input_text == "payload"
    assert sent.timeout_s == 12
    assert sent.argv[:7] == (
        "/usr/bin/ssh", "-p", "2222", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12",
    )
    assert sent.argv[7] == "alice@example.org"
    remote = sent.argv[-1]
    assert "'two words;$(harmless)'" in remote
    assert remote.startswith("printf '%s' ")


def test_ssh_client_presence_does_not_prove_remote_execution_capability():
    adapter = SSHProviderAdapter(
        "server-a", "Server A", host="unreachable.example", ssh_path="/usr/bin/ssh", tuel=FakeTuel(),
    )
    caps = adapter.inspect()
    assert caps.level(Feature.SSH) is CapabilityLevel.AVAILABLE
    assert caps.level(Feature.EXECUTION) is CapabilityLevel.UNKNOWN
    assert not caps.supports(Feature.EXECUTION)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"host": "-oProxyCommand=calc.exe"},
        {"host": "example.org", "user": "-oProxyCommand=calc.exe"},
    ],
)
def test_ssh_destination_cannot_be_interpreted_as_an_option(kwargs):
    with pytest.raises(ValueError, match="must not start with"):
        SSHProviderAdapter("server-a", "Server A", ssh_path="/usr/bin/ssh", **kwargs)


def test_ssh_adapter_reports_unavailable_when_no_ssh_client_exists():
    adapter = SSHProviderAdapter(
        "server-a", "Server A", host="example.org", ssh_path=None, tuel=FakeTuel(),
    )
    caps = adapter.inspect()
    assert caps.level(Feature.SSH) is CapabilityLevel.UNAVAILABLE
    assert not caps.supports(Feature.SSH)
    assert any("ssh" in item.lower() for item in caps.limitations)
    with pytest.raises(ProviderError) as exc:
        adapter.execute(ExecutionRequest(argv=("uname",)))
    assert exc.value.code == "SSH_UNAVAILABLE"
