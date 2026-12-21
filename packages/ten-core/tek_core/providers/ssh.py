"""Generic remote-Linux provider adapter using an installed OpenSSH client.

No SSH server, key, public IP, or API is invented. If the local client is absent,
the adapter reports SSH unavailable. Remote resources remain unknown until a
real probe is added and executed; this class never fabricates them.
"""
from __future__ import annotations

import shlex
import shutil

from ..capabilities import CapabilityLevel, Feature, ProviderCapabilities
from ..tuel import ExecutionRequest, ExecutionResult, Tuel
from .base import ProviderAdapter, ProviderError, ProviderInfo

_DEFAULT_SSH = object()


def _quote(argument: str) -> str:
    """Always single-quote one remote argument, including embedded quotes."""
    return "'" + argument.replace("'", "'\"'\"'") + "'"


class SSHProviderAdapter(ProviderAdapter):
    def __init__(
        self,
        provider_id: str,
        display_name: str,
        *,
        host: str,
        user: str = "",
        port: int = 22,
        ssh_path=_DEFAULT_SSH,
        tuel: Tuel | None = None,
    ) -> None:
        super().__init__(ProviderInfo(provider_id, display_name, "ssh"))
        if not host:
            raise ValueError("host is required")
        if not 1 <= int(port) <= 65535:
            raise ValueError("port must be between 1 and 65535")
        self.host = host
        self.user = user
        if self.host.startswith("-"):
            raise ValueError("host must not start with '-' (SSH option injection risk)")
        if self.user.startswith("-"):
            raise ValueError("user must not start with '-' (SSH option injection risk)")
        self.port = int(port)
        self.ssh_path = shutil.which("ssh") if ssh_path is _DEFAULT_SSH else ssh_path
        self.tuel = tuel or Tuel()

    def inspect(self) -> ProviderCapabilities:
        available = bool(self.ssh_path)
        return ProviderCapabilities(
            self.info.provider_id,
            self.info.display_name,
            execution_method="ssh",
            features={
                Feature.SSH: CapabilityLevel.AVAILABLE if available else CapabilityLevel.UNAVAILABLE,
                # A local client does not prove that this remote host executes us.
                Feature.EXECUTION: CapabilityLevel.UNKNOWN if available else CapabilityLevel.UNAVAILABLE,
            },
            details={"ssh": {"host": self.host, "port": self.port, "user_supplied": bool(self.user)}},
            limitations=() if available else ("No usable ssh executable was found on the Controller.",),
        )

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        if not self.ssh_path:
            raise ProviderError("SSH_UNAVAILABLE", "No ssh executable is installed.")
        remote = shlex.quote(request.argv[0])
        if len(request.argv) > 1:
            remote += " " + " ".join(_quote(part) for part in request.argv[1:])
        if request.cwd:
            remote = f"cd {_quote(request.cwd)} && {remote}"
        if request.env:
            assignments = " ".join(_quote(f"{key}={value}") for key, value in request.env.items())
            remote = f"env {assignments} {remote}"
        destination = f"{self.user}@{self.host}" if self.user else self.host
        argv = (
            self.ssh_path, "-p", str(self.port),
            "-o", "BatchMode=yes",
            "-o", f"ConnectTimeout={max(1, int(request.timeout_s))}",
            destination, "--", remote,
        )
        translated = ExecutionRequest(
            argv=argv,
            timeout_s=request.timeout_s,
            session_id=request.session_id,
            input_text=request.input_text,
        )
        return self.tuel.execute(translated)
