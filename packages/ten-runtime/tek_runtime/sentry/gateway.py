"""Per-VM SENTRY gateway: unbridged TAP, nftables, NAT and local DHCP/DNS.

Nothing is marked Protected until the TAP, firewall and dnsmasq all verify. Any
setup or health failure removes the data path. QEMU never receives an active TAP
from a degraded gateway; its caller falls back to ``restrict=on`` instead.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..secret_store import sanitized_child_env
from .capabilities import SentryCapabilities, detect_capabilities
from .models import (
    STATE_FAILED,
    STATE_ISOLATED,
    STATE_PROTECTED,
    STATE_UNSUPPORTED,
    SentryError,
)
from .policy import SentryPolicy

_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise SentryError("INVALID_OWNER", "SENTRY runtime/VM ids must be safe identifiers.")
    return value


def default_state_root() -> Path:
    if os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0:
        return Path("/run/ten-sentry")
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return Path(tempfile.gettempdir()) / f"ten-sentry-{uid}"


def _secure_directory(path: Path) -> None:
    """Root-owned, non-symlink 0700 directory for privileged network state."""
    if path.is_symlink():
        raise SentryError("UNSAFE_STATE", f"Refusing symlinked SENTRY directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise SentryError("UNSAFE_STATE", "SENTRY directory changed into a symlink.")
    if os.name == "posix":
        stat = path.stat()
        if hasattr(os, "geteuid") and stat.st_uid != os.geteuid():
            raise SentryError("UNSAFE_STATE", "SENTRY directory has an unexpected owner.")
        os.chmod(path, 0o700)


class _ExclusiveFile:
    """Small host-wide lock (flock on POSIX) for forwarding registry updates."""

    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def __enter__(self):
        _secure_directory(self.path.parent)
        self.handle = self.path.open("a+")
        if os.name == "posix":
            import fcntl

            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        elif os.name == "nt":
            # Windows has no flock(); use a byte-range lock so the registry is
            # still mutually exclusive across processes (released by the OS if
            # the holder dies).
            import msvcrt
            import time as _time

            self.handle.seek(0, os.SEEK_END)
            if self.handle.tell() == 0:
                self.handle.write("\0")
                self.handle.flush()
            self.handle.seek(0)
            while True:
                try:
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    _time.sleep(0.05)
        return self

    def __exit__(self, *_args):
        if self.handle is not None:
            try:
                if os.name == "posix":
                    import fcntl

                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
                elif os.name == "nt":
                    import msvcrt

                    self.handle.seek(0)
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                self.handle.close()


@dataclass(frozen=True, slots=True)
class GatewayConfig:
    runtime_id: str
    vm_id: str
    tap_name: str
    table: str
    subnet: str
    gateway_ip: str
    guest_ip: str
    state_path: Path
    run_dir: Path

    @classmethod
    def allocate(cls, runtime_id: str, vm_id: str, state_root: str | Path, *, slot: int = 1):
        runtime_id, vm_id = _identifier(runtime_id), _identifier(vm_id)
        if not isinstance(slot, int) or slot < 1:
            raise SentryError("INVALID_OWNER", "SENTRY address slot must be a positive integer.")
        digest = hashlib.sha256(f"{runtime_id}:{vm_id}:{slot}".encode()).hexdigest()
        tap = "ts" + digest[:10]
        table = "ts_" + digest[:12]
        # Runtime/VM identity participates in allocation: default VMs never
        # receive the same subnet merely because both use slot 1.
        base = ipaddress.ip_network("10.128.0.0/9")
        index = (int(digest[:8], 16) + slot - 1) % (2 ** 21)
        subnet = ipaddress.ip_network((int(base.network_address) + index * 4, 30))
        state_root = Path(state_root)
        return cls(
            runtime_id=runtime_id, vm_id=vm_id, tap_name=tap, table=table,
            subnet=str(subnet), gateway_ip=str(subnet[1]), guest_ip=str(subnet[2]),
            state_path=state_root / f"{runtime_id}-{vm_id}-{slot}.json",
            run_dir=state_root / "run" / tap,
        )


class LinuxRunner:
    """No shell, bounded output/time, and no inherited TEN credentials."""

    def __call__(self, args, *, input_text=None):
        try:
            result = subprocess.run(
                list(args), input=input_text, text=True, capture_output=True,
                timeout=20, env=sanitized_child_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SentryError("COMMAND_FAILED", f"{args[0]} could not be executed.") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "")[-500:]
            raise SentryError("COMMAND_FAILED", f"{args[0]} failed: {detail}")
        return result.stdout


class SentryGateway:
    def __init__(
        self,
        *,
        runtime_id: str,
        vm_id: str,
        config: GatewayConfig | None = None,
        policy: SentryPolicy | None = None,
        capabilities: SentryCapabilities | None = None,
        runner=None,
        process_factory=subprocess.Popen,
        ensure_tools=None,
    ) -> None:
        self.config = config or GatewayConfig.allocate(
            runtime_id, vm_id, default_state_root(),
        )
        self.policy = policy or SentryPolicy()
        self._capabilities = capabilities
        self._runner = runner or LinuxRunner()
        self._process_factory = process_factory
        self._ensure_tools = ensure_tools
        self._process = None
        self._tap_created = False
        self._firewall_applied = False
        self._forwarding_registered = False
        self._previous_forward = "0"
        self._active = False
        self._ruleset_baseline = None
        self._cleanup_errors: list[str] = []
        self._dnsmasq_args: list[str] = []
        self._state = STATE_ISOLATED
        self._reasons: list[str] = []

    @property
    def active(self) -> bool:
        return self._active

    @property
    def state(self) -> str:
        return self._state

    def _detect(self) -> SentryCapabilities:
        if self._capabilities is None:
            self._capabilities = detect_capabilities()
        return self._capabilities

    def _run(self, *args, input_text=None):
        return self._runner(list(args), input_text=input_text)

    def start(self) -> dict:
        if not isinstance(self.policy, SentryPolicy):
            self._state = STATE_FAILED
            self._reasons = ["Invalid or corrupted SENTRY policy."]
            return self.status()
        capabilities = self._detect()
        if capabilities.mode == "unsupported":
            self._state = STATE_UNSUPPORTED
            self._reasons = list(capabilities.missing)
            return self.status()
        if not capabilities.full_secure_egress:
            capabilities = self._try_install_tools(capabilities)
        if not capabilities.full_secure_egress:
            self._state = STATE_ISOLATED
            self._reasons = list(capabilities.missing)
            return self.status()
        try:
            self._cleanup_stale_state()
            self._setup()
            self._active = True
            self._state = STATE_PROTECTED
            self._save_state()
        except SentryError as exc:
            self._reasons = [exc.message]
            self._state = STATE_FAILED
            self.stop(preserve_state=True)
        except Exception:
            self._reasons = ["SENTRY initialization failed unexpectedly."]
            self._state = STATE_FAILED
            self.stop(preserve_state=True)
        return self.status()

    def _try_install_tools(self, capabilities):
        missing_tools = {"ip", "nftables", "dnsmasq"}.intersection(capabilities.missing)
        if (
            missing_tools and capabilities.root and capabilities.cap_net_admin
            and shutil.which("apt-get")
        ):
            try:
                if self._ensure_tools is not None:
                    self._ensure_tools()
                else:
                    from ..deps import ensure_sentry

                    ensure_sentry()
                self._capabilities = detect_capabilities()
                return self._capabilities
            except Exception as exc:
                self._reasons = [f"SENTRY tool installation failed: {type(exc).__name__}"]
        return capabilities

    def _setup(self) -> None:
        config = self.config
        _secure_directory(config.state_path.parent)
        _secure_directory(config.run_dir)
        routes = self._run("ip", "route", "show")
        if config.subnet in routes or f"{config.gateway_ip}/30" in routes:
            raise SentryError(
                "ADDRESS_CONFLICT", f"The guest subnet {config.subnet} is already routed."
            )
        self._run("ip", "tuntap", "add", "dev", config.tap_name, "mode", "tap")
        self._tap_created = True
        self._run("ip", "addr", "replace", f"{config.gateway_ip}/30", "dev", config.tap_name)
        self._run("ip", "link", "set", "dev", config.tap_name, "mtu", "1500")
        self._run("ip", "link", "set", "dev", config.tap_name, "up")
        # Guest-only IPv6 control. Host and other interfaces are untouched.
        self._run("sysctl", "-q", "-w", f"net.ipv6.conf.{config.tap_name}.disable_ipv6=1")
        self._register_forwarding()
        rules = self.policy.nftables_rules(
            table=config.table, tap_name=config.tap_name, guest_subnet=config.subnet,
        )
        self._run("nft", "-f", "-", input_text=rules)
        self._firewall_applied = True
        self._ruleset_baseline = self._read_ruleset()
        self._start_dnsmasq()
        if not self._verify():
            raise SentryError("HEALTH_FAILED", "SENTRY did not pass its isolation health checks.")

    def _start_dnsmasq(self) -> None:
        config = self.config
        config.run_dir.mkdir(parents=True, exist_ok=True)
        conf = config.run_dir / "dnsmasq.conf"
        lease = config.run_dir / "leases"
        content = "\n".join([
            f"interface={config.tap_name}",
            "bind-interfaces",
            "no-dhcp-interface=lo",
            "dhcp-authoritative",
            f"dhcp-range={config.guest_ip},{config.guest_ip},255.255.255.252,1h",
            f"dhcp-option=3,{config.gateway_ip}",
            f"dhcp-option=6,{config.gateway_ip}",
            f"dhcp-leasefile={lease}",
            "domain-needed",
            "bogus-priv",
            "stop-dns-rebind",
            "no-hosts",
            "log-queries=no",
        ]) + "\n"
        fd, temporary = tempfile.mkstemp(dir=config.run_dir, prefix=".dnsmasq-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name == "posix":
                os.chmod(temporary, 0o600)
            os.replace(temporary, conf)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        log = (config.run_dir / "dnsmasq.log").open("a", encoding="utf-8")
        self._dnsmasq_args = ["dnsmasq", "--keep-in-foreground", f"--conf-file={conf}"]
        try:
            self._process = self._process_factory(
                self._dnsmasq_args,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                env=sanitized_child_env(),
            )
        finally:
            log.close()
        if self._process.poll() is not None:
            raise SentryError("DNS_FAILED", "The per-VM dnsmasq did not start.")

    def _read_ruleset(self):
        """Complete effective ruleset, not a presence/marker check."""
        output = self._run("nft", "-j", "list", "table", "inet", self.config.table)
        try:
            return json.loads(output)
        except ValueError:
            # Fake runners and older nft builds may return canonical text. The
            # full normalized payload is still compared, never a few markers.
            return "\n".join(line.strip() for line in output.splitlines() if line.strip())

    def _verify(self) -> bool:
        try:
            self._run("ip", "link", "show", "dev", self.config.tap_name)
            current = self._read_ruleset()
        except SentryError:
            return False
        if self._ruleset_baseline is None or current != self._ruleset_baseline:
            return False
        return self._process is not None and self._process.poll() is None

    def health(self) -> dict:
        if self._active and not self._verify():
            self._state = STATE_FAILED
            self._reasons = ["Gateway/firewall/DNS health check failed; data path removed."]
            self.stop(preserve_state=True)
        return self.status()

    def qemu_argv(self) -> list[str]:
        if not self._active:
            raise SentryError(
                "SENTRY_NOT_PROTECTED",
                "QEMU cannot attach to a SENTRY TAP until isolation is verified.",
            )
        return [
            "-netdev", f"tap,id=sentry0,ifname={self.config.tap_name},script=no,downscript=no",
            "-device", "virtio-net-pci,netdev=sentry0",
        ]

    def _save_state(self) -> None:
        self.config.state_path.parent.mkdir(parents=True, exist_ok=True)
        state = {
            "runtime_id": self.config.runtime_id, "vm_id": self.config.vm_id,
            "tap_name": self.config.tap_name, "table": self.config.table,
            "dnsmasq_pid": self._process.pid if self._process else None,
            "dnsmasq_conf": str(self.config.run_dir / "dnsmasq.conf"),
            "forwarding_registered": self._forwarding_registered,
            "previous_forward": self._previous_forward,
        }
        self._write_json(self.config.state_path, state)

    def _cleanup_stale_state(self) -> None:
        path = self.config.state_path
        if not path.exists():
            return
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            tap = _identifier(state["tap_name"])
            table = _identifier(state["table"])
            conf = str(state["dnsmasq_conf"])
        except (ValueError, KeyError, TypeError, SentryError) as exc:
            raise SentryError(
                "CORRUPT_STATE", "SENTRY state is corrupt; refusing to guess resource ownership.",
            ) from exc
        pid = state.get("dnsmasq_pid")
        if pid:
            try:
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
                if conf.encode() not in cmdline:
                    raise SentryError(
                        "STALE_RESOURCE", "A stale SENTRY process could not be ownership-verified.",
                    )
                os.kill(int(pid), signal.SIGTERM)
            except FileNotFoundError:
                pass
            except ProcessLookupError:
                pass
            except PermissionError as exc:
                raise SentryError("STALE_RESOURCE", "Cannot stop the previous SENTRY DNS process.") from exc
        for args in (("nft", "delete", "table", "inet", table), ("ip", "link", "del", "dev", tap)):
            try:
                self._run(*args)
            except SentryError:
                pass  # already absent is safe; new setup verifies its own resources
        self._forwarding_registered = bool(state.get("forwarding_registered"))
        self._previous_forward = str(state.get("previous_forward", "0"))
        self._tap_created = True
        self._firewall_applied = True

    @staticmethod
    def _is_absent_error(exc: SentryError) -> bool:
        message = exc.message.lower()
        return any(marker in message for marker in (
            "not found", "does not exist", "no such file", "no such table",
            "cannot find device",
        ))

    def _table_exists(self) -> bool | None:
        try:
            self._run("nft", "list", "table", "inet", self.config.table)
            return True
        except SentryError as exc:
            return False if self._is_absent_error(exc) else None

    def _tap_exists(self) -> bool | None:
        try:
            self._run("ip", "link", "show", "dev", self.config.tap_name)
            return True
        except SentryError as exc:
            return False if self._is_absent_error(exc) else None

    def _stop_process(self) -> None:
        process = self._process
        if process is None:
            return
        try:
            process.terminate()
            process.wait(timeout=3)
        except Exception:
            try:
                process.kill()
                process.wait(timeout=3)
            except Exception:
                pass
        if process.poll() is None:
            # Keep the process object and PID for recovery; never forget a live
            # privileged process while reporting cleanup failure.
            self._cleanup_errors.append("The owned dnsmasq process is still running.")
        else:
            self._process = None

    def stop(self, *, preserve_state: bool = False) -> dict:
        self._cleanup_errors = []
        self._stop_process()
        if self._firewall_applied:
            try:
                self._run("nft", "delete", "table", "inet", self.config.table)
            except SentryError:
                pass  # absence is verified below, not assumed
            table_state = self._table_exists()
            if table_state is None:
                self._firewall_applied = True
                self._cleanup_errors.append("The nftables table's presence could not be verified.")
            else:
                self._firewall_applied = table_state
                if table_state:
                    self._cleanup_errors.append("The owned nftables table could not be removed.")
        if self._tap_created:
            try:
                self._run("ip", "link", "del", "dev", self.config.tap_name)
            except SentryError:
                pass
            tap_state = self._tap_exists()
            if tap_state is None:
                self._tap_created = True
                self._cleanup_errors.append("The TAP's presence could not be verified.")
            else:
                self._tap_created = tap_state
                if tap_state:
                    self._cleanup_errors.append("The owned TAP could not be removed.")
        try:
            self._unregister_forwarding()
        except SentryError as exc:
            self._cleanup_errors.append(exc.message)
        self._active = False
        if self._cleanup_errors:
            self._state = STATE_FAILED
            self._reasons.extend(self._cleanup_errors)
            # Preserve ownership information for a later, explicit recovery.
            self._save_state()
        else:
            if not preserve_state:
                self._state = STATE_ISOLATED
            try:
                self.config.state_path.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                shutil.rmtree(self.config.run_dir)
            except OSError:
                pass
        return self.status()

    def _registry_path(self) -> Path:
        return self.config.state_path.parent / "ip_forward.json"

    def _lock_path(self) -> Path:
        return self.config.state_path.parent / ".ip_forward.lock"

    def _read_registry(self) -> dict:
        path = self._registry_path()
        if not path.exists():
            return {"previous_forward": "0", "owners": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            owners = data["owners"]
            previous = str(data["previous_forward"])
            if not isinstance(owners, list) or previous not in ("0", "1"):
                raise ValueError("invalid forwarding registry")
            return {"previous_forward": previous, "owners": owners}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise SentryError(
                "CORRUPT_STATE", "The SENTRY forwarding registry is corrupt; refusing to guess.",
            ) from exc

    def _write_json(self, path: Path, data: dict) -> None:
        _secure_directory(path.parent)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".state-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name == "posix":
                os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _register_forwarding(self) -> None:
        # The registry lock must never be held while unregistering: flock on a
        # second description of the same file would block this thread forever
        # (self-deadlock) on the failure path. Register under the lock, then do
        # any failure rollback after it has been released.
        write_error: SentryError | None = None
        with _ExclusiveFile(self._lock_path()):
            current = self._run("sysctl", "-n", "net.ipv4.ip_forward").strip()
            registry = self._read_registry()
            if not registry["owners"]:
                registry["previous_forward"] = current
            owner = self.config.state_path.name
            if owner not in registry["owners"]:
                registry["owners"].append(owner)
            self._previous_forward = str(registry["previous_forward"])
            # Mark ownership before the fallible sysctl so cleanup can always
            # unregister it. If the write fails, unregistration is still safe.
            self._forwarding_registered = True
            self._write_json(self._registry_path(), registry)
            if current != "1":
                try:
                    self._run("sysctl", "-q", "-w", "net.ipv4.ip_forward=1")
                except SentryError as exc:
                    write_error = exc
        if write_error is not None:
            self._unregister_forwarding()
            raise write_error

    def _unregister_forwarding(self) -> None:
        if not self._forwarding_registered:
            return
        with _ExclusiveFile(self._lock_path()):
            registry = self._read_registry()
            owner = self.config.state_path.name
            registry["owners"] = [item for item in registry["owners"] if item != owner]
            if registry["owners"]:
                self._write_json(self._registry_path(), registry)
            else:
                current = self._run("sysctl", "-n", "net.ipv4.ip_forward").strip()
                previous = str(registry.get("previous_forward", self._previous_forward))
                if current == "1" and previous != "1":
                    self._run("sysctl", "-q", "-w", f"net.ipv4.ip_forward={previous}")
                self._registry_path().unlink(missing_ok=True)
            self._forwarding_registered = False

    def status(self) -> dict:
        capabilities = self._detect().as_dict()
        return {
            "state": self._state,
            "gateway": "active" if self._active else "inactive",
            "firewall": "verified" if self._active else "not-verified",
            "internet": "public-egress" if self._active else "isolated",
            "ipv4": "enabled" if self._active else "isolated",
            "ipv6": "disabled",
            "dns": "gateway" if self._active else "unavailable",
            "isolation": (
                "enforced" if self._active
                else "cleanup-failed" if self._cleanup_errors
                else "fail-closed"
            ),
            "capabilities": capabilities,
            "reasons": list(self._reasons),
            "owner": {"runtime_id": self.config.runtime_id, "vm_id": self.config.vm_id},
            "tap": self.config.tap_name,
        }
