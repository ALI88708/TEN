"""Oracle Cloud Infrastructure provider adapter using the official OCI CLI.

This follows the same discipline as the SSH adapter: it wraps a real local
client (Oracle's ``oci`` command-line interface) and never invents a cloud
API, credential, tenancy, or resource. The CLI must be installed for the
adapter to be available, and even then capability observations stay
``unknown`` until a real probe against the configured tenancy has run —
a binary on disk proves nothing about the remote account.

Credentials are the user's own (OCI config file / instance principal); this
adapter never fabricates, stores, or transmits them. Provider-specific
behaviour lives entirely in this file; Core only sees ``ProviderAdapter``.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from ..capabilities import CapabilityLevel, Feature, ProviderCapabilities
from ..tuel import ExecutionRequest, ExecutionResult, Tuel
from .base import ProviderAdapter, ProviderError, ProviderInfo

_DEFAULT_OCI = object()


def _default_config_dir() -> Path:
    return Path(os.environ.get("OCI_CLI_CONFIG_DIR") or Path.home() / ".oci")


class OCIProviderAdapter(ProviderAdapter):
    """Execute OCI CLI commands through TUEL with honest capability reporting."""

    def __init__(
        self,
        provider_id: str,
        display_name: str,
        *,
        oci_path=_DEFAULT_OCI,
        profile: str = "DEFAULT",
        config_dir: str | os.PathLike[str] | None = None,
        tuel: Tuel | None = None,
    ) -> None:
        super().__init__(ProviderInfo(provider_id, display_name, "oci-cli"))
        if not profile or profile.startswith("-"):
            raise ValueError("profile must be a non-empty value that does not start with '-'")
        self.profile = str(profile)
        self.oci_path = shutil.which("oci") if oci_path is _DEFAULT_OCI else oci_path
        self.config_dir = Path(config_dir) if config_dir is not None else _default_config_dir()
        self.tuel = tuel or Tuel()

    def _config_present(self) -> bool:
        """Observe whether a user OCI config file exists; never read or invent one."""
        candidate = self.config_dir / "config"
        try:
            return candidate.is_file()
        except OSError:
            return False

    def inspect(self) -> ProviderCapabilities:
        available = bool(self.oci_path)
        config_present = self._config_present()
        limitations: tuple[str, ...] = ()
        if not available:
            limitations = (
                "The Oracle Cloud 'oci' CLI was not found on this machine; "
                "install it to enable this adapter.",
            )
        elif not config_present:
            limitations = (
                "No OCI config file was observed in the configured config directory; "
                "CLI presence alone does not prove API access.",
            )
        return ProviderCapabilities(
            self.info.provider_id,
            self.info.display_name,
            execution_method="oci-cli",
            features={
                # A local CLI never proves that the API or execution works for
                # this tenancy; that requires a real probe, which has not run.
                Feature.API: (
                    CapabilityLevel.UNKNOWN if available else CapabilityLevel.UNAVAILABLE
                ),
                Feature.EXECUTION: (
                    CapabilityLevel.UNKNOWN if available else CapabilityLevel.UNAVAILABLE
                ),
            },
            details={
                "oci": {
                    "cli": self.oci_path,
                    "profile": self.profile,
                    "config_present": config_present,
                    "config_dir": str(self.config_dir),
                },
            },
            limitations=limitations,
        )

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        if not self.oci_path:
            raise ProviderError(
                "OCI_UNAVAILABLE",
                "The Oracle Cloud 'oci' CLI is not installed; cannot execute.",
            )
        if not request.argv:
            raise ValueError("argv must contain an executable")
        # argv is passed to the CLI as a list (no shell), so option injection
        # into a shell is impossible. The profile travels in the environment
        # so a caller-supplied '--profile' cannot silently override it.
        translated = ExecutionRequest(
            argv=(self.oci_path, *request.argv),
            timeout_s=request.timeout_s,
            session_id=request.session_id,
            env={
                **dict(request.env),
                "OCI_CLI_PROFILE": self.profile,
                "OCI_CLI_CONFIG_DIR": str(self.config_dir),
            },
            input_text=request.input_text,
        )
        return self.tuel.execute(translated)
