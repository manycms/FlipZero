"""A single-layer, borderless progress indicator for the FlipZero interface.

Unlike ttk.Progressbar, Tk's native theme never draws extra bevels/frames here.
"""
from __future__ import annotations

import tkinter as tk


class FlatProgressBar(tk.Canvas):
    """A square-ended, flat track and fill, with ttk-style maximum/value options."""

    def __init__(self, master, colors: dict, *, length: int = 190, height: int = 8):
        self.colors = colors
        self.maximum = 1.0
        self.value = 0.0
        self._length = length
        self._height = height
        super().__init__(master, width=length, height=height, bd=0,
                         relief="flat", highlightthickness=0,
                         bg=colors["surface"], takefocus=False)
        self.bind("<Configure>", self._paint)
        self._paint()

    def configure(self, cnf=None, **kwargs):
        if cnf is not None:
            kwargs = {**dict(cnf), **kwargs}
        if "maximum" in kwargs:
            self.maximum = max(1, float(kwargs.pop("maximum")))
        if "value" in kwargs:
            self.value = max(0, float(kwargs.pop("value")))
        result = super().configure(**kwargs) if kwargs else None
        self._paint()
        return result

    config = configure

    def _paint(self, _event=None):
        if not hasattr(self, "colors") or not hasattr(self, "value"):
            return
        self.delete("all")
        width = max(1, self.winfo_width())
        if width <= 1:
            width = self._length
        height = self._height
        # One track, one fill. No stroke, bevel, shadow or additional frame.
        self.create_rectangle(0, 0, width, height, fill=self.colors["elevated"], outline="", tags="track")
        progress = min(1.0, self.value / self.maximum)
        if progress > 0:
            self.create_rectangle(0, 0, width * progress, height,
                                  fill=self.colors["primary"], outline="", tags="fill")
