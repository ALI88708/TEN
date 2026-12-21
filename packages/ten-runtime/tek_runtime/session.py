"""TEN Runtime session — generic VM orchestration.

Supports any ISO via GuestConfig/IsoSpec.
Alpine is just the default when no config is provided.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, datetime
from enum import StrEnum
from urllib.parse import urlsplit

from . import deps, display, qemu, tunnel
from .authproxy import AuthProxy
from .control import make_descriptor
from .crypto import pairing_nonce, vnc_password
from .detect import environment_capabilities, summary as detect_summary
from .sentry import SentryGateway
from .sentry.capabilities import detect_capabilities as detect_sentry_capabilities
from .disk import DiskSpec, create as create_disk, default_path as default_disk_path
from .disk_export import ExportStore, default_export_dir
from .disk_upload import DiskError, DiskStore
from .gpu import (
    GpuResolution,
    VfioBinding,
    available_gpu_modes,
    detect as detect_gpus,
    resolve_gpu,
)
from .guest_config import GuestConfig
from .iso_catalog import validate_guest_requirements
from .iso_manager import IsoSpec, prepare as prepare_iso
from .operations import VMOperations
from .plan import PlanError, make_plan
from .provision import ProvisionError, guest_config_from_payload
from .snapshots import SnapshotError, SnapshotManager
from .tuning import build_tuning, format_report, probe_host
from .tunnels import TunnelBackend, create_backend
from .watchdog import ProcessWatchdog, ServiceConfig, RestartPolicy


class RuntimeSessionState(StrEnum):
    CREATED = "created"
    INITIALIZING = "initializing"
    STARTING = "starting"
    READY = "ready"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    RECOVERING = "recovering"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"
    EXPIRED = "expired"


_ACTIVE_STATES = frozenset({
    RuntimeSessionState.READY,
    RuntimeSessionState.CONNECTED,
    RuntimeSessionState.RECOVERING,
})


class SessionAlreadyRunning(RuntimeError):
    """Raised when start() is called while a session is already live."""


_active_session: "TekSession | None" = None


class TekSession:
    def __init__(
        self,
        secret: bytes,
        guest: "GuestConfig | None" = None,
        *,
        iso_path: str | None = None,       # pre-v8 API, kept for backward compatibility
        tunnel_backend: str | TunnelBackend | None = None,
        await_guest: bool = False,
        provision_timeout_s: float = 1800,
        key_manager=None,
    ) -> None:
        if guest is None and iso_path:
            guest = GuestConfig.from_local(iso_path)
        self.secret           = secret
        self._key_manager     = key_manager
        self._guest           = guest     # None → Alpine default on start
        self.session_id:  str = ""
        self.tunnel_url:  str = ""
        self.descriptor_json: str = ""
        self._proxy: AuthProxy | None = None
        self._stop = threading.Event()
        self._started     = False
        self._watchdog: "ProcessWatchdog | None" = None
        self._iso_path:  str = ""
        self._disk_path: str | None = None
        self._tunnel_backend = tunnel_backend or (
            os.environ.get("TEN_TUNNEL") or os.environ.get("TEK_TUNNEL", "cloudflare")
        )
        self._state = RuntimeSessionState.CREATED
        self._state_lock = threading.RLock()
        self._failure: dict | None = None
        self._guest_state = "booting"
        self._secure_boot_dropped = False
        self._environment: dict | None = None
        self._plan_dict: dict = {}
        self._facts: dict = {}
        self._started_at: float | None = None
        self._viewer_count = 0
        self._operations: VMOperations | None = None
        self._expected_stop = False
        self._tuning = None
        self._gpu_inventory = None
        self._gpu_resolution: GpuResolution | None = None
        self._gpu_binding: VfioBinding | None = None
        self._await_guest = bool(await_guest)
        self._provision_timeout_s = float(provision_timeout_s)
        self._provision_event = threading.Event()
        self._provision_lock = threading.Lock()
        self._provisioned_guest: GuestConfig | None = None
        self._disk_store: DiskStore | None = None
        self._snapshots: SnapshotManager | None = None
        self._sentry: SentryGateway | None = None

    @property
    def tunnel_backend(self) -> str | TunnelBackend:
        return self._tunnel_backend

    @property
    def state(self) -> RuntimeSessionState:
        with self._state_lock:
            return self._state

    def _set_state(self, state: RuntimeSessionState, *, error: str = "") -> None:
        with self._state_lock:
            self._state = state
            self._failure = {"message": error} if error else None
            if state is RuntimeSessionState.FAILED:
                self._guest_state = "failed"
            elif state is RuntimeSessionState.STOPPED:
                self._guest_state = "stopped"

    def _on_viewer_change(self, count: int) -> None:
        self._viewer_count = count
        if self.state in _ACTIVE_STATES:
            self._set_state(
                RuntimeSessionState.CONNECTED if count else RuntimeSessionState.READY
            )

    def status(self) -> dict:
        state = self.state
        if state in _ACTIVE_STATES and self.descriptor_json:
            try:
                expiry = json.loads(self.descriptor_json).get("expires_at", "")
                expires = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
                if datetime.now(UTC) > expires:
                    self._set_state(RuntimeSessionState.EXPIRED)
                    state = RuntimeSessionState.EXPIRED
            except (ValueError, AttributeError):
                pass
        return {
            "session_id": self.session_id,
            "state": state.value,
            "guest_state": self._guest_state,
            "awaiting_provision": self._is_awaiting_provision(),
            "ready": state in _ACTIVE_STATES,
            "uptime_s": round(time.time() - self._started_at, 1) if self._started_at else 0,
            "virtualization": qemu.current_acceleration(),
            "viewer_count": self._viewer_count,
            "tunnel": {"url": self.tunnel_url, "alive": bool(
                isinstance(self._tunnel_backend, TunnelBackend) and self._tunnel_backend.is_alive()
            )},
            "disk": {
                "path": self._disk_path,
                "guest_gb": self._plan_dict.get("guest_disk_gb"),
                "persistent": False,
            },
            "environment": self._environment,
            "tuning": self._tuning.as_dict() if self._tuning else None,
            "gpu": (
                {
                    **(self._gpu_inventory.as_dict() if self._gpu_inventory else {}),
                    "resolved": self._gpu_resolution.mode,
                    "notes": list(self._gpu_resolution.notes),
                    "bound_to_vfio": self._gpu_binding is not None,
                }
                if self._gpu_resolution else None
            ),
            "operation": self._operations.status() if self._operations else None,
            "sentry": self._sentry.health() if self._sentry is not None else self._sentry_status(),
            "failure": self._failure,
        }

    def _publish_descriptor(self) -> None:
        self.session_id, self.descriptor_json = make_descriptor(
            self.secret, self.tunnel_url, self._plan_dict,
            guest_os=self._guest.display_name if self._guest else "Guest OS",
            guest_state=self._guest_state,
            environment=self._environment,
            session_id=self.session_id or None,
            api_key=self._key_manager.metadata() if self._key_manager else None,
        )
        parsed_tunnel = urlsplit(self.tunnel_url)
        host = parsed_tunnel.netloc or parsed_tunnel.hostname or ""
        if self._proxy is not None:
            self._proxy.mark_ready(self.session_id, self.descriptor_json, host)

    # ------------------------------------------------------------------ #

    def start(self) -> None:
        global _active_session
        if _active_session is not None and _active_session._started:
            raise SessionAlreadyRunning(
                "A TEN session is already running in this process.\n"
                "Call tek_runtime.stop_active_session() first, "
                "or restart the notebook kernel."
            )
        try:
            self._do_start()
        except Exception as exc:
            self._set_state(RuntimeSessionState.FAILED, error=str(exc))
            self._do_stop(quiet=True)
            raise
        _active_session = self
        self._started = True
        self._started_at = time.time()

    def _do_start(self) -> None:
        self._set_state(RuntimeSessionState.INITIALIZING)
        # 1. Detect resources
        print("=== TEN: detecting resources ===")
        facts = detect_summary()
        # Kept for provisioning: an impossible request is rejected before the
        # one-shot slot is consumed, so the Controller can correct and retry.
        self._facts = facts
        print(
            f"  CPU {facts['cpu']} vCPU | "
            f"RAM {facts['ram_bytes'] // (1024**3):.1f} GB | "
            f"Disk {facts['disk_free_bytes'] // (1024**3):.1f} GB | "
            f"KVM {'yes ✓' if facts['has_kvm'] else 'no — TCG mode'}"
        )

        if self._await_guest:
            # Control plane first: the Controller connects, reads the descriptor
            # (guest.state = awaiting_config) and chooses the OS. QEMU is NOT
            # started until a signed provisioning request arrives.
            self._install_deps()
            self._gpu_inventory = detect_gpus()
            self._start_proxy()
            self._proxy.provision_handler = self._handle_provision
            # Uploaded QCOW2 disks live on the runtime, never on a host path
            # that only one provider understands (tek_runtime.paths resolves
            # TEN_SCRATCH → TMPDIR → /tmp for every notebook host).
            from .paths import scratch_dir

            disk_root = os.environ.get("TEN_DISK_DIR") or os.path.join(
                scratch_dir(), "ten-disks"
            )
            self._disk_store = DiskStore(disk_root)
            self._proxy.disk_store = self._disk_store
            self._open_tunnel()
            self._environment = self._build_environment(None)
            # The state flips immediately before the descriptor that describes
            # it, so a reader never observes awaiting_config with an empty
            # descriptor (the proxy only serves after mark_ready anyway).
            self._guest_state = "awaiting_config"
            self._publish_descriptor()
            self._print_connection_info()
            self._wait_for_provision()

        guest = self._ensure_guest()
        plan = self._plan_resources(facts, guest)
        self._autotune(guest)
        if not self._await_guest:
            self._install_deps()
        self._prepare_iso(guest)
        self._create_disk(guest)
        self._start_qemu(guest, plan)
        self._start_display()

        # Serialized, cookie-authorized VM operations.
        self._operations = VMOperations(
            disk_path=self._disk_path,
            on_state=self._on_operation_state,
            expect_stop=self._mark_expected_stop,
        )
        if self._await_guest:
            self._proxy.operations = self._operations
        else:
            self._start_proxy()
            self._open_tunnel()
        if self._disk_path:
            # Disk snapshots: overlays on the VM's QCOW2, gated on a stopped VM.
            self._snapshots = SnapshotManager(
                self._disk_path, is_running=lambda: qemu.process_alive(),
            )
            self._proxy.snapshot_handler = self._handle_snapshot

        # Descriptor: actual resources/capabilities, guest still booting.
        self._environment = self._build_environment(guest)
        self._plan_dict = {**plan.as_dict(), "guest_disk_gb": plan.guest_disk_gb}
        self._guest_state = "booting"
        self._publish_descriptor()

        # Watchdog
        self._watchdog = self._build_watchdog()
        self._watchdog.start()
        self._set_state(RuntimeSessionState.READY)
        print("  Watchdog active.")
        self._print_connection_info()

    # ------------------------------------------------------------------ #
    # Start-up building blocks                                             #
    # ------------------------------------------------------------------ #

    def _ensure_guest(self) -> GuestConfig:
        if self._guest is None:
            # Default: Alpine Linux test image (never a requirement).
            self._guest = GuestConfig(iso=IsoSpec.alpine(), display_name="Alpine Linux")
        return self._guest

    def _plan_resources(self, facts: dict, guest: GuestConfig):
        # Plan and validate resources BEFORE downloads or process creation.
        plan = make_plan(
            facts["cpu"], facts["ram_bytes"], facts["disk_free_bytes"],
            vcpu=guest.vcpu,
            ram_mb=guest.ram_mb,
            disk_gb=(guest.disk_size_gb if not guest.disk_path else None),
        )
        for w in plan.warnings:
            print(f"  WARN: {w}")
        validate_guest_requirements(guest, ram_mb=plan.ram_mb, disk_gb=plan.guest_disk_gb)
        print(
            f"  Guest plan → {plan.vcpu} vCPU | {plan.ram_mb} MB RAM | "
            f"{plan.guest_disk_gb:.1f} GB guest disk "
            f"({plan.disk_gb:.1f} GB safe scratch capacity)"
        )
        return plan

    def _autotune(self, guest: GuestConfig) -> None:
        # Autotune and GPU tiers before any download or process creation, so a
        # host that cannot satisfy the request fails fast with a clear reason.
        print("=== TEN: autotuning QEMU ===")
        self._tuning = build_tuning(
            probe_host(), preset=guest.tuning, gpu_mode=guest.gpu,
        )
        print(format_report(self._tuning))
        if self._gpu_inventory is None:
            self._gpu_inventory = detect_gpus()
        self._gpu_resolution = resolve_gpu(
            guest.gpu, self._gpu_inventory, allow_primary=guest.allow_primary_gpu,
        )
        for note in self._gpu_resolution.notes:
            print(f"  GPU: {note}")

    def _install_deps(self) -> None:
        print("=== TEN: installing dependencies ===")
        deps.install_all()

    def _prepare_iso(self, guest: GuestConfig) -> None:
        if guest.iso is None:
            # Disk-only boot: no ISO is downloaded and QEMU gets no -cdrom.
            self._iso_path = ""
            print("=== TEN: disk-only boot (no ISO) ===")
            return
        print("=== TEN: preparing ISO ===")
        self._iso_path = prepare_iso(guest.iso)
        print(f"  ISO: {self._iso_path}")

    def _create_disk(self, guest: GuestConfig) -> None:
        if guest.disk_path:
            self._disk_path = guest.disk_path
            print(f"  Disk (pre-existing): {self._disk_path}")
        elif guest.disk_size_gb > 0:
            print("=== TEN: creating virtual disk ===")
            from .paths import scratch_dir

            dspec = DiskSpec(
                path=default_disk_path(
                    f"sess-{int(time.time())}",
                    cache_dir=scratch_dir(),
                ),
                size_gb=guest.disk_size_gb,
            )
            self._disk_path = create_disk(dspec)
            guest.disk_path = self._disk_path  # update for watchdog info

    def _start_qemu(self, guest: GuestConfig, plan) -> None:
        self._set_state(RuntimeSessionState.STARTING)
        print("=== TEN: starting QEMU ===")
        vnc_pw = vnc_password(self.secret)
        if self._gpu_resolution.device is not None:
            self._gpu_binding = VfioBinding(self._gpu_resolution.device)
            self._gpu_binding.bind()
            print(
                f"  GPU {self._gpu_resolution.device.pci_id} bound to vfio-pci; "
                "the host driver is restored when the session stops."
            )

        secure_boot = guest.secure_boot
        network_mode = guest.network
        gateway = None
        if guest.network == "sentry":
            runtime_id = (
                self._key_manager.record.runtime_id if self._key_manager else "legacy"
            )
            self._sentry = SentryGateway(
                runtime_id=runtime_id, vm_id=self.session_id or "pending",
            )
            sentry_status = self._sentry.start()
            if self._sentry.active:
                gateway = self._sentry
                print("  SENTRY: protected Internet egress is active (TAP + nftables + NAT).")
            else:
                # Fail closed. The guest may boot, but only with restrict=on;
                # never silently convert this to unrestricted slirp.
                network_mode = "restricted"
                print(
                    "  WARN: SENTRY is unavailable "
                    f"({sentry_status['state']}); guest networking is isolated."
                )

        def _launch(secure_boot: bool) -> None:
            qemu.start(
                self._iso_path,
                plan.vcpu, plan.ram_mb, vnc_pw,
                disk_path=self._disk_path,
                machine=guest.machine,
                boot_order=guest.boot_order,
                firmware=guest.firmware,
                extra_args=guest.extra_qemu_args or None,
                acceleration="auto",
                tpm=guest.tpm,
                secure_boot=secure_boot,
                network=network_mode,
                gateway=gateway,
                sandbox=guest.sandbox,
                tuning=self._tuning,
                gpu_args=self._gpu_resolution.args if self._gpu_resolution else None,
            )

        try:
            try:
                _launch(secure_boot)
            except qemu.SecureBootUnavailable:
                if not secure_boot:
                    raise
                # The requested security feature is unavailable on this host.
                # Dropping it is never silent: it is announced here and recorded
                # in the descriptor's security profile.
                print(
                    "  WARN: Secure Boot OVMF firmware is unavailable on this "
                    "runtime; booting UEFI without Secure Boot."
                )
                self._secure_boot_dropped = True
                secure_boot = False
                _launch(secure_boot)
        except RuntimeError:
            # One safe retry for performance/display features only. Security
            # settings and a requested physical GPU are never silently dropped.
            degraded = self._tuning.degraded() if self._tuning else None
            if degraded is None or degraded == self._tuning:
                raise
            print("  WARN: QEMU rejected the tuned profile; retrying with safe fallbacks.")
            self._tuning = degraded
            if self._gpu_resolution and self._gpu_resolution.mode == "virgl":
                self._gpu_resolution = GpuResolution(
                    mode="none", notes=("virgl failed to start; using the standard VGA adapter",),
                )
            _launch(secure_boot)
        print("  QEMU started.")

    def _start_display(self) -> None:
        # Bind to the VNC port QEMU REALLY chose (not assumed 5900).
        print("=== TEN: starting display bridge ===")
        vnc_port = qemu.get_vnc_port()
        if vnc_port is None:
            raise RuntimeError(
                "Could not determine QEMU's VNC port from the monitor (`info vnc`)."
            )
        qemu.wait_vnc_ready(vnc_port)
        print(f"  QEMU VNC server answering on 127.0.0.1:{vnc_port}.")
        display.start(vnc_port)
        print(f"  websockify 127.0.0.1:6081 -> VNC {vnc_port}.")

    def _start_proxy(self) -> None:
        print("=== TEN: starting auth proxy ===")
        self._proxy = AuthProxy(
            secret=self.secret,
            status_provider=self.status,
            on_viewer_change=self._on_viewer_change,
            operations=self._operations,
            key_manager=self._key_manager,
        )
        self._proxy.start()
        # Exported QCOW2 files can be downloaded in bounded ranges; the
        # directory is the same one ``Export Disk`` writes to.
        self._proxy.export_store = ExportStore(default_export_dir())

    def _open_tunnel(self) -> None:
        # Selected by mechanism/capability, not provider name.
        if isinstance(self._tunnel_backend, str):
            self._tunnel_backend = create_backend(self._tunnel_backend)
        print("=== TEN: opening tunnel ===")
        result = self._tunnel_backend.start()
        self.tunnel_url = result.public_url
        # Only Cloudflare's edge may supply the trusted client-IP header.
        # A generic relay forwards client-controlled headers unchanged.
        self._proxy.trust_forwarded_ip = not result.is_relay

    def _sentry_status(self) -> dict:
        if self._sentry is not None:
            return self._sentry.status()
        capabilities = detect_sentry_capabilities().as_dict()
        return {
            "state": "inactive", "gateway": "inactive", "firewall": "not-verified",
            "internet": "isolated", "ipv4": "isolated", "ipv6": "disabled",
            "dns": "unavailable", "isolation": "restricted",
            "capabilities": capabilities, "reasons": capabilities["missing"],
        }

    def _build_environment(self, guest: GuestConfig | None) -> dict:
        awaiting = guest is None
        return environment_capabilities(
            provider_id=os.environ.get("TEN_PROVIDER_ID")
            or os.environ.get("TEK_PROVIDER_ID", "unknown"),
            display_name=os.environ.get("TEN_PROVIDER_NAME")
            or os.environ.get("TEK_PROVIDER_NAME", "Remote environment"),
            security_profile={
                "network": guest.network if guest else "restricted",
                "network_isolation": {
                    "mode": (
                        "sentry" if self._sentry is not None and self._sentry.active
                        else guest.network if guest else "restricted"
                    ),
                    "guest_internet": bool(
                        self._sentry is not None and self._sentry.active
                    ) or bool(guest and guest.network == "user"),
                    "host_access": False,
                    "host_forwarding": False,
                    "ipv6": bool(
                        self._sentry is None and self._tuning and self._tuning.net_ipv6
                    ),
                },
                "sentry": self._sentry_status(),
                "qemu_sandbox": {
                    "requested": guest.sandbox if guest else True,
                    # Reaching this point after a QEMU start means QEMU accepted
                    # its argv and the monitor answered; it is not a live
                    # penetration test. While awaiting a guest there is no QEMU.
                    "accepted_by_qemu": None if awaiting else True,
                },
                "host_device_passthrough": bool(
                    self._gpu_resolution
                    and self._gpu_resolution.mode.startswith("passthrough")
                ),
                "secure_boot": {
                    "requested": bool(guest and guest.secure_boot),
                    "active": bool(
                        guest and guest.secure_boot and not self._secure_boot_dropped
                    ),
                },
                "gpu": {
                    **(self._gpu_inventory.as_dict() if self._gpu_inventory else {}),
                    "resolved": (
                        "pending" if awaiting
                        else self._gpu_resolution.mode if self._gpu_resolution else "none"
                    ),
                    "available_modes": available_gpu_modes(self._gpu_inventory),
                    "notes": list(self._gpu_resolution.notes) if self._gpu_resolution else [],
                },
                "qemu_profile": self._tuning.as_dict() if self._tuning else {},
                "shared_folders": False,
                "clipboard_sharing": False,
            },
        ).to_dict()

    def _print_connection_info(self) -> None:
        nonce = pairing_nonce(self.secret)
        parsed_tunnel = urlsplit(self.tunnel_url)
        host = parsed_tunnel.netloc or parsed_tunnel.hostname or ""
        print()
        print("=" * 60)
        print("  TEN READY" if not self._is_awaiting_provision() else "  TEN WAITING FOR CONTROLLER")
        print(f"  host = {host}")
        print(f"  pair = {nonce}")
        if self._is_awaiting_provision():
            print("  guest = awaiting Controller selection (no VM is running yet)")
            print(f"  provisioning timeout = {int(self._provision_timeout_s)} s")
        else:
            print(f"  guest = {self._guest.display_name if self._guest else 'Guest OS'}")
        if self._disk_path:
            print(f"  disk = {self._disk_path}")
            print("  NOTE: disk is temporary unless explicitly exported/persisted by the provider")
        print("=" * 60)
        print()

    # ------------------------------------------------------------------ #
    # Controller-driven provisioning (await_guest)                         #
    # ------------------------------------------------------------------ #

    def _is_awaiting_provision(self) -> bool:
        return self._await_guest and self._provisioned_guest is None

    def _handle_provision(self, payload: dict) -> dict:
        """Auth Proxy callback: validate and accept the guest exactly once."""
        if not self._await_guest:
            raise ProvisionError(
                "PROVISION_DISABLED",
                "This session was started with a fixed guest configuration.",
            )
        with self._provision_lock:
            if self._provisioned_guest is not None or self._guest_state != "awaiting_config":
                raise ProvisionError(
                    "ALREADY_PROVISIONED",
                    "A guest configuration was already accepted for this session.",
                )
            guest = guest_config_from_payload(payload)
            disk_id = payload.get("disk_id")
            if disk_id:
                if self._disk_store is None:
                    raise ProvisionError(
                        "UNKNOWN_DISK", "This session has no uploaded-disk store."
                    )
                try:
                    guest.disk_path = str(self._disk_store.path_for(disk_id))
                except DiskError as exc:
                    raise ProvisionError(exc.code, exc.message) from None
            self._validate_provisioning_plan(guest)
            self._provisioned_guest = guest
            self._provision_event.set()
        return {"state": "provisioning", "guest": guest.display_name}

    def _validate_provisioning_plan(self, guest: GuestConfig) -> None:
        """Reject an unsatisfiable guest instead of crashing the whole runtime.

        Runs in the provisioning handler, before the one-shot slot is claimed,
        so the Controller receives a real 400 with the exact reason and can
        retry with smaller values on the same session.
        """
        try:
            plan = make_plan(
                self._facts["cpu"],
                self._facts["ram_bytes"],
                self._facts["disk_free_bytes"],
                vcpu=guest.vcpu,
                ram_mb=guest.ram_mb,
                disk_gb=(guest.disk_size_gb if not guest.disk_path else None),
            )
            validate_guest_requirements(
                guest, ram_mb=plan.ram_mb, disk_gb=plan.guest_disk_gb,
            )
        except PlanError as exc:
            raise ProvisionError(exc.code, exc.message) from None
        except ValueError as exc:
            raise ProvisionError("BAD_GUEST", str(exc)) from None

    # ------------------------------------------------------------------ #
    # Disk snapshots                                                       #
    # ------------------------------------------------------------------ #

    def _handle_snapshot(self, payload: dict) -> dict:
        if self._snapshots is None:
            raise SnapshotError(
                "SNAPSHOTS_UNAVAILABLE", "This session has no QCOW2 disk to snapshot."
            )
        action = payload.get("action")
        name = payload.get("name", "")
        if action == "list":
            return self._snapshots.list()
        if action == "create":
            return self._snapshots.create(name, payload.get("description", ""))
        if action == "restore":
            entry = self._snapshots.restore(name)
            # The NEXT boot uses the restored overlay; export follows it too.
            self._disk_path = self._snapshots.active_disk_path()
            if self._operations is not None:
                self._operations.disk_path = self._disk_path
            return entry
        if action == "delete":
            self._snapshots.delete(name)
            return {"deleted": name}
        if action == "commit":
            self._snapshots.commit(name)
            self._disk_path = self._snapshots.active_disk_path()
            if self._operations is not None:
                self._operations.disk_path = self._disk_path
            return {"committed": name}
        if action == "verify":
            return self._snapshots.verify(name)
        raise SnapshotError(
            "UNKNOWN_ACTION",
            "action must be list, create, restore, delete, commit or verify.",
        )

    def _wait_for_provision(self) -> None:
        timeout = float(self._provision_timeout_s)
        deadline = time.monotonic() + timeout
        print(
            "=== TEN: waiting for the Controller to choose a guest OS "
            f"(timeout {int(timeout)} s) ==="
        )
        while not self._provision_event.is_set():
            if self._stop.is_set():
                raise RuntimeError("Session stopped while waiting for guest provisioning.")
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"No guest configuration arrived within {int(timeout)} s. "
                    "Connect with the Controller, choose an OS and press Boot, "
                    "or start the notebook with main(guest=...) instead."
                )
            self._provision_event.wait(1.0)
        self._guest = self._provisioned_guest
        self._guest_state = "provisioning"
        print(f"=== TEN: guest selected by Controller: {self._guest.display_name} ===")

    # ------------------------------------------------------------------ #

    def _build_watchdog(self) -> ProcessWatchdog:
        def _on_dead(name: str) -> None:
            if name == "qemu" and self._expected_stop:
                print("[Watchdog] QEMU stopped by an authorized operation; not a failure.")
                return
            print(f"[Watchdog] {name} DEAD — shutting down session.")
            self._set_state(RuntimeSessionState.FAILED, error=f"{name} stopped")
            self._stop.set()

        wd = ProcessWatchdog(check_interval_s=15, on_dead=_on_dead)
        wd.register(ServiceConfig(
            name="qemu", is_alive=qemu.process_alive,
            start_fn=lambda: None, policy=RestartPolicy.NEVER,
        ))
        wd.register(ServiceConfig(
            name="display", is_alive=display._port_open,
            start_fn=display.start, policy=RestartPolicy.ON_FAILURE,
            max_restarts=3,
        ))
        wd.register(ServiceConfig(
            name="tunnel",
            is_alive=lambda: (
                isinstance(self._tunnel_backend, TunnelBackend)
                and self._tunnel_backend.is_alive()
            ),
            start_fn=self._restart_tunnel,
            policy=RestartPolicy.ON_FAILURE, max_restarts=5,
        ))
        if self._sentry is not None and self._sentry.active:
            # health() removes the data path before the watchdog escalates;
            # the VM is never left running on an unverified gateway.
            wd.register(ServiceConfig(
                name="sentry",
                is_alive=lambda: self._sentry.health()["state"] == "protected",
                start_fn=lambda: None, policy=RestartPolicy.NEVER,
            ))
        return wd

    def _mark_expected_stop(self) -> None:
        self._expected_stop = True

    def _on_operation_state(self, state: str) -> None:
        if state == "stopping":
            self._set_state(RuntimeSessionState.STOPPING)
        elif state == "stopped":
            self._set_state(RuntimeSessionState.STOPPED)
        elif state == "running":
            self._expected_stop = False
            self._set_state(RuntimeSessionState.READY)

    def _restart_tunnel(self) -> None:
        """Restart only the tunnel and republish the SAME session identity."""
        self._set_state(RuntimeSessionState.RECOVERING)
        if not isinstance(self._tunnel_backend, TunnelBackend):
            raise RuntimeError("Tunnel backend has not been created")
        result = self._tunnel_backend.start()
        self.tunnel_url = result.public_url
        self._publish_descriptor()
        self._set_state(RuntimeSessionState.READY)

    def wait(self) -> None:
        try:
            while not self._stop.is_set():
                if not qemu.process_alive() and not self._expected_stop:
                    print("TEN: QEMU stopped. Shutting down.")
                    break
                time.sleep(15)
        except KeyboardInterrupt:
            print("\nTEN: interrupt received.")
        finally:
            self.stop()

    def stop(self) -> None:
        self._do_stop(quiet=False)

    def _do_stop(self, quiet: bool = False) -> None:
        global _active_session
        # Also wakes a pending provisioning wait, so stop_active_session() from
        # another notebook cell aborts a runtime that is waiting for a guest.
        self._stop.set()
        failed = self.state is RuntimeSessionState.FAILED
        if not failed:
            self._set_state(RuntimeSessionState.STOPPING)
        if not quiet:
            print("=== TEN: stopping ===")
        if self._watchdog:
            self._watchdog.stop()
            self._watchdog = None
        stop_error: Exception | None = None
        try:
            qemu.stop()
        except Exception as exc:  # noqa: BLE001 - finish the remaining cleanup
            stop_error = exc
        if self._sentry is not None:
            try:
                self._sentry.stop()
            except Exception as exc:  # noqa: BLE001 - finish the remaining cleanup
                stop_error = stop_error or exc
        if self._gpu_binding is not None:
            try:
                self._gpu_binding.release()
            except Exception as exc:  # noqa: BLE001 - always finish cleanup
                stop_error = stop_error or exc
            finally:
                self._gpu_binding = None
        try:
            display.stop()
        except Exception as exc:  # noqa: BLE001
            stop_error = stop_error or exc
        if isinstance(self._tunnel_backend, TunnelBackend):
            try:
                self._tunnel_backend.stop()
            except Exception as exc:  # noqa: BLE001
                stop_error = stop_error or exc
        if self._proxy:
            try:
                self._proxy.stop()
            except Exception as exc:  # noqa: BLE001
                stop_error = stop_error or exc
            finally:
                self._proxy = None

        if stop_error is not None:
            failed = True
            self._set_state(RuntimeSessionState.FAILED, error=str(stop_error))
        self._started = bool(qemu.process_alive()) if stop_error is not None else False
        if not failed:
            self._set_state(RuntimeSessionState.STOPPED)
        if _active_session is self and not self._started:
            _active_session = None
        if not quiet:
            if stop_error is not None:
                print(f"=== TEN: stop incomplete: {stop_error} ===")
                raise stop_error
            print("=== TEN: stopped ===")


def stop_active_session() -> None:
    global _active_session
    if _active_session is not None:
        _active_session.stop()
    else:
        print("No active TEN session.")
