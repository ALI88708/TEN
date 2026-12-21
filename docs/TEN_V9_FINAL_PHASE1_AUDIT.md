# TEN V9 Final — Phase 1 Repository Audit

**Date:** 2026-12-11
**Source:** user-approved `TEN-V9` tree, preserved in commit `6483027`
**Method:** direct source/test review on Windows; no product edits during the audit. Parallel review agents were unavailable (HTTP 429), so all findings below were checked locally against the named files.

## Baseline

Windows 10 IoT Enterprise LTSC x64, Python 3.14.6, pytest 9.1.1: **430 collected; 385 passed, 1 failed, 44 skipped**. The failure is `test_timeout_kills_the_process_and_returns_diagnostics` (`signal.SIGKILL` absent on Windows). No QEMU or qemu-img executable is installed. Live provider/VM behavior is NOT VERIFIED in this run.

## Findings register

Severity describes realistic impact, not merely missing optional hardening.

| ID | Severity | Area | Evidence and trigger | Required phase |
|---|---|---|---|---|
| F01 | High | QEMU stop truth | `qemu.py:415-439`: after SIGKILL fails, `_cleanup_all()` forgets the still-live process and returns; `operations.py:125-131` can then report stopped/completed. | 4 |
| F02 | High | QMP freeze vs process death | `session.py:334-346,384-390`, `metrics.py:71-73`: watchdog/wait/UI use QMP-backed `is_alive()`; a frozen QMP can stop a healthy VM or display Stopped while QEMU runs. | 4 |
| F03 | High | Export overwrite safety | `disk.py:153-173`: conversion writes directly to destination and failure deletes it even when it pre-existed; successful output is not revalidated. | 4 |
| F04 | High | Disk overwrite safety | `disk.py:59-85`: overwrite deletes the old disk before replacement is known to be valid. Existing files are reused without QCOW2 validation. | 4 |
| F05 | Medium | TUEL Windows process tree | `tuel.py:158-164`: Windows evaluates nonexistent `signal.SIGKILL`; direct-child kill does not handle descendants holding pipes. | 4 |
| F06 | Medium | Viewer recovery controls | `viewer.py:79-140`: static module import precedes all JS wiring; if `/core/rfb.js` fails, Reconnect and Fullscreen are not wired and boot status can remain Connecting. | 5 |
| F07 | Medium | Viewer action errors | `viewer.py:108-139`: CAD is callable before connection; fullscreen Promise rejection is unhandled; credential/security failures can leave stale status. | 5 |
| F08 | Medium | Relay endpoint port | `session.py:160,317-324`: `hostname` drops a non-default relay port for Origin and the printed controller target, while descriptor construction retains `netloc`. | 4 |
| F09 | Medium | QEMU network isolation | `qemu.py:282-315`: no explicit guest network profile; default QEMU networking is inherited and raw extra args can replace network/device boundaries. | 2/3 |
| F10 | Medium | Raw QEMU security overrides | `guest_config.py:92-96`, `qemu.py:312-314`: arbitrary args can expose VNC/QMP, add host devices/shared folders, or disable sandboxing. | 2 |
| F11 | Medium | ISO credential leak | `iso_manager.py:67-71,155-156`: default display name can include URL query/userinfo and is printed even though the separate URL logger is redacted. | 2 |
| F12 | Medium | ISO partial/collision cache | `iso_manager.py:145-157`, `fetch_iso.py:15-41`: direct-to-final downloads can leave crash partials; URL-basename cache keys can reuse a different URL's image. | 4 |
| F13 | Medium | Terminal process cleanup | `authproxy.py:392-439`: bash is terminated without bounded kill/wait or descendant cleanup; spawn happens after 101 and can fail without a useful error. | 4 |
| F14 | Medium | Metrics stale/racy UI | `control_panel.py:54-97`: overlapping polls can apply older results last; failures leave old host/QEMU values visible. | 5 |
| F15 | Medium | Display startup failure | `display.py:43-64`: immediate exit/timeout raises without consistently reaping/resetting; a retry can return success merely because the old child is alive. | 4 |
| F16 | Medium | Watchdog restart budget | `watchdog.py:113-119`: successful recovery never resets restart count, so the documented consecutive-failure budget becomes a lifetime budget. | 4 |
| F17 | Medium | Capability/KVM evidence | `detect.py:88-89`: KVM checks existence, not usability; OS/arch/namespaces/cgroups/seccomp and applied isolation are not represented in a security profile. | 3 |
| F18 | Low | AuthProxy information/cache handling | `authproxy.py:359-364,745-751`: metrics exposes raw exception text; error JSON lacks uniform `no-store`. | 2 |
| F19 | Low | Rate-limiter memory/proxy trust | `authproxy.py:68-91,284-298`: entries are never pruned; `Cf-Connecting-Ip` is trusted for every local tunnel path, including non-Cloudflare relay. | 2 |
| F20 | Low | WebSocket backend handshake | `authproxy.py:635-680`: backend response is not required to be 101; backend timeout is not normalized before the long-lived pipe. | 4 |
| F21 | Low | Terminal packaging/provider copy | `terminal_window.py:23-25`: user-visible Kaggle label; `websocket-client` is imported but not declared by `ten-controller`. | 5/7 |
| F22 | Low | Dependency/download bounds | `deps.py`: apt/curl and existing-cloudflared validation lack bounded checks; architecture is assumed amd64. | 3/4 |
| F23 | Low | Export/operation history | `operations.py:80-86`: `wait(old_id)` returns the current operation, potentially a newer one, rather than the requested operation's terminal result. | 4 |
| F24 | Low | Packaging text | Runtime `pyproject.toml` and package docstrings contain mojibake (`�?`). | 7 |
| F25 | Low | SSH option boundary | `providers/ssh.py:73-79`: destination precedes `--`; a host beginning with `-` can be parsed as an SSH option. | 2 |

## Existing protections retained

The audit also confirmed the existing loopback-only VNC/websockify/QMP model, private QMP directory, single-use timestamped kickoff, cookie/session binding, Origin checks on state-changing routes, bounded control bodies, redacted descriptor/viewer logging, argv-list subprocesses, no automatic QEMU restart, and no automatic clipboard/shared-folder/USB sharing. These paths must not be regressed.

## Phase 1 gate

**PASS with findings recorded.** No unclassified known issue from this audit is silently dropped. Implementation proceeds in the required phase order. Items requiring real Linux/QEMU/provider/Windows-live verification will be reported NOT VERIFIED rather than inferred from unit tests.
