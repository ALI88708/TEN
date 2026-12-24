# TEN V9 Provider Compatibility Matrix

Evidence classes: **Implemented** = code exists; **Automated-tested** = tests pass;
**Integration-tested** = connected components pass; **Real-world verified** = the
real provider workflow ran. Empty-looking support is never inferred from a name.

| Provider / environment | Adapter and execution | Resources / GPU | KVM / TCG | Network / tunnel | Storage / session | TEN Runtime / Window VNC | Verified features | Known limitations |
|---|---|---|---|---|---|---|---|---|
| Kaggle notebook | `NotebookProviderAdapter`; manual notebook cell. Implemented + automated-tested. | Runtime detects CPU/RAM/disk and optional `nvidia-smi`; no values hardcoded. Integration-tested with fakes. | KVM detected per session; TCG supported in QEMU. Automated-tested; real KVM/QEMU blocked here. | Cloudflare and relay backends implemented + automated-tested. Real Cloudflare path not verified in this run. | Scratch temporary; stopped-VM QCOW2 export implemented + automated-tested. Session duration not assumed. | Runtime implemented; Window VNC implemented + isolated native-window smoke tested. | Descriptor, authentication, resource planning, QEMU command construction, terminal/metrics/control routes, native window lifecycle. | No live Kaggle run, live guest display, keyboard/mouse, or OS matrix in this run. |
| Other hosted Jupyter / notebook provider | Same generic manual-notebook adapter. Implemented; no provider-specific claim. | Unknown until Runtime reports. | Unknown until Runtime reports. | Depends on provider egress and allowed tunnel mechanism; not assumed. | Not assumed; export is an explicit file, not automatic persistence. | Architecturally supported when Python, QEMU/websockify, and a compatible tunnel can run. | Generic adapter behavior and manual-execution error are automated-tested. | No individual provider has been environment-tested. Provider restrictions are not bypassed. |
| Remote Linux server / VPS with OpenSSH | `SSHProviderAdapter`; system `ssh`, BatchMode, quoted argv. Implemented + automated-tested. | Unknown until a real remote Runtime probe; adapter does not invent values. | Runtime detects after bootstrap. | Public IP/SSH is supplied by the user, not assumed. TEN tunnel still selected by capability. | Depends on the remote filesystem; not assumed persistent. | Runtime can be started through TUEL; Window VNC uses the same authenticated tunnel. | SSH-unavailable behavior, remote argv quoting, session/input/timeout propagation are automated-tested. | No real SSH server tested. Local SSH cancellation can leave a remote process running; remote bootstrap/probe is not yet automated. |
| Oracle Cloud Infrastructure (OCI) tenancy | `OCIProviderAdapter`; the official `oci` CLI through TUEL, profile passed via `OCI_CLI_PROFILE` (argv cannot override it). Implemented + automated-tested (V9.1.0 step 7/8). | Unknown until a real tenancy probe; adapter invents no values. | Unknown until a real instance probe; no `/dev/kvm` claim. | Tenancy networking, VCN, and load balancers are not assumed. | Block/object storage and boot-volume persistence are not assumed. | Reachable on a real instance only after an actual bootstrap — not exercised here. | Cross-adapter acceptance suite (identity, honest-unknown inspection, fail-closed execution, registry coexistence); profile option-injection guard; Core independence guard extended with OCI SDK tokens; the installed `oci` 3.99.1 binary executed through TUEL (`--help`, exit 0). | **No live OCI tenancy call: no credentials in this environment. Not a verified OCI provider** — contract-complete only. |
| Sandboxed / restricted compute | Capability-driven; no adapter registered by default. | Unknown. | Unknown. | No inbound networking assumed. | No persistence or long session assumed. | Unsupported until an actual permitted execution mechanism is integrated. | Core reports unknown rather than false support. | No adapter; unsupported, not blocked by a claim of compatibility. |

## GPU passthrough reality by environment (V9.1)

| Environment | What the GPU looks like to TEN | Guest GPU options |
|---|---|---|
| Kaggle / ModelScope / Modal / Colab containers | `/dev/nvidia*` inside a container; no PCI device, no IOMMU, no `/dev/vfio`, no root | Virtual adapter only (`resolved = none`, reported as host-only). virgl only if a render node exists. **No passthrough.** |
| Bare-metal Linux with a GPU | PCI device + IOMMU groups + `/dev/vfio` + root | `passthrough-compute`, `passthrough-display` (with the display caveat), `virgl` |
| Cloud GPU VM (nested guest) | PCI device, but IOMMU is usually not exposed to the nested guest | Probed per session; passthrough only when IOMMU groups and `/dev/vfio` are actually present |
| vGPU / mediated-device hypervisor | `mdev` supported types with an NVIDIA vGPU license | Not implemented in V9.1; reported as unavailable rather than emulated |
| Windows/macOS host | Runtime targets Linux/QEMU | No GPU passthrough; the Controller is only the client |

TEN never presents a GPU inside the guest that the host cannot really provide.

## Capability rules

- `available` and `degraded` are the only levels treated as supported by
  `ProviderCapabilities.supports()`. `manual`, `unavailable`, and `unknown` are not.
- Kaggle is one test target, not TEN Core. No Core branch selects behavior by
  provider name.
- Adding an adapter requires implementing `ProviderAdapter.inspect()` and
  `ProviderAdapter.execute()`; Core and TUEL need no provider-specific edits.
