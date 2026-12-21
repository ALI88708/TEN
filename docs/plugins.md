# TEN Plugin System

Plugins extend TEN without editing Core: UI pages, VM information and actions,
storage/provider information and a small settings surface, all behind explicit
permissions.

## Honest isolation statement

A plugin runs in a **separate Python process** and talks JSON lines over stdio.
It never receives the TEN app object, a session secret, a cookie, a descriptor
token, or keyboard/mouse events. The parent re-checks every API call against
the plugin's grants.

**CPython process isolation is not an OS sandbox.** It contains crashes and
keeps plugin code away from TEN internals, but it cannot stop native file or
registry access by deliberately malicious Python. The static policy (below)
blocks the specific abuses TEN bans; it is a policy gate, not a proof of
safety. Install only plugins you trust, and grant only what they need.

## Manifest (`manifest.json`)

```json
{
  "id": "hello-ten",
  "name": "Hello TEN",
  "version": "1.0.0",
  "author": "TEN project",
  "description": "Demo panel",
  "min_ten_version": "9.1.0",
  "entry_point": "main.py:register",
  "permissions": ["ui.register", "vm.read", "storage.read"],
  "dependencies": []
}
```

Validation rejects missing fields, bad ids, unknown permissions, entry points
outside the plugin directory and a `min_ten_version` newer than the running
Controller.

## Permissions

`ui.register`, `ui.modify`, `vm.read`, `vm.manage`, `storage.read`,
`storage.write`, `provider.read`, `provider.manage`, `settings.read`,
`settings.write`, `system.command`, `network.access`.

Implemented today: `ui.register`, `vm.read`, `vm.manage`, `storage.read`,
`provider.read`, `settings.read`, `settings.write`. Asking for the others is
reported as `UNSUPPORTED_PERMISSIONS` — never silently honoured.

* Nothing is granted at install time. **Info → Manage Plugins → Permissions…**
  shows exactly what the manifest requests; you grant or revoke each one.
* Enabling without a grant fails with `PERMISSION_REQUIRED` and the list.
* Every API call is checked again at runtime and written to `audit.log`.

## Banned behaviour (static policy, checked on install and every enable)

Global keyboard hooks or capture (`keyboard`, `pynput`, `SetWindowsHookEx`,
`GetAsyncKeyState`, `pyHook`), global mouse capture, reading session secrets or
cookies (`_live_secret`, `TEN_SESSION_SECRET`, `tek_session`, cookie/token
helpers, credential stores), disabling the security boundary, and loading other
plugins without authorization. TEN itself forwards keyboard/mouse to the guest;
plugins receive **no user input events** — only declarative button actions.

## API (child-side `api`)

| Call | Permission | Notes |
|---|---|---|
| `api.ui.register_page(title, subtitle, widgets)` | `ui.register` | Declarative UI rendered by TEN |
| `api.vm.status()` | `vm.read` | Sanitized session/guest state, no secrets |
| `api.vm.action("reset" | "shutdown" | "export")` | `vm.manage` | Same actions as the dashboard |
| `api.storage.list_qcow2()` | `storage.read` | Local library metadata |
| `api.provider.info()` | `provider.read` | Provider name + capability flags |
| `api.settings.get()` / `api.settings.set(values)` | `settings.read` / `settings.write` | Only `fit_display`, `scale_percent`, `show_grid` |
| `api.log(text)` | — | Written to the plugin audit log |
| `api.on_action(handler)` | — | Receives `(action, values)` from plugin buttons |

Declarative widgets: `{"type":"label","text":…}`, `{"type":"entry","id":…}`,
`{"type":"button","text":…,"action":…}`, `{"type":"separator"}`. TEN renders
them in its own process; clicks become `ui_action` events with entry values.
Handler threads are separate from the protocol reader, so handlers may call the
API without deadlocking.

## Manager

**Info → Manage Plugins**: Install from folder, Update from folder (must be a
newer version), Enable, Disable, Permissions…, Uninstall, Refresh. Failures are
shown with their real code (`ALREADY_INSTALLED`, `NOT_NEWER`,
`PLUGIN_POLICY_VIOLATION`, `INCOMPATIBLE`, …). Selection survives refreshes.

State lives in `<settings>/plugins/`: `plugins.json` (enabled + grants),
`audit.log` (installs, grants, denials, API calls). Closing TEN stops every
plugin process.

## Example

`examples/plugins/hello-ten/` — a panel that logs session state and the QCOW2
library. Copy it anywhere and use **Install…**, then grant `ui.register`,
`vm.read`, `storage.read`, then **Enable**.
