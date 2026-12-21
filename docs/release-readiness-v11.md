# Release readiness review — TEN V9.1.0 development bundle

## Scope

A user-path and code-path bug hunt was performed for the remote terminal and release bundle. No GitHub push, tag, or release was created. This is local test evidence, not a third-party security certification.

## Findings addressed

1. **Terminal ran directly on the provider:** the previous authenticated WebSocket launched `/bin/bash` on the host. It now requires Bubblewrap and `prlimit`; there is no unrestricted Bash fallback.
2. **Host access was too broad:** the sandbox uses mandatory user and network namespaces, UID/GID 65534, dropped capabilities, a read-only `/usr`, minimal `/etc`, private `/dev`, `/proc`, and `/tmp`, and only one persistent writable host mount (`/workspace`). The host's `/home`, `/root`, `/run`, and other mounts are not included.
3. **Credential leakage:** the sandbox starts with a cleared environment and receives no TEN API key or session secret. Shell history is disabled; its home is temporary and removed when the connection closes.
4. **Resource abuse:** per-process CPU/file-size/file-descriptor/core limits are enforced through `prlimit`. At most two authenticated terminal sessions can run at once; further attempts get HTTP 429.
5. **Interactive usability:** direct pipes were replaced with a PTY. The runtime supports bounded resize controls and the Controller provides Ctrl+C, history in memory, and an isolated-shell status label.
6. **Misleading product scope:** documentation and UI explain the feature is a provider-side Linux sandbox over authenticated WSS, not SSH, not a separate VM, and not the Windows guest console.

## Final automated test results

| Package | Result |
|---|---:|
| `ten-core` | 36 passed, 3 skipped |
| `ten-mesh` | 43 passed |
| `ten-controller` | 286 passed, 79 skipped |
| `ten-runtime` | 595 passed, 28 skipped |

The runtime terminal suite checks sandbox arguments, refused direct-host-shell fallback, authenticated WSS/PTY behavior, concurrency limits, and process cleanup. The PTY integration test injects a fake sandbox command; it does **not** claim to execute Bubblewrap in this build environment. Core/mesh had no source changes in this pass.

`tools/audit_release_fixes.py` validates placeholder credentials, embedded wheel parity, platform bundles, installers, Windows updater, license disclaimer, and terminal sandbox wiring. Its final check count is captured at package audit time.

## Remaining release gates (not claimed complete)

- Run the manual provider acceptance list in `docs/terminal-sandbox-security.md`, including a real Bubblewrap launch, filesystem-denial checks, network isolation, and disconnect cleanup.
- Verify Windows Controller installation and GUI behavior on a real Windows 10/11 x64 machine.
- Run clean-install tests for Windows/Linux/macOS bundles on their target operating systems.
- Review archive and wheel checksums, agree final version/release notes, and obtain human approval before publishing.
- Rotate any API key that has appeared in notebook output or chat before using a public/release environment.

The release archive must preserve `LICENSE`, including its third-party provider disclaimer, and the original rollback ZIP remains untouched.
