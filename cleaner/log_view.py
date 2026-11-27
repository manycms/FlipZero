"""Compact, latest-first activity view with custom rectangular scrollbar."""
from __future__ import annotations

import tkinter as tk
from datetime import datetime
from tkinter import messagebox


def format_log_date(value: str) -> str:
    try:
        return datetime.fromisoformat(value).strftime("%d.%m.%Y  %H:%M:%S")
    except (TypeError, ValueError):
        return "Дата неизвестна"


def categorize(record: dict) -> str:
    msg = str(record.get("message", ""))
    mode = str(record.get("mode", "info"))
    if msg.startswith(("Разница счётчиков перед обработкой:", "Counter mismatch before run:",
                       "Сверка счётчиков:", "Counter sync:")):
        return "sync"
    if mode == "error" or msg.startswith(("Ошибка:", "Error:", "Осталось:", "Remaining:")):
        return "error"
    if msg.startswith(("Результат:", "Result:")):
        return "result"
    if mode in ("manual", "auto") or msg.startswith(("АВТО", "AUTO", "ВРУЧНУЮ", "MANUAL")):
        return "operation"
    return "info"


class PillScrollbar(tk.Canvas):
    """Draw a rectangular thumb with square upper/lower edges and no OS arrows."""

    def __init__(self, master, colors: dict, *, command):
        super().__init__(master, width=16, bd=0, highlightthickness=0,
                         bg=colors["surface"], cursor="hand2", takefocus=False)
        self.colors = colors
        self.command = command
        self.first, self.last = 0.0, 1.0
        self._drag_y = None
        self._drag_first = 0.0
        self.bind("<Configure>", lambda event: self._paint())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", lambda event: setattr(self, "_drag_y", None))
        self.bind("<MouseWheel>", self._wheel)

    def set(self, first, last):
        self.first = max(0.0, min(1.0, float(first)))
        self.last = max(self.first, min(1.0, float(last)))
        self._paint()

    def _metrics(self):
        height = max(1, self.winfo_height())
        track = max(1, height - 12)
        fraction = max(0, min(1, self.last - self.first))
        thumb_height = min(track, max(44, track * fraction))
        top = 6 + self.first / max(1e-9, 1 - fraction) * max(0, track-thumb_height)
        return top, thumb_height, height

    def _paint(self):
        self.delete("all")
        if self.last - self.first >= 0.999:
            return
        top, thumb, height = self._metrics()
        trough = self.colors["elevated"]
        self.create_rectangle(5, 6, 12, height-6, fill=trough, outline="")
        c = "#849BB9" if self.colors["bg"] == "#0C1424" else "#A7B8CE"
        # One continuous rectangle: no rounded or bulbous endcaps.
        self.create_rectangle(4, top, 13, top + thumb, fill=c, outline="")

    def _fraction_at(self, y):
        top, thumb, height = self._metrics()
        track = max(1, height - 12)
        travel = max(1, track-thumb)
        content_fraction = max(0, 1 - (self.last-self.first))
        return max(0.0, min(content_fraction, (y-6-thumb/2)/travel*content_fraction))

    def _press(self, event):
        top, thumb, _ = self._metrics()
        if top <= event.y <= top + thumb:
            self._drag_y = event.y
            self._drag_first = self.first
        else:
            self.command("moveto", self._fraction_at(event.y))

    def _drag(self, event):
        if self._drag_y is None:
            return
        _, thumb, height = self._metrics()
        travel = max(1, height - 12 - thumb)
        frac = max(0, 1 - (self.last-self.first))
        target = max(0, min(frac, self._drag_first + (event.y-self._drag_y)/travel*frac))
        self.command("moveto", target)

    def _wheel(self, event):
        if event.delta:
            self.command("scroll", -int(event.delta/120) * 3, "units")
        return "break"


class JournalPanel(tk.Frame):
    def __init__(self, master, palette: dict, *, language="ru"):
        super().__init__(master, bg=palette["surface"], bd=0, highlightthickness=0)
        self.p = palette
        self.language = language
        self._records = []
        self.text = tk.Text(self, bg=palette["surface"], fg=palette["text"],
                            font=("Segoe UI", 10), bd=0, highlightthickness=0,
                            wrap="word", state="disabled", padx=17, pady=10,
                            selectbackground=palette["row"], spacing1=3, spacing3=6)
        self.scroller = PillScrollbar(self, palette, command=self.text.yview)
        self.text.configure(yscrollcommand=self.scroller.set)
        self.scroller.pack(side="right", fill="y", padx=(0, 9), pady=7)
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("date", foreground=palette["muted"], font=("Segoe UI", 9))
        self.text.tag_configure("message", foreground=palette["text"], font=("Segoe UI", 10))
        self.text.tag_configure("error", foreground="#CB454C" if language == "ru" else "#CD434A")
        self.text.tag_configure("result", foreground="#167D62" if palette["bg"] != "#0C1424" else "#4ADEAC")
        self.text.tag_configure("accent", foreground=palette["primary"])
        self.text.tag_configure("sync", foreground=palette["muted"])
        self.text.tag_configure("sep", foreground=palette["border"], font=("Segoe UI", 2))
        # Fixed left guides replace spaces: all labels, messages and wrapped lines
        # begin on exactly the same vertical line, regardless of severity.
        self.text.tag_configure("entry_header", lmargin1=17, lmargin2=17,
                                tabs=("111p",), spacing1=2, spacing3=0)
        self.text.tag_configure("entry_message", lmargin1=17, lmargin2=17,
                                spacing1=2, spacing3=0)
        self.text.tag_configure("entry_gap", lmargin1=17, lmargin2=17,
                                spacing1=0, spacing3=3)
        self.menu = tk.Menu(self.text, tearoff=0)
        self.menu.add_command(label="Копировать" if language == "ru" else "Copy", command=lambda: self.text.event_generate("<<Copy>>"))
        self.text.bind("<Button-3>", self._show_context)

    def _show_context(self, event):
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def set_entries(self, rows: list[dict]):
        """Entries are displayed in reverse chronological order, with newest at top."""
        self._records = list(reversed(rows))
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        for item in self._records:
            kind = categorize(item)
            date = format_log_date(item.get("time", ""))
            prefix = {
                "error": "ОШИБКА" if self.language == "ru" else "ERROR",
                "result": "ИТОГ" if self.language == "ru" else "RESULT",
                "operation": "ЗАПУСК" if self.language == "ru" else "RUN",
                "sync": "СВЕРКА" if self.language == "ru" else "SYNC",
                "info": "СОБЫТИЕ" if self.language == "ru" else "EVENT",
            }[kind]
            color_tag = "accent" if kind == "operation" else kind if kind != "info" else "date"
            self.text.insert("end", prefix, ("entry_header", color_tag))
            self.text.insert("end", "\t", ("entry_header",))
            self.text.insert("end", date + "\n", ("entry_header", "date"))
            self.text.insert("end", str(item.get("message", "")) + "\n",
                             ("entry_message", "message"))
            self.text.insert("end", "\n", ("entry_gap", "sep"))
        if not rows:
            self.text.insert("end", "Здесь пока нет операций." if self.language == "ru" else "No activity yet.", ("entry_message", "date"))
        self.text.configure(state="disabled")
        self.text.yview_moveto(0)
