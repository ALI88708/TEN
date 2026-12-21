"""Runtime entry point for notebook and other compatible providers.

    from tek_runtime import main, GuestConfig

    main()                                   # default test image (Alpine)
    main(guest=GuestConfig.from_url(
        "https://example.com/os.iso", sha256="<hex>", name="My OS", disk_size_gb=10))
    main(guest=GuestConfig.from_local("/data/ds/os.iso", name="My OS"))
    main(iso_path="/data/ds/os.iso")  # backward-compatible shorthand

    from tek_runtime import stop_active_session; stop_active_session()
"""
from __future__ import annotations

import os


def main(
    guest=None,
    *,
    iso_path: str | None = None,
    await_guest: bool = False,
    provision_timeout_s: float = 1800,
    provider=None,
    key_store=None,
    state_dir=None,
) -> None:
    """Start a TEN session and block until it ends.

    `guest` (GuestConfig) takes precedence. `iso_path` is kept for backward
    compatibility with notebooks written before v8.

    Credentials
    -----------
    * If an external secret resolves (environment variable ``TEN_SESSION_SECRET``
      or legacy ``TEK_SESSION_SECRET``, or a store registered via
      ``tek_runtime.register_secret_provider``), it is used exactly as before —
      no key manager, no rotation, no behaviour change.
    * Otherwise the runtime uses its own **API key**: one 256-bit key per
      runtime, stored through provider capability discovery (provider secret
      manager → ``.env`` → process environment), valid for 7 days and renewed
      automatically before expiry. A newly created key is revealed **once** so
      it can be pasted into the Controller; it is never printed again.

    With ``await_guest=True`` (and no explicit guest) the runtime starts only
    the control plane — auth proxy and tunnel — publishes a descriptor whose
    guest state is ``awaiting_config``, prints host/pair, and waits. The
    Controller then chooses the OS and sends one signed provisioning request;
    only then are the ISO, disk and QEMU created. ``provision_timeout_s``
    bounds that wait (default 30 minutes).
    """
    from .apikey import KeyManager, encode_key
    from .crypto import secret_from_env
    from .guest_config import GuestConfig
    from .secret_store import discover_store, load_external_secret
    from .session import SessionAlreadyRunning, TekSession

    # Unified resolution: environment, then registered provider secret
    # stores (adapter-provided). Absent -> managed API key below.
    env_val = load_external_secret() or ""
    key_manager = None
    if env_val:
        try:
            secret = secret_from_env(env_val)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
    else:
        store = key_store or discover_store(provider=provider, state_dir=state_dir)
        key_manager = KeyManager(store)
        record, created = key_manager.ensure()
        secret = record.key
        caps = key_manager.capabilities
        print(
            f"[API KEY] runtime {record.runtime_id} | key v{record.key_version} | "
            f"storage {caps['kind']} | expires {int(record.expires_at)}"
        )
        if created:
            # Intentional, one-time reveal. Never printed on later runs.
            print("=" * 60)
            print("  NEW TEN API KEY — shown once, copy it now")
            print("=" * 60)
            print(f"  runtime_id = {record.runtime_id}")
            print(f"  api_key    = {encode_key(record.key)}")
            print("  This key is a secret. Do not share it and do not publish")
            print("  notebook output containing it. It will not be shown again;")
            print("  the Controller stores it and renews it automatically.")
            print("=" * 60)
        elif record.previous_key is not None:
            print(
                f"[API KEY] renewed to v{record.key_version} before expiry. "
                "The Controller synchronises automatically during the grace window."
            )
        if not caps["persistent"]:
            print(
                "[API KEY] WARNING: this provider offers no persistent secret "
                "storage. Save the key in the Controller now; after this session "
                "ends the runtime cannot restore it."
            )

    if guest is None and iso_path:
        guest = GuestConfig.from_local(iso_path)

    session = TekSession(
        secret=secret,
        guest=guest,
        await_guest=await_guest and guest is None,
        provision_timeout_s=provision_timeout_s,
        key_manager=key_manager,
    )
    try:
        session.start()
        session.wait()
    except SessionAlreadyRunning as exc:
        print(f"\n[TEN] {exc}")
        print("[TEN] To stop: from tek_runtime import stop_active_session; stop_active_session()")
