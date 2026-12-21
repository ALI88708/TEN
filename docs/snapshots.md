# Disk Snapshots

## Model

Every snapshot is a **QCOW2 overlay whose backing file is the VM's base disk**
(`<disk>.snapshots/<name>.qcow2`). Overlays never back onto other overlays, so
there are no chains to break. `index.json` beside them stores metadata and the
active boot disk, written atomically.

**These are disk snapshots.** No RAM or device state is saved; entries carry
`kind = "disk"` and the UI says so. A snapshot is not a backup: it lives next to
the base disk on the same (usually temporary) provider storage.

## Rules

* **Stopped VM required** for create/restore/delete/commit — writing overlays
  or committing under a running QEMU would corrupt the image. The runtime
  returns `409 SNAPSHOT_VM_RUNNING`.
* `create(name, description)` — `qemu-img create -f qcow2 -F qcow2 -b base`.
  A failed create registers nothing.
* `restore(name)` — only selects which file the **next** boot uses, after a
  `qemu-img check`. Nothing is deleted, so the previous state survives a failed
  restore. `restore("base")` goes back to the base disk.
* `delete(name)` — refuses the **active** overlay (`409 SNAPSHOT_ACTIVE`);
  restore base or another snapshot first.
* `commit(name)` — merges the overlay into the base, and is refused while any
  other overlay exists (`409 SNAPSHOT_DEPENDENTS`), because merging would
  change their backing content.
* `verify(name)` — checks the backing file exists and `qemu-img check` passes;
  failures are `SNAPSHOT_CORRUPT`.

## HTTP

`POST /tek/snapshots`, signed exactly like provisioning (cookie, Origin, HMAC
over timestamp + single-use nonce + body), with
`{"action": "list" | "create" | "restore" | "delete" | "commit" | "verify", "name", "description"}`.

Errors: `404 SNAPSHOT_NOT_FOUND`, `409 SNAPSHOT_VM_RUNNING` /
`SNAPSHOT_ACTIVE` / `SNAPSHOT_DEPENDENTS` / `SNAPSHOT_EXISTS`,
`501 SNAPSHOTS_UNAVAILABLE` (session has no disk), `400` otherwise.

The Controller exposes this in **Session → Snapshots**: list with active
marker, creation time, size and description; Create (name + description),
Restore, Restore base, Delete, Commit, Verify, Refresh. Operations run in a
worker thread with a freshly minted cookie per request, so long commits do not
hit cookie expiry.
