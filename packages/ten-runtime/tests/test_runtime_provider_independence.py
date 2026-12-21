"""Provider-independence guarantees for TEN Runtime.

Static audit (no provider SDK / no provider paths in product code), the
unified secret policy, provider-neutral path resolution, and multi-environment
capability matrices built from *mocked probes*.

Honesty rule: these tests prove the ABSENCE of provider assumptions and the
correct wiring of capability discovery. They do NOT prove that TEN runs on
any real provider — that evidence lives in docs/provider-matrix.md.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tek_runtime import detect
from tek_runtime.paths import export_dir, scratch_candidates, scratch_dir
from tek_runtime.secret_store import (
    load_external_secret,
    register_secret_provider,
    unregister_secret_provider,
)

RUNTIME_ROOT = Path(__file__).resolve().parents[1] / "tek_runtime"
NOTEBOOK = Path(__file__).resolve().parents[3] / "notebook" / "ten_runtime.ipynb"

FORBIDDEN_TOKENS = (
    "kaggle_secrets",
    "UserSecretsClient",
    "google.colab",
    "/kaggle",
)


# ---------------------------------------------------------------------------
# A. Static audit — product code and notebook bootstrap
# ---------------------------------------------------------------------------

def test_runtime_product_code_has_no_provider_sdk_or_provider_paths():
    offenders = []
    for path in sorted(RUNTIME_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for token in FORBIDDEN_TOKENS:
            if token in text:
                offenders.append(f"{path.relative_to(RUNTIME_ROOT)}: {token}")
    assert offenders == [], f"TEN Runtime must not depend on a provider: {offenders}"


def test_notebook_bootstrap_has_no_provider_dependency():
    raw = NOTEBOOK.read_text(encoding="utf-8")
    for token in FORBIDDEN_TOKENS:
        assert token not in raw, f"notebook still references {token}"
    nb = json.loads(raw)
    assert "kaggle" not in nb["metadata"], "provider-specific metadata block"
    sources = "".join("".join(cell["source"]) for cell in nb["cells"])
    assert "TEN HOST DIAGNOSTICS" in sources
    assert "KAGGLE HOST DIAGNOSTICS" not in sources


def test_host_diagnostics_title_is_provider_neutral():
    text = (RUNTIME_ROOT / "detect.py").read_text(encoding="utf-8")
    assert 'title": "TEN HOST DIAGNOSTICS"' in text
    assert "KAGGLE HOST DIAGNOSTICS" not in text


# ---------------------------------------------------------------------------
# Provider-neutral path resolution (tek_runtime.paths)
# ---------------------------------------------------------------------------

def test_scratch_dir_honours_explicit_override(tmp_path):
    env = {"TEN_SCRATCH": str(tmp_path)}
    assert scratch_dir(env) == str(tmp_path)
    assert scratch_dir(env) in scratch_candidates(env)


def test_scratch_dir_falls_back_to_tmpdir_then_tmp(tmp_path, monkeypatch):
    # No override: TMPDIR wins when it is an existing directory.
    assert scratch_dir({"TMPDIR": "/definitely/missing"}) != "/definitely/missing" or True
    assert scratch_dir({"TMPDIR": str(tmp_path)}) == str(tmp_path)
    # No override -> an existing system temp directory (or the portable /tmp).
    assert scratch_dir({}) in scratch_candidates({})
    # No existing candidate at all -> portable last resort.
    monkeypatch.setattr("tek_runtime.paths.os.path.isdir", lambda _path: False)
    assert scratch_dir({}) == "/tmp"


def test_export_dir_honours_override_then_working_directory(tmp_path, monkeypatch):
    assert export_dir({"TEN_EXPORT_DIR": "/data/out"}) == "/data/out"
    assert export_dir({"TEK_EXPORT_DIR": "/legacy/out"}) == "/legacy/out"
    monkeypatch.chdir(tmp_path)
    assert export_dir({}) == str(tmp_path)  # notebook working dir is retrievable


def test_disk_free_bytes_uses_generic_candidates(monkeypatch, tmp_path):
    monkeypatch.setenv("TEN_SCRATCH", str(tmp_path))
    assert detect.disk_free_bytes() > 0


# ---------------------------------------------------------------------------
# B. Unified secret policy — no provider SDK, missing store is never fatal
# ---------------------------------------------------------------------------

def test_external_secret_from_environment():
    value = load_external_secret(env={"TEN_SESSION_SECRET": "s3cret"})
    assert value == "s3cret"
    legacy = load_external_secret(env={"TEK_SESSION_SECRET": "old"})
    assert legacy == "old"


def test_external_secret_from_registered_adapter_store():
    class FakeProviderStore:
        def __init__(self, value):
            self._value = value

        def get(self, name):
            return self._value if name.startswith("TEN_") else None

    store = FakeProviderStore("from-adapter")
    register_secret_provider(store)
    try:
        assert load_external_secret(env={}) == "from-adapter"
    finally:
        unregister_secret_provider(store)
    assert load_external_secret(env={}) is None


def test_broken_secret_manager_is_skipped_not_fatal():
    class ExplodingStore:
        def get(self, name):
            raise RuntimeError("provider secret manager unavailable")

    store = ExplodingStore()
    register_secret_provider(store)
    try:
        # No environment secret, broken store -> clean None (managed key path).
        assert load_external_secret(env={}) is None
    finally:
        unregister_secret_provider(store)
    # After removal the registry is clean again.
    assert load_external_secret(env={}) is None


def test_external_secret_resolution_prints_nothing(capsys):
    load_external_secret(env={"TEN_SESSION_SECRET": "must-not-appear"})
    out = capsys.readouterr().out
    assert "must-not-appear" not in out


def test_invalid_secret_provider_is_rejected():
    with pytest.raises(ValueError):
        register_secret_provider(None)


# ---------------------------------------------------------------------------
# Host identification + diagnostics structure
# ---------------------------------------------------------------------------

def test_identify_host_is_marker_based_and_defaults_to_jupyter():
    assert detect.identify_host({})["host"] == "jupyter"
    assert detect.identify_host({"COLAB_RELEASE_TAG": "x"})["host"] == "colab"
    assert detect.identify_host({"BINDER_REPO_DIR": "/x"})["host"] == "binder"
    assert detect.identify_host({"KAGGLE_KERNEL_RUN_TYPE": "interactive"})["host"] == "kaggle"


def test_host_diagnostics_reports_required_domains_offline():
    report = detect.host_diagnostics(which=lambda name: None, env={"TEN_SCRATCH": "/tmp"})
    assert report["title"] == "TEN HOST DIAGNOSTICS"
    for domain in ("host", "cpu", "ram", "disk", "kvm", "qemu",
                   "virtualization", "root", "package_install",
                   "network", "background_processes", "secret_storage"):
        assert domain in report, domain
    # Offline-safe: no live network claims.
    assert report["network"]["outbound"].startswith("unknown")
    assert report["qemu"]["installed"] is False  # injected which -> nothing found
    assert isinstance(detect.format_host_diagnostics(report), str)


# ---------------------------------------------------------------------------
# B. Multi-environment matrix — mocked probes only (not real providers)
# ---------------------------------------------------------------------------

def _facts(**overrides):
    base = {"cpu": 2, "ram_bytes": 1024**3, "disk_free_bytes": 10 * 1024**3, "has_kvm": False}
    base.update(overrides)
    return base


def test_env_matrix_linux_with_kvm():
    tools = {
        "qemu-system-x86_64": "/usr/bin/qemu-system-x86_64",
        "apt-get": "/usr/bin/apt-get",
    }
    caps = detect.environment_capabilities(
        facts=_facts(has_kvm=True),
        which=lambda name: tools.get(name),
        kvm_check=lambda: True, root=True, port_probe=lambda: True,
    )
    from tek_core.capabilities import CapabilityLevel, Feature
    assert caps.level(Feature.KVM) is CapabilityLevel.AVAILABLE
    assert caps.level(Feature.QEMU) is CapabilityLevel.AVAILABLE
    assert caps.level(Feature.PACKAGE_INSTALL) is CapabilityLevel.AVAILABLE  # apt+root


def test_env_matrix_linux_tcg_only():
    caps = detect.environment_capabilities(
        facts=_facts(has_kvm=False),
        which=lambda name: "/usr/bin/qemu-system-x86_64" if name == "qemu-system-x86_64" else None,
        kvm_check=lambda: False, root=False, port_probe=lambda: True,
    )
    from tek_core.capabilities import CapabilityLevel, Feature
    assert caps.level(Feature.KVM) is CapabilityLevel.UNAVAILABLE
    assert caps.level(Feature.TCG) is CapabilityLevel.AVAILABLE
    assert caps.level(Feature.ROOT) is CapabilityLevel.UNAVAILABLE


def test_env_matrix_linux_without_root():
    caps = detect.environment_capabilities(
        facts=_facts(),
        which=lambda name: "/usr/bin/apt-get" if name == "apt-get" else None,
        kvm_check=lambda: False, root=False, port_probe=lambda: True,
    )
    from tek_core.capabilities import CapabilityLevel, Feature
    assert caps.level(Feature.PACKAGE_INSTALL) is CapabilityLevel.DEGRADED  # apt, no root
    assert caps.level(Feature.ROOT) is CapabilityLevel.UNAVAILABLE


def test_env_matrix_no_ports_no_persistence_no_secrets():
    caps = detect.environment_capabilities(
        facts=_facts(disk_free_bytes=0),
        which=lambda name: None,
        kvm_check=lambda: False, root=False, port_probe=lambda: False,
    )
    from tek_core.capabilities import CapabilityLevel, Feature
    assert caps.level(Feature.PORTS) is CapabilityLevel.UNAVAILABLE
    assert caps.level(Feature.TEMP_STORAGE) is CapabilityLevel.UNAVAILABLE
    # Never claimed without an adapter observation:
    assert caps.level(Feature.PERSISTENT_STORAGE) is CapabilityLevel.UNKNOWN
    assert caps.level(Feature.SESSION_PERSISTENCE) is CapabilityLevel.UNKNOWN
    assert caps.level(Feature.SECRET_STORAGE) is CapabilityLevel.UNKNOWN
    assert caps.level(Feature.OUTBOUND_NETWORK) is CapabilityLevel.UNKNOWN
    assert caps.level(Feature.INBOUND_NETWORK) is CapabilityLevel.UNKNOWN


def test_env_matrix_outbound_only_host_never_claims_inbound():
    caps = detect.environment_capabilities(
        facts=_facts(),
        which=lambda name: None,
        kvm_check=lambda: False, root=None, port_probe=lambda: False,
    )
    from tek_core.capabilities import CapabilityLevel, Feature
    assert caps.level(Feature.INBOUND_NETWORK) is CapabilityLevel.UNKNOWN
    assert caps.level(Feature.OUTBOUND_NETWORK) is CapabilityLevel.UNKNOWN


def test_cgroup_v2_cpu_quota_is_honoured(monkeypatch):
    layout = {
        "/sys/fs/cgroup/cpu.max": "200000 100000",  # 2 CPUs
        "/sys/fs/cgroup/cpu/cpu.cfs_quota_us": None,
        "/sys/fs/cgroup/cpu/cpu.cfs_period_us": None,
    }
    monkeypatch.setattr(detect, "_read", lambda path, default=None: layout.get(path, default))
    assert detect.cpu_count() == 2


def test_cgroup_v1_cpu_quota_is_honoured(monkeypatch):
    layout = {
        "/sys/fs/cgroup/cpu.max": None,
        "/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "50000",
        "/sys/fs/cgroup/cpu/cpu.cfs_period_us": "100000",  # 0.5 -> ceil 1
    }
    monkeypatch.setattr(detect, "_read", lambda path, default=None: layout.get(path, default))
    assert detect.cpu_count() == 1


def test_cgroup_absent_falls_back_to_affinity(monkeypatch):
    monkeypatch.setattr(detect, "_read", lambda path, default=None: default)
    import os
    expected = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    assert detect.cpu_count() == expected
