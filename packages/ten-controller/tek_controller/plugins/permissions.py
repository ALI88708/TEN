"""Plugin permission vocabulary. Nothing is granted implicitly."""
from __future__ import annotations

KNOWN_PERMISSIONS = frozenset({
    "ui.register",
    "ui.modify",
    "vm.read",
    "vm.manage",
    "storage.read",
    "storage.write",
    "provider.read",
    "provider.manage",
    "settings.read",
    "settings.write",
    "system.command",
    "network.access",
})

# Permissions the current extension API actually implements. Asking for the
# others is reported honestly instead of being silently honoured.
SUPPORTED_PERMISSIONS = frozenset({
    "ui.register", "vm.read", "vm.manage", "storage.read",
    "provider.read", "settings.read", "settings.write",
})


class PermissionError(RuntimeError):
    def __init__(self, permission: str) -> None:
        super().__init__(f"Permission denied: {permission}")
        self.permission = permission
        self.code = "PLUGIN_PERMISSION_DENIED"
        self.message = str(self)


def require(granted, permission: str) -> None:
    if permission not in frozenset(granted):
        raise PermissionError(permission)
