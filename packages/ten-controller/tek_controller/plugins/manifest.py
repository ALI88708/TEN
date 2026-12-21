"""Plugin manifest loading and validation."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .. import __version__
from .permissions import KNOWN_PERMISSIONS

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_CALLABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REQUIRED = (
    "id", "name", "version", "author", "description",
    "min_ten_version", "entry_point", "permissions",
)


class ManifestError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PluginManifest:
    id: str
    name: str
    version: str
    author: str
    description: str
    min_ten_version: str
    entry_point: str
    permissions: tuple[str, ...]
    dependencies: tuple[str, ...] = ()

    @property
    def entry_module(self) -> str:
        return self.entry_point.split(":", 1)[0]

    @property
    def entry_callable(self) -> str:
        return self.entry_point.split(":", 1)[1]


def _version_tuple(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in text.split(".")[:3])
    except ValueError:
        raise ManifestError("BAD_MANIFEST", f"Invalid version string: {text!r}") from None


def load_manifest(path: str | Path, *, ten_version: str = __version__) -> PluginManifest:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError("BAD_MANIFEST", f"Cannot read manifest: {exc}") from None
    if not isinstance(data, dict):
        raise ManifestError("BAD_MANIFEST", "manifest.json must be a JSON object.")
    for field in _REQUIRED:
        if field not in data:
            raise ManifestError("BAD_MANIFEST", f"Missing manifest field: {field}")

    plugin_id = data["id"]
    if not isinstance(plugin_id, str) or not _ID_RE.fullmatch(plugin_id):
        raise ManifestError(
            "BAD_MANIFEST", "Plugin id must be lowercase letters/digits/dashes only.",
        )
    for field in ("name", "version", "author", "description", "min_ten_version"):
        if not isinstance(data[field], str) or not data[field].strip():
            raise ManifestError("BAD_MANIFEST", f"Manifest field '{field}' must be text.")

    entry_point = data["entry_point"]
    if not isinstance(entry_point, str) or ":" not in entry_point:
        raise ManifestError("BAD_MANIFEST", "entry_point must look like 'main.py:register'.")
    module, callable_name = entry_point.split(":", 1)
    if (
        module.startswith(("/", "\\")) or ".." in Path(module).parts
        or not module.endswith(".py") or not _CALLABLE_RE.fullmatch(callable_name)
    ):
        raise ManifestError(
            "BAD_MANIFEST", "entry_point must reference a file inside the plugin.",
        )

    permissions = data["permissions"]
    if not isinstance(permissions, list) or not all(isinstance(p, str) for p in permissions):
        raise ManifestError("BAD_MANIFEST", "permissions must be a list of strings.")
    unknown = sorted(set(permissions) - KNOWN_PERMISSIONS)
    if unknown:
        raise ManifestError("BAD_MANIFEST", f"Unknown permissions: {', '.join(unknown)}")

    dependencies = data.get("dependencies", [])
    if not isinstance(dependencies, list) or not all(isinstance(d, str) for d in dependencies):
        raise ManifestError("BAD_MANIFEST", "dependencies must be a list of strings.")

    if _version_tuple(data["min_ten_version"]) > _version_tuple(ten_version):
        raise ManifestError(
            "INCOMPATIBLE",
            f"Plugin requires TEN {data['min_ten_version']}, this is {ten_version}.",
        )

    return PluginManifest(
        id=plugin_id,
        name=data["name"],
        version=data["version"],
        author=data["author"],
        description=data["description"],
        min_ten_version=data["min_ten_version"],
        entry_point=entry_point,
        permissions=tuple(dict.fromkeys(permissions)),
        dependencies=tuple(dependencies),
    )
