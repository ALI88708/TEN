# QCOW2 Manager

TEN boots QCOW2 disks as a first-class alternative to an ISO. The Controller is
a Windows machine and QEMU runs on the remote runtime, so a disk always travels
over a signed upload channel — a Windows path is never sent to the runtime.

## Local library

Default location (created automatically):

```
%USERPROFILE%\Documents\TEN QCOW2 FILES
```

The real Documents folder is read from the Windows Shell Folders registry key
(`Personal`), falling back to `~/Documents` — it is not assumed to live at the
default path. `index.json` next to the disks records each import's SHA-256,
timestamp, QCOW version, virtual size and backing-file warning.

## Validation

`tek_controller.qcow2.inspect_file(path, use_qemu_img=None)`:

* magic `QFI\xfb`, QCOW version 2 or 3, non-zero virtual size, header not
  truncated, backing-file name inside the file.
* Errors are stable codes: `NOT_FOUND`, `TRUNCATED`, `NOT_QCOW2`,
  `UNSUPPORTED_VERSION`, `INVALID_SIZE`, `CHECK_FAILED`.
* When `qemu-img` exists it additionally runs `qemu-img check` and
  `qemu-img info --output=json` (`method = "qemu-img"`); otherwise the header
  parser alone is used (`method = "header"`). Windows Controllers normally take
  the header path.
* A file with a backing file is flagged as **not self-contained**; it is never
  presented as a standalone disk.

## Import

`import_file(source)` validates first, then copies to a temp file inside the
library, verifies the copy's SHA-256 against the source, and only then publishes
it atomically. Existing files are never overwritten without `overwrite=True`;
name collisions get `name-1.qcow2`, `name-2.qcow2`, … Names are sanitized and
confined to the library directory (no traversal).

## Booting a disk

1. **Choose the guest OS → Or use QCOW2 file.** The picker lists the library
   (name, virtual size, file size, QCOW version) with **Browse…** (native
   Windows Explorer), **Import to library**, **Use selected**, **Refresh**.
2. On Boot the Controller uploads the file, then sends one signed provisioning
   request with `disk_id` (a server-issued identifier) instead of `iso_url`.

Upload protocol (all requests HMAC-signed like provisioning, cookie + Origin):

| Route | Purpose |
|---|---|
| `POST /tek/disk` `{"action":"begin",name,size_bytes,sha256}` | returns `upload_id` and the **server offset**; a completed disk with the same hash returns `status=complete` (deduplicated) |
| `POST /tek/disk/chunk` (octet-stream, `X-TEN-Upload`, `X-TEN-Offset`) | appends at the exact offset; `409 OFFSET_MISMATCH` returns the authoritative offset |
| `POST /tek/disk` `{"action":"complete",upload_id}` | only after size + SHA-256 + `qemu-img check`; returns `disk_id` |
| `POST /tek/disk` `{"action":"abort",upload_id}` | discards a partial upload |
| `POST /tek/disk/export` `{"action":"list"}` | exported files with `export_id`, `size_bytes`, SHA-256 |
| `POST /tek/disk/export` `{"action":"read",export_id,offset,length}` | octet-stream range; headers `X-TEN-Next-Offset`, `X-TEN-More` |
| `POST /tek/disk/export` `{"action":"delete",export_id}` | removes an export from the runtime |

### Downloading an export back to Windows

`Export Disk` leaves `ten-export-<id>.qcow2` on the runtime, where it is only
reachable through the notebook provider. **Or use QCOW2 file → Download from
runtime…** lists those exports with their sizes, then streams the chosen one in
4 MiB ranges into the local library. The download:

* resumes from the local `.download-<id>.part` file after a dropped connection,
* refuses a file whose SHA-256 differs from the runtime's (`EXPORT_HASH_MISMATCH`),
* refuses a file that does not parse as QCOW2 (`NOT_QCOW2`),
* never overwrites an existing library disk (`name-1.qcow2`, …),
* publishes atomically and records the import in `index.json`.

### One-click export from the guest display window

The display window's toolbar (and its Reconnect overlay) has **Export QCOW2
file** next to Reconnect. It runs the whole round trip without opening the
QCOW2 dialog:

1. request `export` over the signed `/tek/control` route and poll its real
   status (the VM must be stopped, `VM_MUST_BE_STOPPED` is surfaced verbatim);
2. look the new file up in `/tek/disk/export` and refuse to download anything
   the runtime does not list (`EXPORT_NOT_FOUND`);
3. download it into `Documents/TEN QCOW2 FILES` with the checks above;
4. log the progress to the dashboard and open the library folder in Explorer.

The page never holds the signing secret. It calls a small pywebview API in the
viewer host process, which forwards to a loopback `127.0.0.1` bridge in the
Controller. The bridge listens on an ephemeral port and requires a per-launch
`X-TEN-Bridge` token (compared in constant time); a missing or wrong token is a
plain 403. Plain browsers without the pywebview host leave the button disabled.

Export ids are validated file names inside the runtime's export directory;
a client never supplies a path. A stopped VM is still required to create an
export (`VM_MUST_BE_STOPPED`), because converting a disk under a running QEMU
would produce a corrupt image.

Rules enforced on the runtime: per-chunk cap (8 MiB), declared total size,
free-space check at `begin`, `.part` files for anything incomplete, hash
mismatch or invalid QCOW2 rejected and removed, `disk_id` opaque and
server-generated (path traversal impossible). The Controller resumes from the
server's offset after failures, refreshes the session cookie per request, and
never marks a partial file complete.

A disk-only guest sends no ISO: QEMU gets no `-cdrom` and boots the attached
QCOW2. Provisioning still validates the plan (RAM/vCPU) and rejects impossible
requests with a 400 before the one-shot slot is consumed.

## Limits

* Upload bandwidth is the provider tunnel's; multi-GB disks take time. Progress
  is shown in real bytes.
* Overlays whose backing file is not uploaded with them remain marked as
  dependent; TEN does not pretend they are standalone.
* A stopped-VM export and an upload are different paths: export produces a
  QCOW2 from the runtime, upload imports one to it.
