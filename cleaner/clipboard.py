"""Layout independent text shortcuts and native Windows clipboard fallback."""
from __future__ import annotations

import sys
import time

CONTROL_MASK = 0x0004
SHIFT_MASK = 0x0001

# Windows virtual-key codes represent the physical key, regardless of RU/EN layout.
WINDOWS_VK = {86: "paste", 65: "select_all", 67: "copy", 88: "cut"}
KEYSYM_ACTIONS = {
    "v": "paste", "cyrillic_em": "paste",
    "a": "select_all", "cyrillic_ef": "select_all",
    "c": "copy", "cyrillic_es": "copy",
    "x": "cut", "cyrillic_che": "cut",
}


def shortcut_action(keysym: str, keycode: int, state: int, platform: str | None = None) -> str | None:
    """Translate Ctrl shortcuts independent of a Russian/English layout."""
    if keysym.lower() == "insert" and state & SHIFT_MASK:
        return "paste"
    if not (state & CONTROL_MASK):
        return None
    if (platform or sys.platform) == "win32":
        action = WINDOWS_VK.get(keycode & 0xFF)
        if action:
            return action
    return KEYSYM_ACTIONS.get(keysym.lower())


def _windows_clipboard_text() -> str:
    """Use Win32 CF_UNICODETEXT to support browsers and clipboard managers."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    # A different process may briefly hold the clipboard open.
    for attempt in range(5):
        if user32.OpenClipboard(None):
            break
        if attempt < 4:
            time.sleep(0.025)
    else:
        raise RuntimeError("Windows clipboard is busy")
    try:
        if not user32.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
            raise ValueError("Clipboard does not contain plain Unicode text")
        handle = user32.GetClipboardData(13)
        if not handle:
            raise RuntimeError("GetClipboardData failed")
        address = kernel32.GlobalLock(handle)
        if not address:
            raise RuntimeError("GlobalLock failed")
        try:
            return ctypes.wstring_at(address)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def read_clipboard_text(widget) -> str:
    if sys.platform == "win32":
        try:
            return _windows_clipboard_text()
        except (OSError, RuntimeError, ValueError, AttributeError):
            pass
    return widget.clipboard_get()
