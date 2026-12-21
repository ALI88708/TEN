# TEN Runtime 9.0.0 (TEN V9 Final)

Provider-side QEMU and environment manager. TEN Runtime runs where the compute
actually exists; it does not require Kaggle, Jupyter, SSH, KVM, or persistence.
Capabilities are inspected and reported rather than inferred from a provider.

## Installation

Install `ten-core` first from the source checkout, then `ten-runtime`:

```bash
python -m pip install --no-cache-dir -e ./packages/ten-core -e ./packages/ten-runtime
```

The Runtime has no Windows GUI dependencies. QEMU, qemu-img, websockify, and a
supported tunnel mechanism are provider-environment dependencies. UEFI guests
need OVMF; TPM 2.0 guests need swtpm.

## Notebook entry point

```python
from tek_runtime import main, GuestConfig, IsoSpec

main(guest=GuestConfig(
    iso=IsoSpec.from_url("https://example.com/os.iso", sha256="<64 hex>"),
    display_name="Guest OS", vcpu=2, ram_mb=4096,
    disk_size_gb=20, firmware="uefi", machine="q35",
))
```

`TEN_SESSION_SECRET` must contain the Controller-generated secret (the legacy
`TEK_SESSION_SECRET` name is still accepted). Optional selectors:
`TEN_PROVIDER_ID`, `TEN_PROVIDER_NAME`, `TEN_TUNNEL=cloudflare|relay`, and
`TEN_EXPORT_DIR` (legacy `TEK_*` names still accepted).

## Main subsystems

- Resource/capability discovery, safe allocation, KVM/TCG selection, QEMU/QMP.
- Explicit Runtime lifecycle and non-destructive watchdog recovery.
- QCOW2 creation/validation/overlays and stopped-VM export.
- Cloudflare/relay backends, cookie/Origin-authenticated display, metrics,
  status, reset, shutdown, and export routes.
- Interactive terminal over WebSocket only launches through a Bubblewrap sandbox:
  no host network, no host-root mount, no Linux capabilities, and only the
  selected notebook workspace is writable. If Bubblewrap is unavailable the
  endpoint fails closed. This is not a separate VM; the host kernel is shared.
- Ordered ISO requirements through Windows 11; requirements are not OS
  compatibility claims.

See `docs/e2e-verification.md` and `docs/os-compatibility.md` before claiming a
provider or guest as verified.
