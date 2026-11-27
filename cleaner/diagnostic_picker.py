"""Fast, styled chat selector for Telegram diagnostics.

Only visible canvas rows are drawn. The same rectangular scrollbar is used in the
journal and settings; no native Listbox or vertical scrollbar is shown.
"""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import hashlib
import math
import tkinter as tk
from PIL import Image, ImageOps, ImageDraw, ImageTk, ImageFont

from .log_view import PillScrollbar

ROW_HEIGHT = 57
AVATAR_SIZE = 34


def visible_picker_rows(offset: int, viewport: int, count: int) -> range:
    if viewport <= 0 or count <= 0:
        return range(0)
    return range(max(0, int(offset // ROW_HEIGHT)),
                 min(count, int(math.ceil((offset + viewport) / ROW_HEIGHT)) + 1))


def _color(ident: str) -> str:
    colors = ("#2C6EBC", "#1D9A91", "#7556B8", "#BB664E", "#3D7589", "#8653A8")
    return colors[hashlib.md5(ident.encode("utf-8")).digest()[0] % len(colors)]


class DiagnosticChatPicker(tk.Frame):
    """Virtualized, keyboard-accessible chat picker with cached Telegram photos."""

    def __init__(self, master, palette: dict, *, language="ru", on_choose=None, avatar_paths=None):
        super().__init__(master, bg=palette["surface"], bd=0, highlightthickness=0)
        self.p = palette
        self.language = language
        self.on_choose = on_choose
        self.rows: list[dict] = []
        self.active_id: str | None = None
        self.avatar_paths = {str(k): str(v) for k, v in (avatar_paths or {}).items()}
        self._images: OrderedDict[str, ImageTk.PhotoImage] = OrderedDict()
        self._fallbacks: OrderedDict[str, ImageTk.PhotoImage] = OrderedDict()
        self._hover = -1
        self._wheel_acc = 0
        self.canvas = tk.Canvas(self, bg=palette["surface"], bd=0,
                                highlightthickness=0, takefocus=True)
        self.scrollbar = PillScrollbar(self, palette, command=self._yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y", padx=(0, 3))
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Button-4>", lambda e: self._scroll_units(-3))
        self.canvas.bind("<Button-5>", lambda e: self._scroll_units(3))
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Double-Button-1>", self._click)
        self.canvas.bind("<Motion>", self._motion)
        self.canvas.bind("<Leave>", self._leave)
        self.canvas.bind("<Up>", lambda e: self._move(-1))
        self.canvas.bind("<Down>", lambda e: self._move(1))
        self.canvas.bind("<Home>", lambda e: self._move_to(0))
        self.canvas.bind("<End>", lambda e: self._move_to(len(self.rows) - 1))
        self.canvas.bind("<Prior>", lambda e: self._scroll_units(-12))
        self.canvas.bind("<Next>", lambda e: self._scroll_units(12))
        self._init_after_id = self.after_idle(self.redraw)

    @property
    def visible_count(self) -> int:
        return len(self.rows)

    def set_rows(self, rows: list[dict], preserve_id=True):
        old_id = self.active_id if preserve_id else None
        self.rows = list(rows)
        self.active_id = old_id if any(str(r["id"]) == old_id for r in self.rows) else None
        self._hover = -1
        self.canvas.configure(scrollregion=(0, 0, 1, len(self.rows) * ROW_HEIGHT))
        self.redraw()

    def set_avatar(self, ident: str, filepath: str):
        self.avatar_paths[str(ident)] = str(filepath)
        self._images.pop(str(ident), None)
        self.redraw()

    def select_id(self, ident: str, *, ensure_visible=True) -> bool:
        ident = str(ident)
        try:
            index = next(i for i, d in enumerate(self.rows) if str(d["id"]) == ident)
        except StopIteration:
            return False
        changed = self.active_id != ident
        self.active_id = ident
        if ensure_visible:
            top = self.canvas.canvasy(0)
            height = max(1, self.canvas.winfo_height())
            if height < 2 * ROW_HEIGHT:
                # Pre-layout selection: align to an exact row boundary, not an
                # arbitrary partial row caused by a 1px initial Tk viewport.
                self.canvas.yview_moveto(index * ROW_HEIGHT / max(1, len(self.rows) * ROW_HEIGHT))
            elif index * ROW_HEIGHT < top:
                self.canvas.yview_moveto(index / max(1, len(self.rows)))
            elif (index + 1) * ROW_HEIGHT > top + height:
                y = max(0, (index + 1) * ROW_HEIGHT - height)
                self.canvas.yview_moveto(y / max(1, len(self.rows) * ROW_HEIGHT))
        self.redraw()
        if changed and self.on_choose:
            self.on_choose(ident)
        return True

    def _move_to(self, i):
        if self.rows:
            self.select_id(str(self.rows[max(0, min(i, len(self.rows)-1))]["id"]))
        return "break"

    def _move(self, direction):
        if not self.rows:
            return "break"
        curr = next((i for i, r in enumerate(self.rows) if str(r["id"]) == self.active_id), 0)
        return self._move_to(curr + direction)

    def _yview(self, *args):
        self.canvas.yview(*args)
        self.redraw()

    def _scroll_units(self, count):
        self.canvas.yview_scroll(int(count), "units")
        self.redraw()
        return "break"

    def _wheel(self, event):
        # Preserve fractional/high-resolution Windows mouse wheel deltas.
        self._wheel_acc += int(event.delta)
        steps = math.trunc(self._wheel_acc / 120)
        self._wheel_acc -= steps * 120
        if steps:
            return self._scroll_units(-3 * steps)
        return "break"

    def _click(self, event):
        self.canvas.focus_set()
        index = int(self.canvas.canvasy(event.y) // ROW_HEIGHT)
        if 0 <= index < len(self.rows):
            self.select_id(str(self.rows[index]["id"]), ensure_visible=False)
        return "break"

    def _motion(self, event):
        index = int(self.canvas.canvasy(event.y) // ROW_HEIGHT)
        if index != self._hover:
            self._hover = index
            self.redraw()

    def _leave(self, event):
        if self._hover != -1:
            self._hover = -1
            self.redraw()

    def _avatar(self, dialog: dict):
        ident = str(dialog["id"])
        cached = self._images.get(ident)
        if cached is not None:
            self._images.move_to_end(ident)
            return cached
        path = self.avatar_paths.get(ident)
        if path and Path(path).is_file():
            try:
                with Image.open(path) as raw:
                    im = ImageOps.fit(raw.convert("RGBA"), (AVATAR_SIZE, AVATAR_SIZE), method=Image.Resampling.LANCZOS)
                scale = 4
                mask = Image.new("L", (AVATAR_SIZE * scale, AVATAR_SIZE * scale), 0)
                ImageDraw.Draw(mask).ellipse((0, 0, AVATAR_SIZE * scale - 1, AVATAR_SIZE * scale - 1), fill=255)
                im.putalpha(mask.resize((AVATAR_SIZE, AVATAR_SIZE), Image.Resampling.LANCZOS))
                photo = ImageTk.PhotoImage(im, master=self.canvas)
                self._images[ident] = photo
                if len(self._images) > 100:
                    self._images.popitem(last=False)
                return photo
            except (OSError, ValueError, tk.TclError):
                pass
        cached = self._fallbacks.get(ident)
        if cached is not None:
            self._fallbacks.move_to_end(ident)
            return cached
        size = AVATAR_SIZE * 4
        im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        draw.ellipse((0, 0, size - 1, size - 1), fill=_color(ident))
        title = str(dialog.get("name") or "?").strip()
        words = title.split()
        initials = (words[0][:1] + (words[1][:1] if len(words) > 1 else "")).upper() if words else "?"
        font = None
        for family in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
            try:
                font = ImageFont.truetype(family, 13 * 4)
                break
            except OSError:
                continue
        if font is None:
            font = ImageFont.load_default()
        bb = draw.textbbox((0, 0), initials, font=font)
        draw.text(((size - bb[2] + bb[0]) / 2 - bb[0], (size - bb[3] + bb[1]) / 2 - bb[1]),
                  initials, font=font, fill="#FFFFFF")
        photo = ImageTk.PhotoImage(im.resize((AVATAR_SIZE, AVATAR_SIZE), Image.Resampling.LANCZOS), master=self.canvas)
        self._fallbacks[ident] = photo
        if len(self._fallbacks) > 100:
            self._fallbacks.popitem(last=False)
        return photo

    def redraw(self):
        if not self.canvas.winfo_exists():
            return
        width = max(1, self.canvas.winfo_width())
        height = max(1, self.canvas.winfo_height())
        self.canvas.configure(scrollregion=(0, 0, width, max(height, len(self.rows) * ROW_HEIGHT)))
        self.canvas.delete("paint")
        offset = max(0, self.canvas.canvasy(0))
        is_dark = self.p["bg"].upper() == "#0C1424"
        for i in visible_picker_rows(offset, height, len(self.rows)):
            item = self.rows[i]
            y = i * ROW_HEIGHT
            ident = str(item["id"])
            selected = ident == self.active_id
            bg = ("#253F62" if is_dark else "#E7F0FF") if selected else (
                "#1A2A44" if is_dark else "#F7F9FC") if i % 2 else self.p["surface"]
            if i == self._hover and not selected:
                bg = "#233752" if is_dark else "#EEF5FF"
            self.canvas.create_rectangle(0, y, width, y + ROW_HEIGHT, fill=bg, outline="", tags="paint")
            if selected:
                self.canvas.create_rectangle(0, y, 3, y + ROW_HEIGHT, fill=self.p["primary"], outline="", tags="paint")
            avatar = self._avatar(item)
            self.canvas.create_image(28, y + ROW_HEIGHT / 2, image=avatar, tags="paint")
            name = str(item.get("name", ""))
            # Let Tk draw text with platform font smoothing; truncate to fit.
            item_id = self.canvas.create_text(56, y + 20, text=name,
                                              fill=self.p["text"], anchor="w",
                                              font=("Segoe UI Semibold", 10), tags="paint")
            limit = max(88, width - 16)
            if self.canvas.bbox(item_id) and self.canvas.bbox(item_id)[2] > limit:
                lo, hi = 0, len(name)
                while lo < hi:
                    m = (lo + hi + 1) // 2
                    self.canvas.itemconfigure(item_id, text=name[:m] + "…")
                    if self.canvas.bbox(item_id)[2] <= limit:
                        lo = m
                    else:
                        hi = m - 1
                self.canvas.itemconfigure(item_id, text=name[:lo] + "…")
            subtitle = ("Группа с темами" if item.get("is_forum") else
                        {"channel": "Канал", "group": "Группа", "private": "Личный чат", "bot": "Бот"}.get(item.get("kind"), "Чат")) if self.language == "ru" else (
                        "Forum group" if item.get("is_forum") else
                        {"channel": "Channel", "group": "Group", "private": "Private chat", "bot": "Bot"}.get(item.get("kind"), "Chat"))
            self.canvas.create_text(56, y + 39, text=subtitle, anchor="w", fill=self.p["muted"],
                                    font=("Segoe UI", 9), tags="paint")
        if not self.rows:
            self.canvas.create_text(width / 2, height / 2,
                                    text="Ничего не найдено" if self.language == "ru" else "No matching chats",
                                    fill=self.p["muted"], font=("Segoe UI", 10), tags="paint")
        self.scrollbar.set(*self.canvas.yview())

    def destroy(self):
        if getattr(self, "_init_after_id", None) is not None:
            try:
                self.after_cancel(self._init_after_id)
            except tk.TclError:
                pass
            self._init_after_id = None
        self._images.clear()
        self._fallbacks.clear()
        super().destroy()
