"""Provider-neutral scratch and export path resolution.

TEN never hardcodes a provider's directories. Resolution is environment- and
capability-driven so any Jupyter-compatible host works:

Temporary working files (disks, ISO cache, downloads) resolve in order:

1. ``TEN_SCRATCH`` — explicit user override (honoured even if it does not
   exist yet; callers create it).
2. ``TMPDIR`` — the host's advertised temp directory.
3. ``tempfile.gettempdir()`` / ``/tmp`` — platform defaults.

Exports (artifacts the user must be able to retrieve after the session)
resolve in order:

1. ``TEN_EXPORT_DIR`` (legacy ``TEK_EXPORT_DIR``) — explicit override.
2. The current working directory when writable — on notebook servers this is
   usually the user-visible notebook area.
3. The scratch directory.

Every probe degrades to the next candidate instead of assuming a provider
layout; no function here branches on a provider name.
"""
from __future__ import annotations

import os
import tempfile

SCRATCH_ENV = "TEN_SCRATCH"
EXPORT_ENV = "TEN_EXPORT_DIR"
LEGACY_EXPORT_ENV = "TEK_EXPORT_DIR"


def _writable(path: str) -> bool:
    try:
        return os.path.isdir(path) and os.access(path, os.W_OK)
    except OSError:
        return False


def scratch_candidates(env: dict | None = None) -> list[str]:
    """Ordered, existing-directory candidates for temporary working files."""
    environ = os.environ if env is None else env
    candidates: list[str] = []
    override = (environ.get(SCRATCH_ENV) or "").strip()
    if override:
        candidates.append(override)
    tmpdir = (environ.get("TMPDIR") or "").strip()
    if tmpdir:
        candidates.append(tmpdir)
    try:
        candidates.append(tempfile.gettempdir())
    except OSError:  # pragma: no cover - extremely rare
        pass
    candidates.append("/tmp")
    seen: set[str] = set()
    ordered: list[str] = []
    for item in candidates:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def scratch_dir(env: dict | None = None) -> str:
    """Directory for temporary working files; honours ``TEN_SCRATCH``."""
    environ = os.environ if env is None else env
    override = (environ.get(SCRATCH_ENV) or "").strip()
    if override:
        return override
    for candidate in scratch_candidates(environ):
        if os.path.isdir(candidate):
            return candidate
    return "/tmp"


def export_dir(env: dict | None = None) -> str:
    """Directory exports are written to; retrievable by the user when possible."""
    environ = os.environ if env is None else env
    override = (
        (environ.get(EXPORT_ENV) or "").strip()
        or (environ.get(LEGACY_EXPORT_ENV) or "").strip()
    )
    if override:
        return override
    cwd = os.getcwd()
    if _writable(cwd):
        return cwd
    return scratch_dir(environ)
