"""Virtual, single-canvas chat list. At most viewport rows are rendered.

No per-chat Tk widgets: scrolling cost is independent of total dialog count.
"""
from __future__ import annotations

import hashlib
import math
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageOps, ImageTk, ImageFont

ROW_HEIGHT = 52
SCROLL_STEP = 52
CHECK_SIZE = 20
AVATAR_SIZE = 36


def visible_range(offset: float, viewport_height: int, count: int, row_height: int = ROW_HEIGHT) -> range:
    if count <= 0 or viewport_height <= 0:
        return range(0)
    first = max(0, math.floor(offset / row_height))
    last = min(count, math.ceil((offset + viewport_height) / row_height) + 1)
    return range(first, last)


def filtered_dialogs(dialogs: list[dict], settings, search: str, filter_key: str) -> list[dict]:
    query = search.casefold().strip()
    out = []
    for d in sorted(dialogs, key=lambda v: (-v["unread"], v["name"].casefold())):
        ident = str(d["id"])
        if d["kind"] == "private" and not settings.show_private and filter_key != "hidden":
            continue
        if d["kind"] == "bot" and not getattr(settings, "show_bots", False) and filter_key != "hidden":
            continue
        if filter_key == "hidden":
            if ident not in settings.hidden:
                continue
        elif ident in settings.hidden:
            continue
        if query and query not in d["name"].casefold():
            continue
        if filter_key in ("channel", "group", "bot", "private") and d["kind"] != filter_key:
            continue
        if filter_key == "selected" and ident not in settings.selected:
            continue
        if filter_key == "protected" and ident not in settings.protected:
            continue
        if filter_key == "unread" and not d["unread"]:
            continue
        out.append(d)
    return out


def _avatar_color(ident: str) -> str:
    colors = ("#2864A2", "#6F53B4", "#158575", "#AC647A", "#A56D30", "#4776AF")
    return colors[hashlib.md5(ident.encode("utf-8")).digest()[0] % len(colors)]


class VirtualChatList(tk.Frame):
    """Single Canvas with own modern scrollbar and pixel-based windowing."""

    def __init__(self, master, palette: dict, *, language: str = "ru", on_select: Callable,
                 on_protect: Callable, on_visible: Callable | None = None,
                 on_hide: Callable | None = None, on_diagnose: Callable | None = None,
                 on_force_mark: Callable | None = None, on_leave_dialog: Callable | None = None, hidden_ids=None):
        super().__init__(master, bg=palette["surface"], bd=0, highlightthickness=0)
        self.palette = palette
        self.language = language
        self.on_select = on_select
        self.on_protect = on_protect
        self.on_visible = on_visible
        self.on_hide = on_hide
        self.on_diagnose = on_diagnose
        self.on_force_mark = on_force_mark
        self.on_leave_dialog = on_leave_dialog
        self.hidden_ids = set(hidden_ids or ())
        self.rows: list[dict] = []
        self.offset = 0.0
        self._hover = -1
        self._last_view_ids: tuple[str, ...] = ()
        self._last_metrics = None
        self._rendered_count = 0
        self._avatars: dict[str, Path] = {}
        self._images: OrderedDict[str, ImageTk.PhotoImage] = OrderedDict()
        self._fallback_images: OrderedDict[str, ImageTk.PhotoImage] = OrderedDict()
        self._checkbox_images: dict[tuple[bool, bool], ImageTk.PhotoImage] = {}
        self._item_boxes: dict[int, tuple[int, int, int, int]] = {}
        self._mouse_mode = None
        self._drag_origin = 0
        self._drag_offset = 0
        self._wheel_acc = 0
        self._after_render = None
        # Reuse one menu; destroying a tk_popup menu immediately disables its commands.
        self._header_height = 43
        self._text = palette["text"]
        self._muted = palette["muted"]
        self._dark = palette["bg"].lower() in ("#0c1424", "#0f172a")
        self._alt = "#192840" if self._dark else "#F8FAFD"
        self._hover_bg = "#253F62" if self._dark else "#EAF3FF"
        self._header_bg = palette["elevated"] if self._dark else "#F4F7FB"
        self._line = palette["border"]

        self.header = tk.Canvas(self, height=self._header_height, bg=self._header_bg,
                                highlightthickness=0, bd=0)
        self.header.pack(fill="x", side="top")
        body = tk.Frame(self, bg=palette["surface"])
        body.pack(fill="both", expand=True)
        self.scroll = tk.Canvas(body, width=16, bg=palette["surface"],
                                highlightthickness=0, bd=0, cursor="hand2")
        self.scroll.pack(side="right", fill="y", padx=(0, 2))
        self.canvas = tk.Canvas(body, bg=palette["surface"], highlightthickness=0, bd=0,
                                takefocus=True, cursor="arrow")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.context_menu = tk.Menu(self.canvas, tearoff=False)
        self.header.bind("<Configure>", lambda e: self._draw_header())
        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Button-3>", self._on_context)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._scroll_by(-SCROLL_STEP))
        self.canvas.bind("<Button-5>", lambda e: self._scroll_by(SCROLL_STEP))
        self.canvas.bind("<Prior>", lambda e: self._scroll_by(-max(ROW_HEIGHT, self._height() - ROW_HEIGHT)))
        self.canvas.bind("<Next>", lambda e: self._scroll_by(max(ROW_HEIGHT, self._height() - ROW_HEIGHT)))
        self.canvas.bind("<Home>", lambda e: self.set_offset(0))
        self.canvas.bind("<End>", lambda e: self.set_offset(len(self.rows) * ROW_HEIGHT))
        self.scroll.bind("<Button-1>", self._scroll_press)
        self.scroll.bind("<B1-Motion>", self._scroll_drag)
        self.scroll.bind("<MouseWheel>", self._on_wheel)
        self.scroll.bind("<Button-4>", lambda e: self._scroll_by(-SCROLL_STEP))
        self.scroll.bind("<Button-5>", lambda e: self._scroll_by(SCROLL_STEP))
        self.after_idle(self.render)

    def _width(self) -> int:
        return max(1, self.canvas.winfo_width())

    def _height(self) -> int:
        return max(1, self.canvas.winfo_height())

    def _columns(self, width: int):
        # Fixed interaction columns + flexible name column.
        protect_center = 132
        selected_center = 48
        avatar_x = 190
        name_x = 219
        unread_right = width - 22
        kind_center = width - 164
        return selected_center, protect_center, avatar_x, name_x, kind_center, unread_right

    def _draw_header(self):
        w = self.header.winfo_width()
        self.header.delete("all")
        self.header.create_rectangle(0, 0, w, 43, fill=self._header_bg, outline="")
        c0, c1, avatar, name, kind, unread = self._columns(w)
        headers = ((c0, "ВЫБРАТЬ", "center"), (c1, "ЗАЩИТА", "center"),
                   (avatar-4, "КАНАЛ / ЧАТ", "w"), (kind, "ТИП", "center"),
                   (unread, "НЕПРОЧИТАНО", "e")) if self.language == "ru" else (
                   (c0, "SELECT", "center"), (c1, "PROTECT", "center"),
                   (avatar-4, "CHANNEL / CHAT", "w"), (kind, "TYPE", "center"),
                   (unread, "UNREAD", "e"))
        for x, label, anchor in headers:
            self.header.create_text(x, 22, text=label, anchor=anchor,
                                    fill=self._muted, font=("Segoe UI Semibold", 9))

    def set_rows(self, rows: list[dict], *, preserve_offset: bool = True):
        self.rows = list(rows)
        if not preserve_offset:
            self.offset = 0
        self._hover = -1
        self._last_view_ids = ()
        self.set_offset(self.offset, force=True)

    def set_avatar(self, ident: str, path: str):
        if not Path(path).is_file():
            return
        self._avatars[str(ident)] = Path(path)
        self._images.pop(str(ident), None)
        self.render()

    def set_offset(self, value: float, *, force: bool = False):
        limit = max(0, len(self.rows) * ROW_HEIGHT - self._height())
        value = max(0, min(limit, float(value)))
        if not force and abs(value - self.offset) < 0.4:
            return
        self.offset = value
        self.render()

    def _scroll_by(self, pixels):
        self.set_offset(self.offset + pixels)
        return "break"

    def _on_wheel(self, event):
        # Typical wheel click = 120 Windows delta. No widget creation per tick.
        self._wheel_acc += event.delta
        turns = math.trunc(self._wheel_acc / 120)
        self._wheel_acc -= turns * 120
        if turns:
            self._scroll_by(-turns * SCROLL_STEP)
        return "break"

    def _on_resize(self, event):
        self._draw_header()
        self.set_offset(self.offset, force=True)

    def _on_hover(self, event):
        index = int((self.offset + event.y) // ROW_HEIGHT)
        if index != self._hover:
            self._hover = index
            self.render()

    def _on_leave(self, event):
        if self._hover != -1:
            self._hover = -1
            self.render()

    def _hit_column(self, x: float, width: int):
        selected, protected, avatar, name, kind, unread = self._columns(width)
        if abs(x - selected) <= 25:
            return "selected"
        if abs(x - protected) <= 25:
            return "protected"
        return "selected" if x >= avatar - 15 and x < kind - 50 else None

    def _on_click(self, event):
        self.canvas.focus_set()
        idx = int((self.offset + event.y) // ROW_HEIGHT)
        if not (0 <= idx < len(self.rows)):
            return
        ident = str(self.rows[idx]["id"])
        if ident in self.hidden_ids:
            return "break"  # Restore first via right-click; never select a hidden chat.
        key = self._hit_column(event.x, self._width())
        if key == "selected":
            self.on_select(str(self.rows[idx]["id"]))
        elif key == "protected":
            self.on_protect(str(self.rows[idx]["id"]))
        return "break"

    def _on_context(self, event):
        if self.on_hide is None and self.on_leave_dialog is None:
            return "break"
        idx = int((self.offset + event.y) // ROW_HEIGHT)
        if not 0 <= idx < len(self.rows):
            return "break"
        dialog = self.rows[idx]
        ident = str(dialog["id"])
        kind = str(dialog.get("kind", ""))
        is_hidden = ident in self.hidden_ids
        menu = self.context_menu
        menu.delete(0, "end")
        label = ("Вернуть в список" if is_hidden else "Скрыть в FlipZero") if self.language == "ru" else (
            "Show in list" if is_hidden else "Hide in FlipZero")
        if self.on_diagnose is not None:
            menu.add_command(label="Проверить счётчик Telegram" if self.language == "ru" else "Inspect Telegram read state",
                             command=lambda i=ident: self.on_diagnose(i))
        if self.on_force_mark is not None and not is_hidden:
            menu.add_command(label="Принудительно отметить прочитанным" if self.language == "ru" else "Force mark as read",
                             command=lambda i=ident: self.on_force_mark(i))
        if self.on_hide is not None:
            menu.add_separator()
            menu.add_command(label=label, command=lambda i=ident: self.on_hide(i))
        if self.on_leave_dialog is not None and kind in ("channel", "group", "bot", "private"):
            if kind == "channel":
                leave_label = "Покинуть канал" if self.language == "ru" else "Leave channel"
            elif kind == "group":
                leave_label = "Покинуть группу" if self.language == "ru" else "Leave group"
            elif kind == "bot":
                leave_label = "Остановить бота и удалить диалог" if self.language == "ru" else "Stop bot and remove conversation"
            else:
                leave_label = "Удалить переписку у себя" if self.language == "ru" else "Remove conversation for me"
            menu.add_separator()
            menu.add_command(label=leave_label,
                             command=lambda i=ident: self.on_leave_dialog(i))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _avatar_tk(self, ident: str):
        path = self._avatars.get(ident)
        if path is None or not path.is_file():
            return None
        cached = self._images.get(ident)
        if cached is not None:
            self._images.move_to_end(ident)
            return cached
        try:
            # Use a supersampled mask so the circle has no jagged Windows edges.
            with Image.open(path) as image:
                rgb = ImageOps.fit(image.convert("RGB"), (AVATAR_SIZE, AVATAR_SIZE), method=Image.Resampling.LANCZOS)
            scale = 4
            mask = Image.new("L", (AVATAR_SIZE*scale, AVATAR_SIZE*scale), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, AVATAR_SIZE*scale-1, AVATAR_SIZE*scale-1), fill=255)
            rgb.putalpha(mask.resize((AVATAR_SIZE, AVATAR_SIZE), Image.Resampling.LANCZOS))
            photo = ImageTk.PhotoImage(rgb, master=self.canvas)
            self._images[ident] = photo
            if len(self._images) > 160:
                self._images.popitem(last=False)
            return photo
        except (OSError, ValueError, tk.TclError):
            return None

    def _checkbox_icon(self, checked: bool, protective: bool):
        key = (checked, protective)
        if key in self._checkbox_images:
            return self._checkbox_images[key]
        scale = 4
        size = 24
        im = Image.new("RGBA", (size*scale, size*scale), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        accent = "#D7A13E" if protective else self.palette["primary"]
        border = accent if checked else ("#70829C" if self._dark else "#B9C6D6")
        rect = (3*scale, 3*scale, (size-3)*scale, (size-3)*scale)
        draw.rounded_rectangle(rect, radius=5*scale, fill=accent if checked else self.palette["surface"],
                               outline=border, width=2*scale)
        if checked:
            # A drawn tick, not a font glyph: consistent alignment on every Windows DPI.
            points = [(7*scale, 12*scale), (10.6*scale, 15.4*scale), (17.4*scale, 8.8*scale)]
            draw.line(points, fill="#FFFFFF", width=int(2.4*scale), joint="curve")
            for x, y in (points[0], points[-1]):
                draw.ellipse((x-1.2*scale, y-1.2*scale, x+1.2*scale, y+1.2*scale), fill="#FFFFFF")
        im = im.resize((size, size), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(im, master=self.canvas)
        self._checkbox_images[key] = photo
        return photo

    def _checkbox(self, x, y, checked, *, protective=False):
        photo = self._checkbox_icon(bool(checked), bool(protective))
        self.canvas.create_image(round(x), round(y), image=photo, tags="paint")

    def _fallback_avatar_tk(self, dialog):
        ident = str(dialog["id"])
        cached = self._fallback_images.get(ident)
        if cached is not None:
            self._fallback_images.move_to_end(ident)
            return cached
        scale = 4
        size = AVATAR_SIZE*scale
        base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(base)
        draw.ellipse((0, 0, size-1, size-1), fill=_avatar_color(ident))
        name = str(dialog["name"]).strip()
        words = name.split()
        initials = (words[0][:1] + (words[1][:1] if len(words)>1 else "")).upper() if words else "?"
        font = None
        for family in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
            try:
                font = ImageFont.truetype(family, 12*scale)
                break
            except OSError:
                continue
        if font is None:
            font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), initials, font=font)
        text_w, text_h = bbox[2]-bbox[0], bbox[3]-bbox[1]
        draw.text(((size-text_w)/2-bbox[0], (size-text_h)/2-bbox[1]), initials,
                  fill="#FFFFFF", font=font)
        base = base.resize((AVATAR_SIZE, AVATAR_SIZE), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(base, master=self.canvas)
        self._fallback_images[ident] = photo
        if len(self._fallback_images) > 160:
            self._fallback_images.popitem(last=False)
        return photo

    def _draw_avatar(self, x, y, dialog):
        im = self._avatar_tk(str(dialog["id"])) or self._fallback_avatar_tk(dialog)
        self.canvas.create_image(round(x), round(y), image=im, tags="paint")

    def _draw_row(self, index, w):
        dialog = self.rows[index]
        y = index * ROW_HEIGHT - self.offset
        mid = y + ROW_HEIGHT/2
        bg = self._hover_bg if index == self._hover else (self.palette["surface"] if index % 2 == 0 else self._alt)
        self.canvas.create_rectangle(0, y, w, y+ROW_HEIGHT, fill=bg, outline="", tags="paint")
        self.canvas.create_line(12, y+ROW_HEIGHT-1, w-12, y+ROW_HEIGHT-1,
                                fill=self._line if self._dark else "#EEF2F7", tags="paint")
        selected, protected, avatar, name, kind, unread = self._columns(w)
        self._checkbox(selected, mid, str(dialog["id"]) in self._selected)
        self._checkbox(protected, mid, str(dialog["id"]) in self._protected, protective=True)
        self._draw_avatar(avatar, mid, dialog)
        available = max(40, kind-68-name)
        # Tk truncation to pixel width without expensive per-row widget layout.
        display = dialog["name"]
        # Cheap initial truncation (real pixel accurate clipping via canvas bbox below).
        status = dialog.get("last_status") or ("forum" if dialog.get("is_forum") else None)
        status_y = mid - 8 if status else mid
        item = self.canvas.create_text(name, status_y, text=display, fill=self._text,
                                       anchor="w", font=("Segoe UI Semibold", 10), tags="paint")
        if self.canvas.bbox(item) and self.canvas.bbox(item)[2] > name+available:
            lo, hi = 0, len(display)
            while lo < hi:
                guess = (lo+hi+1)//2
                self.canvas.itemconfigure(item, text=display[:guess]+"…")
                if self.canvas.bbox(item)[2] <= name+available:
                    lo = guess
                else:
                    hi = guess-1
            self.canvas.itemconfigure(item, text=display[:lo]+"…")
        if status:
            statuses = {
                "forum": ("Группа с темами · отдельные счётчики", "Forum group · separate topic counters"),
                "verified": ("Подтверждено Telegram", "Verified by Telegram"),
                "already_read": ("На момент проверки: 0", "At last check: 0"),
                "hidden": ("Скрыт локально, ПКМ - вернуть", "Hidden locally, right-click to restore"),
                "inactive": ("Не активен в Telegram", "Inactive in Telegram"),
                "missing": ("Не найден в списке Telegram", "Missing from Telegram list"),
                "missing_after": ("Не найден при проверке", "Missing during verification"),
                "failed": ("Ошибка запроса · подробности в журнале", "Request failed · see activity log"),
                "pending": ("Не обработан · подробности в журнале", "Not processed · see activity log"),
                "unverified": ("Отправлено · проверить не удалось", "Sent · verification unavailable"),
                "still_unread": ("Остались непрочитанные", "Still unread"),
                "new_unread": ("Новые непрочитанные · требуется обработка", "New unread · needs processing"),
            }
            label = statuses.get(status)
            if label:
                caption = label[0] if self.language == "ru" else label[1]
                color = ("#B45353" if status in {"failed", "missing", "missing_after", "still_unread", "new_unread"}
                         else self._muted if status in {"already_read", "pending", "unverified"}
                         else "#208A67")
                self.canvas.create_text(name, mid+11, text=caption, anchor="w",
                                        fill=color, font=("Segoe UI", 8), tags="paint")
        ctext = {"channel": "Канал" if self.language=="ru" else "Channel",
                 "group": "Группа" if self.language=="ru" else "Group",
                 "private": "Личное" if self.language=="ru" else "Private",
                 "bot": "Бот" if self.language=="ru" else "Bot"}.get(dialog["kind"], dialog["kind"])
        color, pale = {"channel": ("#306DBD", "#E7F0FF"), "group": ("#38834C", "#E7F6EA"),
                       "private": ("#8B5CC6", "#EFE8FA"),
                       "bot": ("#117C87", "#E0F6F6")}.get(dialog["kind"], ("#56677E", "#EDF0F5"))
        if self._dark:
            pale, color = ("#2A3D58", "#A7CBFF")
        x0, x1 = kind-43, kind+43
        self.canvas.create_rectangle(x0, mid-13, x1, mid+13, fill=pale, outline="", tags="paint")
        self.canvas.create_text(kind, mid, text=ctext, fill=color, font=("Segoe UI Semibold", 9), tags="paint")
        self.canvas.create_text(unread, mid, text=f'{dialog["unread"]:,}'.replace(",", " "),
                                anchor="e", fill=self._text if dialog["unread"] else self._muted,
                                font=("Segoe UI Semibold", 10), tags="paint")

    def render(self):
        if not self.canvas.winfo_exists():
            return
        w = self._width()
        h = self._height()
        limit = max(0, len(self.rows)*ROW_HEIGHT - h)
        self.offset = min(self.offset, limit)
        self.canvas.delete("paint")
        # Background is owned by the Canvas (not thousands of Tk frames).
        r = visible_range(self.offset, h, len(self.rows))
        self._rendered_count = len(r)
        for i in r:
            self._draw_row(i, w)
        if not self.rows:
            self.canvas.create_text(w/2, h/2, text="Нет чатов" if self.language=="ru" else "No chats",
                                    fill=self._muted, font=("Segoe UI", 11), tags="paint")
        self._paint_scrollbar()
        visible_ids = tuple(str(self.rows[i]["id"]) for i in r)
        if visible_ids != self._last_view_ids:
            self._last_view_ids = visible_ids
            if self.on_visible:
                self.on_visible(visible_ids)

    @property
    def rendered_rows(self):
        return self._rendered_count

    def set_selected(self, selected, protected):
        self._selected = set(selected)
        self._protected = set(protected)
        self.render()

    def _thumb_geometry(self):
        """Same 6px gutters and rectangular thumb proportions as the shared scrollbar."""
        height = max(1, self.scroll.winfo_height())
        track = max(1, height - 12)
        content = len(self.rows) * ROW_HEIGHT
        if content <= self._height():
            return 6, track, False
        fraction = min(1.0, self._height() / max(1, content))
        thumb_h = min(track, max(44, track * fraction))
        travel = max(0, track - thumb_h)
        top = 6 + self.offset / max(1, content - self._height()) * travel
        return top, thumb_h, True

    def _paint_scrollbar(self):
        self.scroll.delete("all")
        top, thumb_h, active = self._thumb_geometry()
        if not active:
            return
        height = max(1, self.scroll.winfo_height())
        self.scroll.create_rectangle(5, 6, 12, height - 6,
                                     fill=self.palette["elevated"], outline="")
        c = "#849BB9" if self._dark else "#A7B8CE"
        # Identical sharp-edged thumb to journal, diagnostics and settings.
        self.scroll.create_rectangle(4, top, 13, top + thumb_h, fill=c, outline="")

    def _scroll_press(self, event):
        top, thumb_h, active = self._thumb_geometry()
        if not active:
            return
        if top <= event.y <= top + thumb_h:
            self._mouse_mode = "drag"
            self._drag_origin = event.y
            self._drag_offset = self.offset
        else:
            center = event.y - 6 - thumb_h / 2
            content = len(self.rows) * ROW_HEIGHT
            travel = max(1, self.scroll.winfo_height() - 12 - thumb_h)
            self.set_offset(center / travel * max(0, content - self._height()))

    def _scroll_drag(self, event):
        if self._mouse_mode != "drag":
            return
        _, thumb_h, active = self._thumb_geometry()
        travel = max(1, self.scroll.winfo_height() - 12 - thumb_h)
        max_offset = max(0, len(self.rows) * ROW_HEIGHT - self._height())
        self.set_offset(self._drag_offset + (event.y - self._drag_origin) * max_offset / travel)

    def destroy(self):
        self._images.clear()
        self._fallback_images.clear()
        self._checkbox_images.clear()
        super().destroy()
