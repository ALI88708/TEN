"""Static safety policy for plugin sources (best effort, not a sandbox).

A plugin runs in its own Python process. That separates TEN's internals and
contains crashes, but CPython cannot stop native file/registry access. These
checks therefore refuse the specifically dangerous behaviours TEN bans —
global input capture, credential/session harvesting and disabling security —
before a plugin is ever loaded. They are a policy gate, not a proof of safety,
and the documentation says so.
"""
from __future__ import annotations

import re

_PATTERNS: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), reason)
    for pattern, reason in (
        (r"\bimport\s+keyboard\b|\bfrom\s+keyboard\b", "global keyboard hooking"),
        (r"\bkeyboard\s*\.\s*(hook|record|add_hotkey|on_press|on_release)", "global keyboard capture"),
        (r"\b(import|from)\s+pynput\b", "global input capture (pynput)"),
        (r"\bmouse\s*\.\s*(hook|record|on_click)", "global mouse capture"),
        (r"SetWindowsHookEx", "Windows global hook API"),
        (r"GetAsyncKeyState", "asynchronous key-state capture"),
        (r"\bpyHook\b", "Windows input hooking (pyHook)"),
        (r"_live_secret|session_secret|TEN_SESSION_SECRET", "session-secret access"),
        (r"tek_session|make_cookie_value|secret_to_str|descriptor_token", "session credential access"),
        (r"cookies?\.txt|\.cookies\b|CryptUnprotectData|keyring", "credential store access"),
        (r"disable_security|disable_plugin_security|bypass_permissions", "disabling the security boundary"),
        (r"install_plugin\s*\(|load_plugin\s*\(", "loading another plugin without authorization"),
    )
)


class PolicyError(RuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.code = "PLUGIN_POLICY_VIOLATION"
        self.message = message


def scan_source(source: str) -> None:
    """Raise PolicyError when a plugin source contains a banned capability."""
    for pattern, reason in _PATTERNS:
        match = pattern.search(source)
        if match:
            raise PolicyError(
                f"Plugin source is not allowed: {reason} ('{match.group(0)}')."
            )
