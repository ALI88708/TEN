from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tek_core.capabilities import CapabilityLevel, Feature
from tek_core.providers.base import ProviderError
from tek_core.providers.notebook import NotebookProviderAdapter
from tek_core.providers.oci import OCIProviderAdapter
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


# --- OCI adapter (official OCI CLI as the real local client) ---


def test_oci_adapter_reports_unavailable_without_cli():
    adapter = OCIProviderAdapter(
        "oci-tenancy-a", "OCI Tenancy A", oci_path=None, tuel=FakeTuel(),
    )
    caps = adapter.inspect()
    assert caps.execution_method == "oci-cli"
    assert caps.level(Feature.API) is CapabilityLevel.UNAVAILABLE
    assert caps.level(Feature.EXECUTION) is CapabilityLevel.UNAVAILABLE
    assert not caps.supports(Feature.API)
    assert any("oci" in item.lower() for item in caps.limitations)
    with pytest.raises(ProviderError) as exc:
        adapter.execute(ExecutionRequest(argv=("ce", "instance", "list")))
    assert exc.value.code == "OCI_UNAVAILABLE"


def test_oci_cli_presence_does_not_prove_api_or_execution():
    adapter = OCIProviderAdapter(
        "oci-tenancy-a", "OCI Tenancy A",
        oci_path="/usr/bin/oci", config_dir="/nonexistent/oci-config",
        tuel=FakeTuel(),
    )
    caps = adapter.inspect()
    # A binary on disk never proves tenancy access; unknown stays unknown.
    assert caps.level(Feature.API) is CapabilityLevel.UNKNOWN
    assert caps.level(Feature.EXECUTION) is CapabilityLevel.UNKNOWN
    assert not caps.supports(Feature.API)
    assert not caps.supports(Feature.EXECUTION)
    assert caps.details["oci"]["config_present"] is False
    assert caps.resources == {}
    assert any("config" in item.lower() for item in caps.limitations)


def test_oci_execute_translates_to_cli_argv_with_profile_and_session():
    tuel = FakeTuel()
    adapter = OCIProviderAdapter(
        "oci-tenancy-a", "OCI Tenancy A",
        oci_path="/opt/oci/bin/oci", profile="AUDIT",
        config_dir="/home/audit/.oci", tuel=tuel,
    )
    result = adapter.execute(ExecutionRequest(
        argv=("ce", "instance", "list", "--compartment-id", "ocid1.x"),
        session_id="s7", input_text="ignored", timeout_s=9,
        env={"EXTRA": "1"},
    ))
    assert result.ok
    sent = tuel.requests[0]
    assert sent.argv == (
        "/opt/oci/bin/oci", "ce", "instance", "list", "--compartment-id", "ocid1.x",
    )
    assert sent.session_id == "s7"
    assert sent.timeout_s == 9
    assert sent.env["OCI_CLI_PROFILE"] == "AUDIT"
    # Compare as paths: str(Path(...)) is OS-native (backslashes on Windows).
    assert Path(sent.env["OCI_CLI_CONFIG_DIR"]) == Path("/home/audit/.oci")
    assert sent.env["EXTRA"] == "1"
    # The profile travels via the environment, so a caller-supplied
    # '--profile' in argv cannot override the adapter's configured profile.
    assert "--profile" not in sent.argv


@pytest.mark.parametrize("profile", ["", "-audit", "--profile"])
def test_oci_profile_cannot_be_interpreted_as_an_option(profile):
    with pytest.raises(ValueError, match="profile"):
        OCIProviderAdapter(
            "oci-tenancy-a", "OCI Tenancy A", oci_path="/usr/bin/oci", profile=profile,
        )


def test_oci_adapter_registers_with_provider_registry():
    registry = ProviderRegistry()
    adapter = OCIProviderAdapter("oci-tenancy-a", "OCI Tenancy A", oci_path=None)
    registry.register(adapter)
    assert registry.get("oci-tenancy-a") is adapter


@pytest.mark.skipif(shutil.which("oci") is None, reason="oci CLI not installed")
def test_oci_real_cli_help_executes_when_installed():
    """Evidence path: run the actual installed oci binary through a real Tuel.

    Skips (never silently passes) when this host has no *usable genuine*
    OCI CLI: an ``oci`` name on PATH can be an unrelated stub on some
    runners, and a failing CLI must not be reported as verified evidence.
    """
    adapter = OCIProviderAdapter("oci-local", "OCI Local")
    try:
        result = adapter.execute(ExecutionRequest(argv=("--help",), timeout_s=60))
    except Exception as exc:  # no usable CLI or execution layer on this host
        pytest.skip(f"no usable OCI CLI on this host: {exc}")
    if result.exit_code != 0 or "oci" not in result.stdout.lower():
        pytest.skip("the 'oci' found on PATH is not a genuine OCI CLI")
    assert result.status is ExecutionStatus.COMPLETED
    assert "oci" in result.stdout.lower()
