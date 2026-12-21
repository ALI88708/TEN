"""Reliable text clipboard access on Windows, with a Tk fallback.

Tk's clipboard behavior varies by window manager and focus state. TEN's target
Controller platform is Windows 10 Pro, so use the native Win32 clipboard API
there and retain Tk for other platforms.
"""
from __future__ import annotations

import sys
import time

import tkinter as tk


class ClipboardError(RuntimeError):
    pass


if sys.platform == "win32":
    import ctypes as C
    from ctypes import wintypes

    _user32 = C.windll.user32
    _kernel32 = C.windll.kernel32
    _CF_UNICODETEXT = 13
    _GMEM_MOVEABLE = 0x0002

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, C.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = C.c_void_p
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL

    def _open_clipboard() -> None:
        for attempt in range(10):
            if _user32.OpenClipboard(None):
                return
            time.sleep(0.05)
        raise ClipboardError("Windows clipboard is busy; close other clipboard tools and retry.")

    def get_text() -> str:
        _open_clipboard()
        try:
            handle = _user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return ""
            pointer = _kernel32.GlobalLock(handle)
            if not pointer:
                raise ClipboardError("Could not lock the Windows clipboard data.")
            try:
                return C.wstring_at(pointer)
            finally:
                _kernel32.GlobalUnlock(handle)
        finally:
            _user32.CloseClipboard()

    def set_text(text: str) -> None:
        data = text.encode("utf-16-le") + b"\x00\x00"
        _open_clipboard()
        try:
            if not _user32.EmptyClipboard():
                raise ClipboardError("Could not empty the Windows clipboard.")
            handle = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
            if not handle:
                raise ClipboardError("Could not allocate Windows clipboard memory.")
            pointer = _kernel32.GlobalLock(handle)
            if not pointer:
                _kernel32.GlobalFree(handle)
                raise ClipboardError("Could not lock Windows clipboard memory.")
            C.memmove(pointer, data, len(data))
            _kernel32.GlobalUnlock(handle)
            if not _user32.SetClipboardData(_CF_UNICODETEXT, handle):
                _kernel32.GlobalFree(handle)
                raise ClipboardError("Could not write to the Windows clipboard.")
            # The system owns the handle after a successful SetClipboardData.
        finally:
            _user32.CloseClipboard()

else:
    def get_text() -> str:
        root = tk.Tk()
        root.withdraw()
        try:
            return root.clipboard_get()
        except tk.TclError:
            return ""
        finally:
            root.destroy()

    def set_text(text: str) -> None:
        root = tk.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()


def copy_text(text: str) -> None:
    set_text(text)


def paste_text() -> str:
    return get_text()
