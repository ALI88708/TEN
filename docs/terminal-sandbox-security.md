# Remote terminal sandbox: security boundary and verification

## What it is

The Controller's **Open Terminal** feature is an authenticated interactive Linux shell on the notebook provider. It is **not SSH** and does not implement the SSH protocol. The Controller connects to the Runtime's `/tek/terminal` WebSocket over HTTPS/WSS; TLS certificate validation stays enabled, the endpoint checks the session cookie and Origin before upgrading, and the session's secret material is not inherited by the shell.

On the provider, the Runtime launches Bubblewrap (`bwrap`) with a new user, mount, PID, IPC, UTS, and network namespace. The requested sandbox UID/GID is 65534, Linux capabilities are dropped, and the shell is attached to a PTY. The visible filesystem is deliberately small:

- `/usr` is read-only and supplies system commands and libraries.
- `/etc` is assembled from a few non-secret files; the provider's `/etc` is not mounted wholesale.
- `/workspace` is the only persistent writable host mount, selected from `TEN_TERMINAL_WORKSPACE`, `TEN_EXPORT_DIR`, `TEK_EXPORT_DIR`, or `/mnt/workspace`.
- `/tmp` is a private tmpfs capped at 512 MiB; the shell's home is a per-terminal temporary directory.
- `/dev` and `/proc` are private sandbox instances. Provider `/home`, `/root`, `/run`, `/mnt` (other than the selected workspace mount), and host network are not exposed.
- Core dumps, CPU time, individual file size, and open file descriptors have hard per-shell-process limits.

The endpoint **fails closed**: if Bubblewrap, `prlimit`, or a safe workspace is unavailable, it returns an error and does not start a host shell. It must never fall back to unrestricted Bash. At most two authenticated terminal sessions may run concurrently per Runtime; a third receives HTTP 429 until a slot is freed.

## Important limits

This is a Linux namespace sandbox, **not a separate VM**. It shares the provider's host kernel; kernel vulnerabilities or a misconfigured provider runtime are outside TEN's boundary. The shell has no Internet access by design, so package downloads and `apt install` are unavailable there. Commands operate on Linux host files exposed within the sandbox, not the Windows/Linux guest VM. This small Tk terminal is not a complete xterm emulator, so full-screen applications may not render correctly.

The `/workspace` bind is intentionally writable. Treat files in that provider workspace as data the terminal can read or change. If a provider exposes secrets inside that selected workspace, the shell can access them. No claim is made that Bubblewrap alone substitutes for provider-level VM/container isolation.

## Manual provider acceptance test

Run against a fresh Runtime after connecting the Controller:

1. **Normal commands:** `id`, `pwd`, `printf 'TEN_OK\\n'`, `ls -la /workspace`.
2. **Workspace persistence:** `touch /workspace/ten-write-test`; confirm the file appears in the provider workspace, then remove it.
3. **Host filesystem denial:** `ls /root`, `ls /home`, and `touch /etc/ten-write-test` should fail or show only the sandbox's minimal `/etc`.
4. **Network isolation:** `curl https://example.com` should fail because the sandbox has no network namespace connectivity.
5. **Process isolation:** `ps` should show only sandbox-visible processes, not provider host processes.
6. **Fail closed:** with Bubblewrap absent/blocked or the workspace unset, opening the terminal must show an error and must not spawn `/bin/bash` directly on the provider.
7. **Disconnect cleanup:** close the terminal and confirm its PTY/sandbox descendants exit; reconnect and verify a fresh shell starts.
8. **Credential hygiene:** confirm the printed API key/session secret is absent from terminal environment, command logs, and package files.

## Automated evidence in this workspace

- Sandbox argument policy tests verify namespaces, non-root sandbox UID/GID, capability drop, read-only `/usr`, one writable workspace bind, private bounded `/tmp`, a cleared environment, and fail-closed behavior.
- Runtime terminal tests exercise authenticated WebSocket framing and an interactive PTY using a fake sandbox launcher, so they do not claim to have executed Bubblewrap itself.
- The release test environment does not include Bubblewrap or the user's notebook provider. A live provider acceptance test is still required before claiming the sandbox works on every provider.
