"""Export the guest disk and download it, in one user action.

``Export Disk`` only creates a QCOW2 **on the runtime**; the user then has to
hunt for it in the QCOW2 dialog. This flow does the whole round trip from the
guest display window: request the export, poll the real operation status, look
the new export up in the runtime's export list, and download it into
``Documents/TEN QCOW2 FILES``.

Everything is injected so the flow is testable without a network or a runtime.
"""
from __future__ import annotations

import time
from pathlib import Path

from .connect import ConnectError

DEFAULT_TIMEOUT_S = 600.0
DEFAULT_POLL_S = 1.0


def export_and_download(
    secret: bytes,
    host: str,
    cookie,
    *,
    scheme: str = "https",
    control=None,
    status=None,
    list_fn=None,
    download=None,
    transport=None,
    sleep=time.sleep,
    progress=None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    poll_s: float = DEFAULT_POLL_S,
    library: str | Path | None = None,
    timeout: float = 120.0,
):
    """Export the disk on the runtime, then download it into the library.

    ``progress(message, percent)`` is called with human-readable status text and
    ``None`` (indeterminate) or a 0-100 float.
    """
    if control is None or status is None:
        from .connect import control_vm, fetch_control

        control = control or control_vm
        status = status or fetch_control
    if list_fn is None or download is None:
        from .qcow2_export import download_export, list_exports

        list_fn = list_fn or list_exports
        download = download or download_export
    if transport is None:
        from .qcow2_export import _default_transport

        transport = _default_transport(secret, host, cookie, scheme, timeout)

    def report(message: str, percent=None) -> None:
        if progress:
            progress(message, percent)

    report("Exporting the disk on the runtime…", None)
    control(
        secret, host, cookie, "export", timeout_s=timeout_s, scheme=scheme,
    )

    deadline = time.monotonic() + timeout_s
    while True:
        result = status(secret, host, cookie, timeout_s=timeout, scheme=scheme)
        state = result.get("status")
        details = result.get("details") or {}
        if state == "failed":
            raise ConnectError(
                str(details.get("code", "EXPORT_FAILED")),
                str(details.get("message", "The runtime could not export the disk.")),
            )
        if state == "completed":
            break
        if time.monotonic() >= deadline:
            raise ConnectError(
                "TIMEOUT", f"The disk export did not finish within {int(timeout_s)} s.",
            )
        report("Exporting the disk on the runtime…", None)
        sleep(poll_s)

    path = details.get("path") or ""
    export_id = Path(str(path)).name if path else ""
    available = {
        str(item.get("export_id")): item for item in list_fn(transport)
    }
    if not export_id or export_id not in available:
        raise ConnectError(
            "EXPORT_NOT_FOUND",
            "The runtime finished the export but does not list the file.",
        )

    report(f"Downloading {export_id}…", 0.0)

    def on_chunk(offset: int, total: int) -> None:
        percent = 100.0 * offset / total if total else 100.0
        report(f"Downloading {export_id}…  {percent:.0f}%", percent)

    info = download(
        transport, export_id, progress=on_chunk, library=library,
    )
    report(f"Saved {info.path.name} to your QCOW2 library.", 100.0)
    return info
