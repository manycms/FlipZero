"""Clipboard helpers for Telegram API credentials, without secrets in logs."""
from __future__ import annotations

import tkinter as tk

# Copying credentials from web pages can include invisible formatting characters.
_INVISIBLE = "\ufeff\u200b\u200c\u200d\u2060"


def sanitize_credential(raw: str) -> str:
    """Remove accidental whitespace and zero-width characters from API credentials."""
    return "".join(char for char in raw if not char.isspace() and char not in _INVISIBLE)


def paste_text(entry, value: str, *, replace_all: bool = False) -> None:
    """Paste sanitized text, replacing selection or content when requested."""
    if replace_all:
        entry.delete(0, tk.END)
        entry.insert(0, value)
    elif entry.selection_present():
        index = entry.index("sel.first")
        entry.delete("sel.first", "sel.last")
        entry.insert(index, value)
    else:
        entry.insert(tk.INSERT, value)
    entry.icursor(tk.END)
