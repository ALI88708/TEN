# TEN V9 Final Engineering Report

**Date:** 2026-12-10  
**Status:** Implemented and automated/integration tested locally. Real-provider
acceptance is blocked, not claimed. No local Git repository exists, so no commit
or clean-tree claim is made.

Classification: **Implemented**, **Automated-tested**, **Integration-tested**,
**Real-world verified**, **Not yet verified**, **Blocked**.

## 1. Repository state before and after

Before: TEK v8 source with Controller/Runtime packages, no TUEL, no TEN Core, no
Provider Compatibility Layer, hardcoded Cloudflare session startup, TCG-only
QEMU, obsolete UI placeholders, and a broken stale editable Controller install.
The local tree had Window VNC work but no live guest verification.

After: V9 package versions, one shared Core/TUEL/PCL, capability-driven Runtime,
selectable tunnels, explicit session state, authorized VM controls and storage
export, integrated Controller state/actions, ordered guest catalog, corrected
packaging, and evidence/limitations documentation.

There is no `.git` under `Desktop\Emv`. Package metadata and `git ls-remote`
identify `https://github.com/ALI88708/TEN`; upstream main/tag TEK-v8-beta is
`ee17dc5f851a95a358fdfc8e20866ccc76f5ec86`. Comparison used a temporary clone,
never a reset or clean of the local source.

## 2. Final architecture

- **TEN Core:** provider-neutral capabilities, TUEL, registry, adapters.
- **TEN Runtime:** environment inspection, safe allocation, QEMU, storage,
  lifecycle, watchdog, selected tunnel, Auth Proxy, viewer/status/control.
- **TEN Controller:** Tk UI, descriptor/environment parsing, real dashboard,
  authenticated clients, native Window VNC child process.
- **Media/auth:** existing QEMU RFB, websockify, tunnel, kickoff, cookie,
  Origin, CSP, and noVNC path preserved.
- **Evidence:** old descriptors remain valid; optional `ten.capabilities.v1`
  adds partial/unknown environment support without secrets.

## 3. Components completed

- `ten-core` capabilities, TUEL, registry, TenCore, notebook and SSH adapters.
- Runtime resource planning, KVM/TCG selection, QMP reset, lifecycle/status,
  Cloudflare/relay selection, expected-vs-unexpected shutdown handling.
- Serialized reset/shutdown/export and stopped-VM QCOW2 export.
- Controller environment/state/dashboard/settings/control integration.
- Ordered ISO catalog and Windows 11 static requirements.
- Wheel/editable packaging and external-directory startup.

## 4. Components modified

Runtime `authproxy`, `control`, `detect`, `plan`, `qemu`, `guest_config`,
`session`, `disk`, `iso_manager`, `main`, tunnels, and package metadata.
Controller `app`, `connect`, `descriptor`, `session`, `snippet`, dashboard,
settings, connection, VM config, control panel, widgets, entry point, and
metadata. Architecture/protocol/README and test suites were updated.

## 5. Files created

Production:
- `packages/ten-core/pyproject.toml`, `README.md`, `tek_core/{__init__,capabilities,core,guests,tuel}.py`
- `tek_core/providers/{__init__,base,notebook,registry,ssh}.py`
- `tek_runtime/{viewer,operations,iso_catalog,tpm}.py`
- `tek_controller/{viewer,viewer_host}.py`

Tests: Core capability/TUEL/provider/Core/guest tests; Runtime capability,
resource, acceleration, tunnel, lifecycle/status, operation, control-route,
disk-export, ISO-catalog, TPM, and viewer-page tests; Controller environment,
VM-control, viewer-launcher, viewer-host, packaging, and GUI tests.

Documentation: `docs/{provider-matrix,os-compatibility,e2e-verification,limitations,v9-final-report}.md`,
`docs/superpowers/{specs,plans}/2026-12-09-ten-v9*`, and package READMEs.

## 6. Files modified

Key behavior files are listed in section 4. Existing tests were updated for the
viewer redirect, lifecycle labels, provider-independent copy, V9 versions, and
new control/capability behavior. No valid test was deleted to make a suite pass.

## 7. Files removed

- `packages/tek-controller/tek_controller/views/vnc_window.py` — obsolete
  intermediate browser-launch window, replaced by the native viewer path.
- Temporary `packages/*/build` artifacts generated during wheel verification
  were removed. No user source files were cleaned or reset.

## 8. Important fixes

- Broken stale editable install now points to the actual source and works.
- Runtime no longer hardcodes Cloudflare or assumes guest readiness from VNC.
- QEMU can select KVM only when available and cleans up after VNC password
  setup failure.
- Repeated network loss remains `Disconnected`, not a new VM failure.
- Accepted operations are polled for real completion/failure, not fake success.
- Expiration closes existing WebSocket pipes.
- Viewer URL validation rejects non-HTTPS public hosts, lookalike loopback
  hosts, and credentials in URLs.
- SSH client presence and tunnel binary presence no longer imply working remote
  execution/connectivity.
- Failed TUEL termination is not misreported as cancelled.
- Stale swtpm sockets cannot fake a live TPM; missing qemu-img is a capability
  error; status-provider errors return a safe 500; ISO URLs are redacted in logs.

## 9. Provider integrations

- **Manual notebook:** Implemented and automated-tested. It reports that the
  user must run the runtime cell; no launch API is invented.
- **Remote Linux SSH:** Implemented and automated-tested for client discovery,
  quoted argv, input/session/timeout propagation, and unavailable behavior.
  Real remote bootstrap is not yet verified.
- **Additional providers:** can be added by implementing `inspect()` and
  `execute()` without changing Core or TUEL. No individual extra provider is
  claimed compatible without evidence.

## 10. Provider compatibility matrix

See `docs/provider-matrix.md`. Kaggle is an integration/test target, not Core.
Hosted notebook and SSH support is capability-based. Sandboxes without an
adapter remain unsupported rather than falsely compatible.

## 11. Resource management results

**Automated-tested.** Actual cgroup/affinity/disk facts feed safe CPU/RAM/disk
plans with host reserves. Scratch capacity and guest disk allocation are
separate. Excess requests fail before downloads or process creation. GPU is
reported only through real `nvidia-smi` data. Provider defaults are not
hardcoded. Live provider resource values are **Not yet verified**.

## 12. QEMU results

**Automated-tested.** KVM/TCG argument selection, VNC discovery, QMP reset,
shutdown escalation, UEFI discovery, TPM argv/process lifecycle, and cleanup.
`swtpm` and Secure Boot OVMF are required only for guests that request them.
Real QEMU runs are **Blocked** on this Windows host and remain skipped.

## 13. Storage and persistence results

**Automated-tested.** QCOW2 create/validate, optional backing image, export via
`qemu-img convert`, partial-file cleanup, path rules, and stopped-VM enforcement.
Persistence is not inferred from a running disk. Export creates a provider-side
file; restore is manual through `GuestConfig.disk_path`. Real export/restore is
**Not yet verified**.

## 14. Session lifecycle results

**Integration-tested.** Runtime states include created/initializing/starting/
ready/connected/disconnected/recovering/stopping/stopped/failed/expired.
Controller adds disconnected/recovering/stopped/expired semantics. Expected
shutdown is not a watchdog failure, and tunnel recovery preserves session ID.
Guest OS readiness is not inferred from VNC.

## 15. Authentication and networking results

**Automated-tested.** Existing secret derivation, fingerprint, single-use
kickoff, HttpOnly/Secure/SameSite=Strict cookie, Origin checks, pre-upgrade WS
auth, CSP/no-store/no-referrer, and loopback-only VNC are preserved. Descriptor,
viewer, terminal, metrics, status, and control remain protected. Real Cloudflare
connectivity is **Not yet verified**.

## 16. Window VNC results

**Implemented + automated-tested + isolated window smoke.** Native Windows
window, no browser tab, stdin URL delivery, automatic cookie/RFB auth, fresh
reconnect URLs, and independent viewer/VM lifecycle. Live guest pixels,
keyboard, mouse, fullscreen guest interaction, and same-session remote reopen
are **Blocked** pending a real provider. The smoke's RFB module was a stub and
is not presented as guest proof.

## 17. Controller results

**Integration-tested.** Real provider/virtualization/allocation/persistence
fields, host-vs-guest metric labels, working reset/shutdown/export callbacks,
error reporting, disconnected state, provider-independent text, and accurate
settings. Shutdown preserves the runtime connection for export. Live workflow
is **Not yet verified**.

## 18. Terminal results

Existing authenticated interactive terminal and GUI tests pass. Desktop input
and terminal input are separate paths. A real provider shell session is **Not
yet verified** in this run.

## 19. Metrics results

**Automated-tested.** Host CPU/RAM/disk/GPU/process metrics are labeled HOST;
guest allocation comes from the descriptor, not invented host utilization.
Runtime status/control is cookie-protected. No guest CPU/RAM utilization is
claimed without a guest agent.

## 20. OS compatibility matrix

See `docs/os-compatibility.md`. The required sequence is encoded in Core and the
Runtime catalog. Alpine has historical partial evidence only. Other OS rows are
not run. Windows 11 requirements are validated, not boot-proven. The ten tests
per OS still require `docs/e2e-verification.md` to be executed.

## 21. Automated test results

Final clean runs on Python 3.14.6 / Windows:

| Package | Passed | Skipped | Failed |
|---|---:|---:|---:|
| `ten-core` | 20 | 0 | 0 |
| `ten-runtime` | 158 | 37 | 0 |
| `ten-controller` | 173 | 6 | 0 |
| **Total** | **351** | **44** | **0** |

These are the original author's Windows/Python 3.14.6 numbers, kept as a
historical record. Current post-audit results live in
`docs/TEN_V9_AUDIT_REPORT.md`.

Runtime skips require QEMU, websockify, real Linux/Kaggle services, or equivalent
infrastructure. Controller skips are environment/display dependent. They are
not counted as passes. `python -m compileall` also passes for all three packages.

## 22. Integration test results

- Real local Auth Proxy HTTP/cookie/Origin/control/status/expiration paths.
- Real subprocess TUEL execution, timeout, and cancellation.
- Real Tk GUI state/actions and Controller-to-Runtime snippet round trip.
- Native WebView2 window opened/rendered/closed through the real launcher.
- Fresh wheel installation and application startup outside the source tree.

These are not live provider end-to-end results.

## 23. Real end-to-end results

**Blocked.** No authorized live provider was available. Required evidence for a
real guest display, live updates, keyboard, mouse, fullscreen, reconnect, VM
controls, viewer close/reopen, and OS matrix is specified in
`docs/e2e-verification.md`. None of those cells is claimed as real-world
verified here.

## 24. Security review

Reviewed secret storage, URL/argv/log hygiene, cookie/Origin authorization,
viewer CSP, process lifecycle, SSH quoting, export paths, subprocess errors,
session expiration, and control authorization. Fixes in section 8 were covered
by new failing-first tests. No hardcoded production secret or public raw VNC
listener was introduced. A full external security audit remains unperformed.

The independent reviewer subagent failed twice before review with
`router policy class "default" queue max_wait_ms limit reached`. A separate
self-review was therefore performed; this is weaker than independent review and
is explicitly disclosed.

## 25. Installation and packaging results

All three wheels build at 9.0.0. A fresh venv installed them from the final
wheelhouse, imported all packages outside the repo, ran both version entry
points, completed `python -m tek_controller --smoke`, and reported
`No broken requirements found.` The stale global editable Controller install
was also repaired and smoke-tested. `pywebview` remains Windows-only.

The machine-wide `pip check` separately reports an unrelated pre-existing
`selenium`/`certifi` version conflict; TEN's isolated venv is clean. No global
dependency was upgraded to hide that unrelated issue.

## 26. Documentation changes

README, architecture, protocol, and package READMEs now describe V9. Added
provider matrix, OS evidence matrix, exact live verification procedure,
limitations, design/plan, and this report. Removed obsolete claims about
browser-only display, unimplemented transport/input, Kaggle-only Controller,
and a nonexistent notebook creation API.

## 27. Git commits

None. There is no local Git repository. No branch was created, no history was
rewritten, no push or force-push occurred, and no commit is claimed.

## 28. Remaining blockers

- Authorized real provider with QEMU/websockify and an allowed tunnel.
- Real guest input/display and OS installation media/licensing.
- Real SSH host for adapter/bootstrap verification.
- Independent code review service, which failed at the router twice.

## 29. Known limitations

See `docs/limitations.md`. Notably: no one-click SSH bootstrap wizard, no guest
readiness agent, no automatic persistence or disk download/upload protocol, no
live Windows 11 proof, TCG performance constraints, and no independent security
audit. Unknown provider capabilities remain unknown.

## 30. Exact install and run commands

Controller on Windows from this source checkout:

```powershell
cd <TEN repository root>
python -m pip install --no-cache-dir -e .\packages\ten-core -e .\packages\ten-controller
python -m tek_controller --version
python -m tek_controller --smoke
python -m tek_controller
```

Runtime in the provider environment:

```bash
python -m pip install --no-cache-dir -e ./packages/ten-core -e ./packages/ten-runtime
# Supply TEN_SESSION_SECRET (legacy name TEK_SESSION_SECRET still accepted)
# through the provider, then use the generated notebook snippet or call
# tek_runtime.main(guest=...) through the provider's permitted execution
# mechanism.
```

Build/install release wheels:

```powershell
python -m pip wheel --no-deps --no-cache-dir -w .\dist .\packages\ten-core .\packages\ten-runtime .\packages\ten-controller
python -m pip install --no-cache-dir --find-links .\dist ten-core==9.0.0 ten-runtime==9.0.0 ten-controller==9.0.0
```

Verification:

```powershell
cd packages/ten-core       ; python -m pytest
cd ..\ten-runtime          ; python -m pytest
cd ..\ten-controller       ; python -m pytest
python -m compileall -q .\ten-core\tek_core .\ten-runtime\tek_runtime .\ten-controller\tek_controller
```

Use `docs/e2e-verification.md` for the real-provider acceptance run.
