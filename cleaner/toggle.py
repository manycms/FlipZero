"""Keyboard-operable, anti-aliased switch rows for native Tk settings."""
from __future__ import annotations

import tkinter as tk
from PIL import Image, ImageDraw, ImageTk


class SettingSwitch(tk.Frame):
    """One full-row click target with a smooth two-state switch.

    The supplied command owns state changes (including cancellation or errors).
    Calling set_state after a command keeps the switch synchronized with the
    actual persisted state, rather than optimistically toggling the artwork.
    """

    def __init__(self, master, palette, title: str, hint: str, command, *, checked=False):
        super().__init__(master, bg=palette["surface"], bd=0, highlightthickness=0)
        self.palette = palette
        self.command = command
        self.checked = bool(checked)
        self._enabled = True
        self._images = {}
        self._build_images()

        text = tk.Frame(self, bg=palette["surface"], bd=0)
        text.pack(side="left", fill="x", expand=True, pady=8)
        self.title_label = tk.Label(text, text=title, bg=palette["surface"], fg=palette["text"],
                                    font=("Segoe UI Semibold", 10), anchor="w")
        self.title_label.pack(anchor="w")
        self.hint_label = tk.Label(text, text=hint, bg=palette["surface"], fg=palette["muted"],
                                   font=("Segoe UI", 9), anchor="w", justify="left", wraplength=600)
        self.hint_label.pack(anchor="w", pady=(4, 0))
        self.switch = tk.Canvas(self, width=52, height=30, bg=palette["surface"], bd=0,
                                highlightthickness=0, cursor="hand2", takefocus=True)
        self.switch.pack(side="right", padx=(14, 2), pady=12)
        self._picture = self.switch.create_image(26, 15, image=self._images[self.checked])
        for widget in (self, text, self.title_label, self.hint_label, self.switch):
            widget.bind("<Button-1>", self._activate)
            widget.configure(cursor="hand2")
        self.switch.bind("<space>", self._activate)
        self.switch.bind("<Return>", self._activate)
        self.switch.bind("<FocusIn>", lambda _event: self._paint())
        self.switch.bind("<FocusOut>", lambda _event: self._paint())

    def _build_images(self):
        scale = 4
        w, h = 52, 30
        for checked in (False, True):
            img = Image.new("RGBA", (w * scale, h * scale), (0, 0, 0, 0))
            paint = ImageDraw.Draw(img)
            bg = self.palette["primary"] if checked else (
                "#405471" if self.palette["bg"].lower() in ("#0c1424", "#0f172a") else "#C9D4E3")
            paint.rounded_rectangle((2 * scale, 3 * scale, 50 * scale, 27 * scale),
                                    radius=12 * scale, fill=bg)
            cx = 37 if checked else 15
            paint.ellipse(((cx - 9) * scale, 6 * scale, (cx + 9) * scale, 24 * scale),
                          fill="#FFFFFF")
            self._images[checked] = ImageTk.PhotoImage(img.resize((w, h), Image.Resampling.LANCZOS), master=self)

    def _paint(self):
        self.switch.itemconfigure(self._picture, image=self._images[self.checked])
        self.switch.configure(cursor="hand2" if self._enabled else "arrow")

    def _activate(self, _event=None):
        if self._enabled:
            self.command()
        return "break"

    def set_state(self, checked: bool, *, enabled: bool = True):
        self.checked = bool(checked)
        self._enabled = bool(enabled)
        self._paint()
        self.title_label.configure(fg=self.palette["text"] if enabled else self.palette["muted"])
        self.switch.configure(takefocus=enabled)
