# Adding a TEN Provider Adapter (without touching TEN Core)

**TEN is the system. A notebook host is an external execution environment.**
Nothing in TEN Core, TEN Runtime, or TEN Controller branches on a provider
name; every provider difference is reached through this layer.

## Where adapters plug in

There are two integration points, both provider-neutral:

1. **`tek_core.providers.ProviderRegistry`** — the Controller/Core side.
   Register an adapter instance and look it up by id. Core code only ever
   talks to the `ProviderAdapter` interface.
2. **The runtime `provider` object** — the Runtime side.
   `tek_runtime.main(provider=...)` accepts any object that exposes the
   optional attributes below (duck-typed on purpose: no import of your
   package is needed inside TEN).

```text
Controller ──► ProviderRegistry ──► ProviderAdapter.inspect() ──► ProviderCapabilities
     │                                                            (what is actually observed)
     └──► TEN protocol (descriptor / signed requests / AuthProxy) — identical for every host

Runtime ──► tek_runtime.main(provider=<your object>)
                ├── .secret_store        (optional: get/set/delete secret manager)
                └── .durable_state_dir   (optional: bool — state survives sessions)
```

## The adapter contract

```python
from tek_core.providers import ProviderAdapter, ProviderInfo, ProviderRegistry
from tek_core.capabilities import CapabilityLevel, Feature, ProviderCapabilities

class MyHostAdapter(ProviderAdapter):
    def __init__(self):
        super().__init__(ProviderInfo(
            provider_id="my-host",          # any id — TEN never special-cases it
            display_name="My Notebook Host",
            execution_method="manual-notebook",
        ))
        # Runtime-side optional attributes (same object or a companion):
        # self.secret_store = MySecretManager()   # .get(name) -> str | None
        # self.durable_state_dir = True           # state survives session end

    def inspect(self) -> ProviderCapabilities:
        # Report OBSERVATIONS only. Unknown stays unknown — never infer
        # support from the provider's name or brand.
        return ProviderCapabilities(
            provider_id=self.info.provider_id,
            display_name=self.info.display_name,
            execution_method=self.info.execution_method,
            resources={...},        # cpu / ram_bytes / disk_free_bytes as measured
            features={
                Feature.QEMU: CapabilityLevel.AVAILABLE,      # observed
                Feature.KVM: CapabilityLevel.UNKNOWN,         # not probed yet
                Feature.PERSISTENT_STORAGE: CapabilityLevel.UNKNOWN,
                # ... temp_storage, ports, package_install, background_processes,
                #     session_persistence, secret_storage, tunnel, gpu, ...
            },
            details={...},          # tools, platform, isolation, lifecycle facts
            limitations=(...),      # honest, testable constraints
        )

    def execute(self, request):
        # TUEL execution, or raise ProviderError("MANUAL_EXECUTION_REQUIRED", ...)
        # for manual-notebook adapters (the honest default).
        ...

registry = ProviderRegistry()
registry.register(MyHostAdapter())
```

Registering this adapter requires **zero changes to TEN Core** — that is the
acceptance test for the layer (`tests/test_core_provider_independence.py`
proves it statically, and `tests/test_provider_acceptance.py` runs every
shipped adapter through one shared contract).

## Capability domains the layer covers

`tek_core.capabilities.Feature` (all values are observations):

| Domain | Feature members |
|---|---|
| Compute | `cpu`, `ram`, `root` |
| Storage | `disk`, `temp_storage`, `persistent_storage` |
| Virtualization | `qemu`, `kvm`, `tcg` |
| Network | `inbound_network`, `outbound_network`, `ports`, `public_ip`, `tunnel`, `ssh` |
| Environment | `package_install`, `background_processes`, `session_persistence`, `secret_storage` |
| Guest/GPU | `gpu`, `docker` |
| Integration | `api`, `execution` |

`tek_runtime.detect.environment_capabilities()` produces this structure for
the *current* environment by probing (cgroup v1/v2, KVM, tools, localhost
port bind, package managers) — adapters add what only they know (lifecycle,
persistence, managed services).

## Secrets — no provider SDK ever imported by TEN

Resolution is one policy in `tek_runtime.secret_store`:

1. environment (`TEN_SESSION_SECRET` / legacy `TEK_SESSION_SECRET`);
2. a store registered with `tek_runtime.register_secret_provider(store)` —
   your adapter ships the provider SDK, TEN only calls `store.get(name)`;
3. absent → the TEN **managed API key** (7-day, auto-renewed) — the default.

The managed key's own persistence uses the same ladder:
`provider.secret_store` → `.env` file (chmod 600 / DPAPI) → process
environment (reported as *not persistent*).

## Storage — conventions, not paths

TEN resolves every directory through `tek_runtime.paths`:

- scratch (disks, ISO cache): `TEN_SCRATCH` → `TMPDIR` → `/tmp`
- exports (user-retrievable): `TEN_EXPORT_DIR` → working directory → scratch

An adapter should **document** which host directory is user-retrievable and
optionally export `TEN_SCRATCH` / `TEN_EXPORT_DIR` in its bootstrap cell.
It must not require a provider-specific path inside TEN code.

## Runtime launch and lifecycle

- `execution_method="manual-notebook"`: the user runs the notebook cell;
  no launch API is assumed (this is the shipped default).
- An adapter with a real launch API implements `execute()` through TUEL.
- Lifecycle facts that only the provider knows (session persistence,
  background-process survival, idle timeouts) belong in `details` /
  `limitations` of `inspect()` — report them, never silently assume them.
- If a capability required by a feature is missing, the feature level is
  `unavailable`/`unknown` and TEN displays the reason instead of claiming
  support. Provider policies and access controls are never bypassed.

## Connection info

Every host speaks the same TEN protocol: the runtime prints `host` and
`pair`; the Controller connects with **Fetch & Connect**. A new provider
never requires a Controller change — if the descriptor verifies, the
Controller treats it identically.

## Checklist for a new adapter

- [ ] `provider_id` / `display_name` only; no name-based branching anywhere.
- [ ] `inspect()` returns observed values; unknowns stay `unknown`.
- [ ] No provider SDK import inside `tek_core` / `tek_runtime` / `tek_controller`.
- [ ] Secrets via `secret_store` attribute or `register_secret_provider`.
- [ ] Storage via `TEN_SCRATCH` / `TEN_EXPORT_DIR` conventions.
- [ ] Constraints (root, install, KVM, persistence, network) reported as
      capabilities with reasons.
- [ ] A test that registers the adapter and asserts Core needs no change.
- [ ] Passes the cross-adapter acceptance suite
      (`tests/test_provider_acceptance.py`) unchanged.
- [ ] No claim of "supported" without an executed test — evidence classes
      in `docs/provider-matrix.md` apply.
