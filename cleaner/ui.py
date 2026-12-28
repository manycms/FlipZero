"""FlipZero v1.1 native Windows desktop UI. Tk main thread; MTProto in worker."""
from __future__ import annotations

import os
import queue
import threading
import re
import sys
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .config import INTERVALS, SettingsStore, migrate_legacy
from .credential_input import paste_text, sanitize_credential
from .clipboard import read_clipboard_text, shortcut_action
from .history import HistoryStore
from .run_state import LastPassStore, pass_completed
from .telemetry import PulseTelemetry
from .security import SecretStore
from .service import TelegramWorker
from .smart_connect_ui import ConnectionDialog
from .smart_connect import ConnectionStore
from .windows import set_startup, startup_enabled
from .chat_list import VirtualChatList, filtered_dialogs
from .log_view import JournalPanel
from .exports import export_filename
from .tray import TrayController
from .log_view import PillScrollbar
from .progress_view import FlatProgressBar
from .toggle import SettingSwitch
from .diagnostics_view import DiagnosticsWindow
from .forum_topics import topic_outcome_labels
from .update_client import check_for_update, download_package, start_install, UpdateError, can_install
from .update_ui import update_dialog
from .version import APP_VERSION
from .config import data_dir

PALETTES = {
    "light": dict(bg="#F4F7FC", surface="#FFFFFF", elevated="#F0F4FA", border="#E1E8F1",
                  text="#17243B", muted="#687891", primary="#2F80ED", cyan="#22C7F0",
                  green="#18A66A", nav="#101E36", navtext="#A9BAD3", hero="#185DCA",
                  row="#EDF5FF"),
    "dark": dict(bg="#0C1424", surface="#152239", elevated="#1E3049", border="#2B3C55",
                 text="#ECF3FF", muted="#A1B4D0", primary="#60A5FA", cyan="#22C7F0",
                 green="#35D79B", nav="#091222", navtext="#99ABC5", hero="#174DA5",
                 row="#24476D"),
}


def resource_file(name: str) -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return root / "assets" / name


def human_number(value: int) -> str:
    return f"{value:,}".replace(",", " ")


class CleanerUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"FlipZero {APP_VERSION}")
        self.root.geometry("1180x790")
        self.root.minsize(970, 650)
        self.migrated = migrate_legacy()
        self.settings_store = SettingsStore()
        self.settings = self.settings_store.load()
        self.pulse = PulseTelemetry(enabled=self.settings.analytics_enabled)
        self.pulse.send("launch")
        self.pulse.heartbeat_if_due()
        self.secret_store = SecretStore()
        self.history = HistoryStore()
        self.last_pass_store = LastPassStore()
        self.last_pass = self.last_pass_store.load()
        try:
            self.history.cleanup(self.settings.log_retention_days)
        except OSError:
            pass  # Journal remains untouched if maintenance cannot write.
        self._next_history_cleanup = time.monotonic() + 24 * 3600
        self.update_events = queue.Queue()
        self._update_checking = False
        self._update_downloading = False
        self._update_manifest = None
        self.update_status_var = tk.StringVar(value=self.t("Обновления не проверялись", "Updates not checked"))
        self.tray_events = queue.Queue()
        self.tray = TrayController(self.tray_events)
        self._tray_hidden = False
        self._tray_ready = False
        self._tray_connection_state = 'disconnected'
        self._tray_connection_detail = ''
        self._next_tray_health = time.monotonic() + 90
        self.events = queue.Queue()
        self.worker = TelegramWorker(self.events, self.secret_store)
        self.dialogs: list[dict] = []
        self._dialog_sync_state = "idle"
        self._dialog_retry_at = None
        self.last_chat_results: dict[str, str] = {}
        self.last_topic_results: dict[str, dict[int, str]] = {}
        self.diagnostics_window = None
        # Targeted, read-only server refresh independent of auto-mark interval.
        self._next_unread_refresh = time.monotonic() + 65
        self._unread_refresh_busy = False
        self._unread_refresh_generation = 0
        self._telegram_cooldown_until = 0.0
        self.unread_sync_var = tk.StringVar(value=self.t(
            "Счётчики обновятся при проверке Telegram", "Counts will refresh from Telegram"))
        self.visible_ids: list[str] = []
        self.avatar_paths: dict[str, str] = {}
        self.avatar_requested: set[str] = set()
        self.avatar_pending_timer = None
        self.avatar_batch_busy = False
        self.authorized = False
        self.busy = ""
        self._connection_retry_pending = False
        self._connection_stop = None
        self.auto_deadline: float | None = None
        self.account_name = ""
        self.login_stage = 0
        self.qr_dialog = None
        self.qr_image = None
        self.code_delivery_text = ""
        self.page = "dashboard"
        self._closed = False
        self.last_run = None
        self.last_result = None
        for item in reversed(self.history.read(limit=80)):
            if item["message"].startswith(("Результат:", "Result:")):
                self.last_result = item["message"]
                break
        self.status_var = tk.StringVar(value=self.t("Подключите Telegram для начала работы", "Connect Telegram to get started"))
        self.api_id_var, self.api_hash_var = tk.StringVar(), tk.StringVar()
        self.phone_var, self.code_var, self.password_var = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._populate_chats())
        self.filter_var = tk.StringVar(value="all")
        self.auto_var = tk.BooleanVar(value=self.settings.auto_enabled)
        self.interval_var = tk.StringVar(value=str(self.settings.interval_minutes))
        self.interval_var.trace_add("write", lambda *_: self._interval_changed())
        self.private_var = tk.BooleanVar(value=self.settings.show_private)
        self.bots_var = tk.BooleanVar(value=self.settings.show_bots)
        self.startup_var = tk.BooleanVar(value=startup_enabled())
        self._render()
        # Publish the notification-area icon immediately, not only on first hide.
        # This is best-effort: if Windows/system tray is unavailable, keep UI open.
        self._ensure_tray()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Unmap>", self._on_window_unmap, add="+")
        self.root.bind("<FocusIn>", self._on_window_focus, add="+")
        self.root.after(100, self._poll)
        self.root.after(400, self._autoconnect)
        self.root.after(7000, self._check_updates_automatically)
        if self.migrated:
            self._log(self.t("Данные предыдущей версии скопированы в FlipZero.",
                             "Previous version settings copied to FlipZero."))

    def t(self, ru: str, en: str) -> str:
        return ru if self.settings.language == "ru" else en

    def _style(self):
        self.p = PALETTES[self.settings.theme]
        p = self.p
        self.root.configure(bg=p["bg"])
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background=p["bg"], foreground=p["text"])
        style.configure("TFrame", background=p["bg"])
        style.configure("TLabel", background=p["bg"], foreground=p["text"])
        style.configure("TEntry", fieldbackground=p["surface"], foreground=p["text"],
                        insertcolor=p["text"], bordercolor=p["border"], padding=8,
                        focuscolor=p["surface"], relief="flat", borderwidth=0)
        style.map("TEntry", bordercolor=[("focus", p["border"]), ("active", p["border"])],
                  lightcolor=[("focus", p["border"]), ("active", p["border"])],
                  darkcolor=[("focus", p["border"]), ("active", p["border"])])
        style.configure("TCombobox", fieldbackground=p["surface"], foreground=p["text"],
                        arrowcolor=p["text"], bordercolor=p["border"], padding=6)
        style.map("TCombobox", fieldbackground=[("readonly", p["surface"])],
                  foreground=[("readonly", p["text"])],
                  bordercolor=[("focus", p["border"]), ("active", p["border"])],
                  lightcolor=[("focus", p["border"]), ("active", p["border"])],
                  darkcolor=[("focus", p["border"]), ("active", p["border"])])
        style.configure("Treeview", font=("Segoe UI", 10), rowheight=39,
                        background=p["surface"], fieldbackground=p["surface"],
                        foreground=p["text"], borderwidth=0)
        style.map("Treeview", background=[("selected", p["row"])],
                  foreground=[("selected", p["text"])])
        style.configure("Treeview.Heading", font=("Segoe UI Semibold", 9), padding=(10, 12),
                        background=p["elevated"], foreground=p["muted"], relief="flat")
        style.map("Treeview.Heading", background=[("active", p["elevated"])])
        style.configure("TProgressbar", background=p["primary"], troughcolor=p["elevated"],
                        borderwidth=0)
        style.layout("Slim.Vertical.TScrollbar",
                     [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                         ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})
                     ]})])
        style.configure("Slim.Vertical.TScrollbar", troughcolor=p["elevated"], background=p["border"],
                        bordercolor=p["elevated"], lightcolor=p["border"], darkcolor=p["border"],
                        arrowsize=0, width=12, relief="flat")
        style.map("Slim.Vertical.TScrollbar", background=[("active", p["muted"]), ("pressed", p["text"])])

    def _label(self, parent, text="", *, size=10, bold=False, color=None, bg=None, **kw):
        return tk.Label(parent, text=text, bg=bg or self.p["surface"],
                        fg=color or self.p["text"],
                        font=("Segoe UI Semibold" if bold else "Segoe UI", size),
                        anchor="w", justify="left", **kw)

    def _btn(self, parent, text, action, *, primary=False, color=None, fg=None,
             padx=17, pady=10, state="normal"):
        base = color or (self.p["primary"] if primary else self.p["elevated"])
        button = tk.Button(parent, text=text, command=action, bg=base,
                           fg=fg or ("#FFFFFF" if primary else self.p["text"]),
                           activebackground=base, activeforeground=fg or ("#FFFFFF" if primary else self.p["text"]),
                           font=("Segoe UI Semibold", 10), bd=0, relief="flat",
                           padx=padx, pady=pady, cursor="hand2", state=state, highlightthickness=0,
                           disabledforeground="#E8F2FF" if primary else self.p["muted"])
        return button

    def _info_button(self, parent, title, message):
        return tk.Button(parent, text="i", command=lambda: messagebox.showinfo(title, message),
                         bg=self.p["elevated"], fg=self.p["primary"], activebackground=self.p["elevated"],
                         activeforeground=self.p["primary"], font=("Segoe UI Semibold", 9),
                         width=2, bd=0, relief="flat", cursor="hand2", highlightthickness=0, padx=0, pady=2)

    def _entry_shell(self, parent, *, label=None, icon=None, variable=None, width=None, secret=False):
        shell = tk.Frame(parent, bg=self.p["surface"], highlightthickness=1, highlightbackground=self.p["border"], bd=0)
        inner = tk.Frame(shell, bg=self.p["surface"])
        inner.pack(fill="x", padx=12, pady=8)
        if icon:
            tk.Label(inner, text=icon, bg=self.p["surface"], fg=self.p["muted"], font=("Segoe UI Symbol", 11)).pack(side="left", padx=(0, 8))
        entry = self._flat_entry(inner, textvariable=variable, secret=secret, width=width)
        entry.pack(side="left", fill="x", expand=True)
        if label:
            shell.label_text = label
        return shell, entry

    def _flat_entry(self, parent, *, textvariable, secret=False, width=None):
        """No focus outline, so input appearance never changes on click."""
        kw = dict(textvariable=textvariable, bg=self.p["surface"], fg=self.p["text"],
                  insertbackground=self.p["text"], selectbackground=self.p["row"],
                  selectforeground=self.p["text"], font=("Segoe UI", 11),
                  bd=0, relief="flat", highlightthickness=0, takefocus=True)
        if secret:
            kw["show"] = "\u25cf"
        if width is not None:
            kw["width"] = width
        entry = tk.Entry(parent, **kw)
        self._register_input_shortcuts(entry)
        return entry

    def _register_input_shortcuts(self, entry):
        """Handle keyboard shortcuts using Windows VK, including Russian layout."""
        if getattr(entry, "_flipzero_keyboard_ready", False):
            return
        entry.bind("<KeyPress>", self._keyboard_shortcut, add="+")
        entry._flipzero_keyboard_ready = True

    def _keyboard_shortcut(self, event):
        action = shortcut_action(event.keysym, event.keycode, event.state, sys.platform)
        if action == "paste":
            self._paste_to_entry(event.widget)
            return "break"  # Stop Tcl's default Ctrl+V (no duplicate paste).
        if action == "select_all":
            event.widget.select_range(0, tk.END)
            event.widget.icursor(tk.END)
            return "break"
        if action in ("cut", "copy"):
            event.widget.event_generate("<<Cut>>" if action == "cut" else "<<Copy>>")
            return "break"
        return None

    def _paste_to_entry(self, entry, *, replace_all=False):
        """Paste using the native Windows Unicode clipboard, then Tk as fallback."""
        try:
            content = read_clipboard_text(entry)
        except (tk.TclError, RuntimeError, ValueError):
            self._set_status(self.t("Буфер обмена пуст или не содержит текст.",
                                    "The clipboard is empty or has no text."))
            entry.focus_set()
            return
        content = sanitize_credential(content) if isinstance(content, str) else ""
        if not content:
            self._set_status(self.t("Буфер обмена пуст или не содержит текст.",
                                    "The clipboard is empty or has no text."))
            entry.focus_set()
            return
        paste_text(entry, content, replace_all=replace_all)
        entry.focus_set()

    def _credential_field(self, parent, variable: tk.StringVar, *, secret=False):
        """Borderless on focus, with an always-identical subtle field outline."""
        row = tk.Frame(parent, bg=self.p["surface"])
        outline = tk.Frame(row, bg=self.p["border"], bd=0, highlightthickness=0)
        outline.pack(side="left", expand=True, fill="x")
        entry = self._flat_entry(outline, textvariable=variable, secret=secret)
        entry.pack(fill="x", padx=1, pady=1, ipady=8)

        self._btn(row, self.t("Вставить", "Paste"),
                  lambda: self._paste_to_entry(entry, replace_all=True),
                  padx=10, pady=8).pack(side="left", padx=(7, 0))
        if secret:
            def toggle_visibility():
                hidden = bool(entry.cget("show"))
                entry.configure(show="" if hidden else "\u25cf")
                visibility.configure(text=self.t("Скрыть", "Hide") if hidden
                                     else self.t("Показать", "Show"))
                entry.focus_set()
            visibility = self._btn(row, self.t("Показать", "Show"), toggle_visibility,
                                   padx=8, pady=8)
            visibility.pack(side="left", padx=(7, 0))

        menu = tk.Menu(entry, tearoff=0)
        menu.add_command(label=self.t("Вырезать", "Cut"),
                         command=lambda: entry.event_generate("<<Cut>>"))
        menu.add_command(label=self.t("Копировать", "Copy"),
                         command=lambda: entry.event_generate("<<Copy>>"))
        menu.add_command(label=self.t("Вставить", "Paste"),
                         command=lambda: self._paste_to_entry(entry))
        menu.add_separator()
        menu.add_command(label=self.t("Выделить всё", "Select all"),
                         command=lambda: (entry.select_range(0, tk.END), entry.focus_set()))

        def show_context(event):
            entry.focus_set()
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return "break"

        entry.bind("<Button-3>", show_context)
        entry._flipzero_context_menu = menu
        return row, entry

    def _card(self, parent, *, bg=None, pad=20, borderless=False, **kw):
        frame = tk.Frame(parent, bg=bg or self.p["surface"], bd=0, highlightthickness=0, **kw)
        return frame

    def _render(self):
        if getattr(self, "avatar_pending_timer", None) is not None:
            try:
                self.root.after_cancel(self.avatar_pending_timer)
            except tk.TclError:
                pass
            self.avatar_pending_timer = None
        self._style()
        panel = getattr(self, "connection_dialog", None)
        keep = panel.window if panel is not None and not panel.closed else None
        for widget in self.root.winfo_children():
            if widget is not keep:
                widget.destroy()
        self.nav_buttons = {}
        self.pages = {}
        self.root.title(f"FlipZero {APP_VERSION}")
        try:
            self.root.iconbitmap(str(resource_file("FlipZero.ico")))
        except (OSError, tk.TclError):
            pass
        shell = tk.Frame(self.root, bg=self.p["bg"])
        shell.pack(fill="both", expand=True)
        self.sidebar = tk.Frame(shell, bg=self.p["nav"], width=232)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        self._sidebar()
        right = tk.Frame(shell, bg=self.p["bg"])
        right.pack(side="left", fill="both", expand=True)
        header = tk.Frame(right, bg=self.p["surface"], height=54 if self.authorized else 70,
                          highlightbackground=self.p["border"], highlightthickness=0)
        header.pack(fill="x")
        header.pack_propagate(False)
        self.header_title = self._label(header, "", size=13, bold=True)
        if not self.authorized:
            self.header_title.pack(side="left", padx=(27, 12), pady=18)
        self.account_label = self._label(header, "", size=10, color=self.p["muted"])
        self.account_label.pack(side="right", padx=27)
        tk.Frame(right, bg=self.p["border"], height=1).pack(fill="x")
        if not self.authorized:
            # Compact language switch in the header; after sign-in it lives in Settings.
            lang = tk.Frame(header, bg=self.p["surface"])
            lang.pack(side="right", padx=(0, 14))
            for code, label in (("ru", "RU"), ("en", "EN")):
                current = self.settings.language == code
                self._btn(lang, label, lambda selected=code: self._change_language(selected),
                          color=self.p["primary"] if current else self.p["elevated"],
                          fg="#FFFFFF" if current else self.p["muted"],
                          padx=9, pady=5).pack(side="left", padx=2)
        self._refresh_account_label()
        # A single application-level footer. Its geometry and fields do not
        # change when switching between pages or authentication screens.
        self._build_footer(right)
        self.body = tk.Frame(right, bg=self.p["bg"])
        self.body.pack(fill="both", expand=True, padx=27, pady=(14, 12))
        if self.authorized:
            self._build_dashboard()
            self._build_chats()
            self._build_automation()
            self._build_logs()
            self._build_settings()
            self._show_page(self.page)
            self._update_counters()
        else:
            self._build_welcome()
            self._show_page("welcome")

    def _last_pass_label(self, *, compact=False):
        state = getattr(self, "last_pass", None)
        if state is None:
            return self.t("Ещё не выполнялось", "Not run yet")
        return state.label(self.settings.language, compact=compact)

    def _update_last_pass_labels(self):
        for name in ("footer_last_var", "dashboard_last_pass_var", "auto_last_pass_var"):
            variable = getattr(self, name, None)
            if variable is None:
                continue
            if name == "footer_last_var":
                variable.set(self.t("Последний проход: ", "Last pass: ") + self._last_pass_label(compact=True))
            else:
                variable.set(self.t("Последнее пролистывание: ", "Last mark-read pass: ") +
                             self._last_pass_label())

    def _build_footer(self, parent):
        """Shared, fixed-height two-row footer for every application page."""
        footer = tk.Frame(parent, bg=self.p["surface"], height=59)
        footer.pack(side="bottom", fill="x")
        footer.pack_propagate(False)
        tk.Frame(footer, bg=self.p["border"], height=1).pack(fill="x")
        status = tk.Frame(footer, bg=self.p["surface"])
        status.pack(fill="x", padx=24, pady=(5, 0))
        self.footer_status_label = self._label(
            status, "", textvariable=self.status_var, size=9,
            color=self.p["muted"], bg=self.p["surface"])
        self.footer_status_label.pack(fill="x")
        details = tk.Frame(footer, bg=self.p["surface"])
        details.pack(fill="x", padx=24, pady=(3, 6))
        self.footer_connection_var = tk.StringVar(master=self.root, value=self.t(
            "Telegram: подключён" if self.authorized else "Telegram: не подключён",
            "Telegram: connected" if self.authorized else "Telegram: disconnected"))
        self.footer_last_var = tk.StringVar(master=self.root)
        self.footer_connection_label = self._label(details, "", textvariable=self.footer_connection_var, size=9,
                    color=self.p["green"] if self.authorized else self.p["muted"],
                    bg=self.p["surface"])
        self.footer_connection_label.pack(side="left")
        self._update_dialog_sync_footer()
        self._label(details, "FlipZero  /  v" + APP_VERSION, size=9,
                    color=self.p["muted"], bg=self.p["surface"]).pack(side="right")
        self._label(details, "", textvariable=self.footer_last_var, size=9,
                    color=self.p["muted"], bg=self.p["surface"]).pack(side="right", padx=(0, 20))
        self._update_last_pass_labels()

    def _record_last_pass(self, *, issues: bool, mode: str | None = None):
        """Record only a real completed mark-read pass, never a list refresh."""
        store = getattr(self, "last_pass_store", None)
        if store is None:
            return
        try:
            state = store.record(mode=mode or getattr(self, "last_mode", "manual"), issues=issues)
        except (OSError, ValueError) as exc:
            self._log(self.t("Не удалось сохранить время пролистывания: ",
                             "Could not save last pass time: ") + str(exc), mode="error")
            return
        self.last_pass = state
        self._update_last_pass_labels()
        pulse = getattr(self, "pulse", None)
        if pulse is not None:
            pulse.send("pass", mode=state.mode, issues=state.issues)

    def _sidebar(self):
        brand = tk.Frame(self.sidebar, bg=self.p["nav"])
        brand.pack(fill="x", padx=19, pady=(26, 24))
        try:
            self.brand_icon = tk.PhotoImage(file=str(resource_file("FlipZero-64.png")))
            tk.Label(brand, image=self.brand_icon, bg=self.p["nav"]).pack(side="left")
        except tk.TclError:
            self._label(brand, "0", bg=self.p["nav"], color="#22C7F0", size=28, bold=True).pack(side="left")
        words = tk.Frame(brand, bg=self.p["nav"])
        words.pack(side="left", padx=(10, 0))
        self._label(words, "FlipZero", bg=self.p["nav"], color="#FFFFFF", size=18, bold=True).pack(anchor="w")
        self._label(words, "FLIP TO ZERO.", bg=self.p["nav"], color="#87BDFC", size=8).pack(anchor="w", pady=(1, 0))
        self._label(self.sidebar, self.t("РАБОЧАЯ ОБЛАСТЬ", "WORKSPACE"),
                    bg=self.p["nav"], color="#728BAF", size=8, bold=True).pack(anchor="w", padx=25, pady=(5, 9))
        items = [
            ("dashboard", self.t("Обзор", "Dashboard")),
            ("chats", self.t("Каналы и чаты", "Chats & channels")),
            ("automation", self.t("Автоматизация", "Automation")),
            ("logs", self.t("Журнал", "Activity log")),
            ("settings", self.t("Настройки", "Settings")),
        ]
        if not self.authorized:
            items = [("welcome", self.t("Подключение", "Connect Telegram"))]
        for i, (key, label) in enumerate(items, 1):
            button = tk.Button(self.sidebar, text=f"{i:02d}    {label}", command=lambda k=key: self._show_page(k),
                               bg=self.p["nav"], fg=self.p["navtext"], activebackground="#1B3558",
                               activeforeground="#FFFFFF", bd=0, anchor="w", padx=23, pady=13,
                               font=("Segoe UI", 10), cursor="hand2", relief="flat", highlightthickness=0)
            button.pack(fill="x", padx=11, pady=2)
            self.nav_buttons[key] = button
        spacer = tk.Frame(self.sidebar, bg=self.p["nav"])
        spacer.pack(fill="both", expand=True)
        tk.Frame(self.sidebar, height=1, bg="#283B56").pack(fill="x", padx=22, pady=(0, 14))
        self._label(self.sidebar, self.t("Локально для Windows", "Local for Windows"),
                    bg=self.p["nav"], color="#98ABC8", size=9).pack(anchor="w", padx=24)
        self._label(self.sidebar, self.t("Только выбранные диалоги", "Selected chats only"),
                    bg=self.p["nav"], color="#728BAF", size=9).pack(anchor="w", padx=24, pady=(5, 24))

    def _on_window_focus(self, event):
        if (event.widget is self.root and self.authorized and
                not self._unread_refresh_busy and not self.busy):
            # Focus changes frequently on Windows. Never shorten a pending
            # refresh deadline, otherwise clicking the window can spam Telegram.
            if time.monotonic() >= self._next_unread_refresh:
                self._next_unread_refresh = time.monotonic() + 2

    def _begin_unread_refresh(self):
        if (not self.authorized or self.busy or self._unread_refresh_busy
                or getattr(self, "_dialog_sync_state", "ready") != "ready"):
            return
        if time.monotonic() < getattr(self, "_telegram_cooldown_until", 0):
            self._next_unread_refresh = getattr(self, "_telegram_cooldown_until", 0) + 10
            return
        # An automatic pass already refreshes selected counters; do not run
        # another 150-peer poll in between scheduled passes.
        if self.settings.auto_enabled:
            self._next_unread_refresh = time.monotonic() + max(300, self.settings.interval_minutes * 60)
            return
        if getattr(self, "_tray_hidden", False):
            return
        if self.page not in ("dashboard", "chats"):
            return
        selected = set(self._allowed())
        if self.page == "chats" and hasattr(self, "chat_table"):
            selected.update(self.chat_table._last_view_ids)
        ids = list(selected)
        if not ids:
            self._next_unread_refresh = time.monotonic() + 300
            return
        self._unread_refresh_busy = True
        self._unread_refresh_generation += 1
        self._next_unread_refresh = time.monotonic() + 300
        self.worker.request_unread_counts(ids, self._unread_refresh_generation)

    def _apply_unread_counts(self, updates):
        if not updates:
            return
        by_id = {str(d["id"]): d for d in self.dialogs}
        changed = 0
        for ident, info in updates.items():
            dialog = by_id.get(str(ident))
            if dialog is None:
                continue
            new = max(0, int(info.get("unread", dialog["unread"])))
            mark = bool(info.get("unread_mark", False))
            if new != int(dialog["unread"]) or mark != dialog.get("unread_mark", False):
                changed += 1
            dialog["unread"] = new
            dialog["unread_mark"] = mark
        self.unread_sync_var.set(self.t(
            "Сверено с Telegram: ", "Telegram checked: ") +
            datetime.now().strftime("%H:%M:%S") +
            self.t(f" · обновлено {len(updates)} чатов", f" · {len(updates)} chats"))
        if changed:
            self._populate_chats()
        else:
            self._update_counters()

    def _show_page(self, key):
        if key not in self.pages:
            return
        for frame in self.pages.values():
            frame.pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        self.page = key
        titles = {"welcome": self.t("Подключение аккаунта", "Account connection"),
                  "dashboard": self.t("Главная", "Dashboard"),
                  "chats": self.t("Каналы и чаты", "Channels and chats"),
                  "automation": self.t("Автоматизация", "Automation"),
                  "logs": self.t("Журнал действий", "Activity log"),
                  "settings": self.t("Настройки", "Settings")}
        if not self.authorized:
            self.header_title.configure(text=titles[key])
        for name, btn in self.nav_buttons.items():
            selected = name == key
            btn.configure(bg="#1D4B87" if selected else self.p["nav"],
                          fg="#FFFFFF" if selected else self.p["navtext"],
                          font=("Segoe UI Semibold" if selected else "Segoe UI", 10))
        if key == "dashboard":
            self._update_counters()
        if key == "chats" and hasattr(self, "chat_table") and self.chat_table.winfo_exists():
            self.chat_table.render()
            self._on_visible_avatar_ids(self.chat_table._last_view_ids)
        if key == "logs":
            self._show_log_entries()

    def _refresh_account_label(self):
        if hasattr(self, "account_label"):
            value = (self.t("Подключено", "Connected") + ": " + self.account_name)
            self.account_label.configure(text=value if self.authorized else self.t("Не подключено", "Not connected"))

    def _section(self, parent, title, subtitle=""):
        self._label(parent, title, size=21, bold=True, bg=self.p["bg"]).pack(anchor="w", pady=(0, 4))
        if subtitle:
            self._label(parent, subtitle, size=10, color=self.p["muted"], bg=self.p["bg"]).pack(anchor="w", pady=(0, 18))

    def _build_welcome(self):
        frame = tk.Frame(self.body, bg=self.p["bg"])
        self.pages["welcome"] = frame
        self._section(frame, self.t("Начните с подключения Telegram", "Connect your Telegram account"),
                      self.t("FlipZero работает с вашим аккаунтом и не требует админских прав.",
                             "FlipZero works with your account and does not require admin rights."))

        card = self._card(frame, borderless=True)
        card.pack(fill="x", pady=(0, 13))
        c = tk.Frame(card, bg=self.p["surface"])
        c.pack(fill="x", padx=28, pady=22)

        # 2FA is its own compact step: do not push the password below the
        # QR and phone-code forms on a small or high-DPI display.
        if self.login_stage == 3:
            self._label(c, self.t("Подтверждение входа: пароль 2FA", "Complete sign-in: 2FA password"),
                        size=16, bold=True).pack(anchor="w")
            self._label(c, self.t("Telegram требует пароль двухэтапной аутентификации. Введите облачный пароль Telegram, а не код из SMS.",
                                  "Telegram requires your two-step verification password, not an SMS code."),
                        color=self.p["muted"], wraplength=560).pack(anchor="w", pady=(6, 16))
            pass_shell, self.password_entry = self._entry_shell(c, icon="\U0001f512", variable=self.password_var, secret=True)
            pass_shell.pack(fill="x")
            self.password_entry.bind("<Return>", lambda _event: self._sign_in_password())
            actions = tk.Frame(c, bg=self.p["surface"])
            actions.pack(anchor="w", pady=(16, 0))
            self._btn(actions, self.t("Подтвердить", "Confirm"), self._sign_in_password,
                      primary=True, padx=18, pady=9).pack(side="left")
            self._btn(actions, self.t("Начать вход заново", "Start sign-in again"), self._connect,
                      padx=16, pady=9).pack(side="left", padx=(10, 0))
            self.password_entry.focus_set()
            return

        if self.login_stage == 0:
            self._label(c, self.t("1. Способ подключения", "1. Connection method"), size=14, bold=True).pack(anchor="w")
            self._label(c, self.t("Нет VPN? Настройте бесплатный MTProto до входа в Telegram.",
                                  "No VPN? Set up free MTProto before signing in to Telegram."),
                        color=self.p["muted"], wraplength=680).pack(anchor="w", pady=(4, 8))
            self._btn(c, self.t("Настроить подключение / прокси", "Configure connection / proxy"),
                      self._open_connection_settings, primary=True).pack(anchor="w", pady=(0, 16))
            self._label(c, self.t("2. Данные Telegram API", "2. Telegram API credentials"), size=14, bold=True).pack(anchor="w")
        else:
            self._label(c, self.t("Данные Telegram API", "Telegram API credentials"), size=14, bold=True).pack(anchor="w")
        self._label(c, self.t("Получите личные API ID и API Hash на my.telegram.org", "Get your API ID and API Hash at my.telegram.org"),
                    color=self.p["muted"]).pack(anchor="w", pady=(4, 14))
        fields = tk.Frame(c, bg=self.p["surface"])
        fields.pack(fill="x")
        self._label(fields, "API ID", size=9, color=self.p["muted"]).grid(row=0, column=0, sticky="w", pady=(0, 6))
        self._label(fields, "API Hash", size=9, color=self.p["muted"]).grid(row=0, column=1, sticky="w", padx=(15, 0), pady=(0, 6))
        api_id_row, self.api_id_entry = self._credential_field(fields, self.api_id_var)
        api_id_row.grid(row=1, column=0, sticky="ew")
        api_hash_row, self.api_hash_entry = self._credential_field(fields, self.api_hash_var, secret=True)
        api_hash_row.grid(row=1, column=1, sticky="ew", padx=(15, 0))
        fields.columnconfigure(0, weight=1, minsize=220)
        fields.columnconfigure(1, weight=2)
        self._label(c, self.t("Вставка: Ctrl+V, Shift+Insert, правая кнопка мыши или «Вставить». API Hash можно показать для проверки.",
                              "Paste: Ctrl+V, Shift+Insert, right-click or Paste. Use Show to verify API Hash."),
                    size=9, color=self.p["muted"]).pack(anchor="w", pady=(10, 0))
        actions = tk.Frame(c, bg=self.p["surface"])
        actions.pack(anchor="w", pady=(16, 0))
        self.connect_button = self._btn(actions, self.t("Подключиться", "Connect"), self._connect, primary=True)
        self.connect_button.pack(side="left")
        self._update_connect_button()
        self._btn(actions, "my.telegram.org", lambda: webbrowser.open("https://my.telegram.org/auth"), padx=14).pack(side="left", padx=10)
        self._btn(actions, self.t("Сбросить сессию", "Reset session"), self._reset_session, padx=14).pack(side="left")

        if self.login_stage >= 1:
            self._btn(actions, self.t("Подключение / прокси", "Connection / proxy"),
                      self._open_connection_settings, padx=12).pack(side="left", padx=(10, 0))
            divider = tk.Frame(c, height=1, bg=self.p["border"])
            divider.pack(fill="x", pady=(20, 18))
            auth = tk.Frame(c, bg=self.p["surface"])
            auth.pack(fill="x")
            left_auth = tk.Frame(auth, bg=self.p["surface"])
            left_auth.pack(side="left", fill="both", expand=True, padx=(0, 18))
            right_auth = tk.Frame(auth, bg=self.p["surface"])
            right_auth.pack(side="left", fill="y")

            self._label(left_auth, self.t("Вход в аккаунт", "Sign in"), size=14, bold=True).pack(anchor="w")
            self._label(left_auth, self.t("Код может прийти не по SMS, а в служебный чат Telegram на другом устройстве.",
                                          "The code may arrive in the Telegram service chat on another device, not by SMS."),
                        color=self.p["muted"], wraplength=520).pack(anchor="w", pady=(4, 12))
            self._label(left_auth, self.t("Номер телефона", "Phone number"), size=9, color=self.p["muted"]).pack(anchor="w", pady=(0, 6))
            phone_shell, self.phone_entry = self._entry_shell(left_auth, icon="☎", variable=self.phone_var)
            phone_shell.pack(fill="x")
            phone_actions = tk.Frame(left_auth, bg=self.p["surface"])
            phone_actions.pack(anchor="w", pady=(12, 0))
            self._btn(phone_actions, self.t("Получить код", "Send code"), self._request_code, primary=True, padx=16, pady=9).pack(side="left")
            self._btn(phone_actions, self.t("Войти по QR", "Use QR login"), self._start_qr_login, padx=16, pady=9).pack(side="left", padx=(10, 0))
            if self.code_delivery_text:
                self._label(left_auth, self.code_delivery_text, size=10, color=self.p["green"], wraplength=520).pack(anchor="w", pady=(12, 0))

            self.qr_panel = self._card(right_auth, bg=self.p["elevated"])
            self.qr_panel.configure(width=290, height=330)
            self.qr_panel.pack_propagate(False)
            self.qr_panel.pack(side="right", fill="y")
            self._label(self.qr_panel, self.t("Вход по QR", "QR sign in"), size=13, bold=True, bg=self.p["elevated"]).pack(anchor="w", padx=18, pady=(16, 8))
            self.qr_picture = tk.Label(self.qr_panel, text=self.t("Нажмите «Войти по QR», чтобы показать код прямо здесь.",
                                                                  "Click Use QR login to show the code here."),
                                       bg=self.p["elevated"], fg=self.p["muted"], wraplength=238, justify="center", font=("Segoe UI", 10))
            self.qr_picture.pack(padx=20, pady=(8, 10), fill="both", expand=True)
            self.qr_dialog_status = tk.StringVar(value=self.t("Android: Telegram → Настройки → Устройства → Подключить устройство.",
                                                              "Android: Telegram → Settings → Devices → Link Desktop Device."))
            self._label(self.qr_panel, "", textvariable=self.qr_dialog_status, color=self.p["muted"], bg=self.p["elevated"],
                        wraplength=238).pack(anchor="w", padx=18, pady=(0, 14))

        if self.login_stage >= 2:
            divider = tk.Frame(c, height=1, bg=self.p["border"])
            divider.pack(fill="x", pady=(20, 16))
            code_area = tk.Frame(c, bg=self.p["surface"])
            code_area.pack(fill="x")
            self._label(code_area, self.t("Код подтверждения", "Confirmation code"), size=14, bold=True).pack(anchor="w")
            self._label(code_area, self.t("Введите код из Telegram, SMS или другого канала, который указал Telegram.",
                                          "Enter the code from Telegram, SMS or the channel indicated by Telegram."), color=self.p["muted"]).pack(anchor="w", pady=(4, 10))
            code_row = tk.Frame(code_area, bg=self.p["surface"])
            code_row.pack(fill="x")
            code_shell, self.code_entry = self._entry_shell(code_row, icon="#", variable=self.code_var)
            code_shell.pack(side="left", fill="x", expand=True)
            self._btn(code_row, self.t("Войти", "Sign in"), self._sign_in_code, primary=True, padx=18, pady=9).pack(side="left", padx=(12, 0))

        bottom = self._card(frame, borderless=True)
        bottom.pack(fill="x")
        row = tk.Frame(bottom, bg=self.p["surface"])
        row.pack(fill="x", padx=25, pady=18)
        self._label(row, self.t("Режим: локально, безопасно, под вашим контролем", "Local. Private. Under your control."),
                    size=11, bold=True).pack(anchor="w")
        self._label(row, self.t("Данные входа защищены Windows DPAPI. Сообщения не удаляются и не скачиваются.",
                                "Credentials are protected with Windows DPAPI. Messages are not downloaded or deleted."),
                    color=self.p["muted"]).pack(anchor="w", pady=(5, 0))

    def _build_dashboard(self):
        frame = tk.Frame(self.body, bg=self.p["bg"])
        self.pages["dashboard"] = frame
        hero = self._card(frame, bg=self.p["hero"])
        hero.pack(fill="x", pady=(0, 17))
        hero_inner = tk.Frame(hero, bg=self.p["hero"])
        hero_inner.pack(fill="x", padx=26, pady=20)
        hero_left = tk.Frame(hero_inner, bg=self.p["hero"])
        hero_left.pack(side="left", fill="both", expand=True)
        self._label(hero_left, "FLIPZERO / TELEGRAM UTILITY", bg=self.p["hero"], color="#C5E5FF", size=9,
                    bold=True).pack(anchor="w", pady=(0, 8))
        self._label(hero_left, "Flip to zero.", bg=self.p["hero"], color="#FFFFFF", size=29, bold=True).pack(anchor="w")
        self._label(hero_left, self.t("Пролистай лишнее. Оставь важное.", "Skip the noise. Keep what matters."),
                    bg=self.p["hero"], color="#D7ECFF", size=11).pack(anchor="w", pady=(5, 13))
        self.hero_button = self._btn(hero_left, self.t("Пролистать выбранное", "Flip selected to zero"),
                                     self._manual_mark, color="#FFFFFF", fg="#185DCA", padx=19, pady=11)
        self.hero_button.pack(anchor="w")
        self.hero_count = tk.Frame(hero_inner, bg=self.p["hero"])
        self.hero_count.pack(side="right", padx=(10, 8), fill="y")
        self.hero_metric_var = tk.StringVar(value="0")
        self._label(self.hero_count, self.t("НЕПРОЧИТАНО В ВЫБРАННЫХ", "UNREAD IN SELECTED CHATS"),
                    size=9, bg=self.p["hero"], color="#C5E5FF", bold=True).pack(anchor="e", pady=(15, 7))
        tk.Label(self.hero_count, textvariable=self.hero_metric_var, bg=self.p["hero"], fg="#FFFFFF",
                 font=("Segoe UI Semibold", 31), anchor="e").pack(anchor="e")
        metrics = tk.Frame(frame, bg=self.p["bg"])
        metrics.pack(fill="x")
        self.metric_vars = [tk.StringVar(value="0") for _ in range(4)]
        cards = [self.t("Выбрано чатов", "Selected chats"),
                 self.t("Непрочитано", "Unread messages"),
                 self.t("Защищено", "Protected chats"),
                 self.t("Автоматизация", "Auto mode")]
        for i, label in enumerate(cards):
            card = self._card(metrics)
            card.pack(side="left", fill="both", expand=True, padx=(0 if i == 0 else 5, 0 if i == 3 else 5))
            self._label(card, label, color=self.p["muted"], size=10).pack(anchor="w", padx=17, pady=(15, 5))
            self._label(card, "", textvariable=self.metric_vars[i], size=22, bold=True).pack(anchor="w", padx=17, pady=(0, 16))
        row = tk.Frame(frame, bg=self.p["bg"])
        row.pack(fill="both", expand=True, pady=(17, 0))
        a = self._card(row)
        a.pack(side="left", fill="both", expand=True, padx=(0, 9))
        self._label(a, self.t("Как это работает", "How it works"), size=14, bold=True).pack(anchor="w", padx=20, pady=(19, 12))
        for text in [self.t("01  Выбери каналы и чаты", "01  Select chats and channels"),
                     self.t("02  Защити важные переписки", "02  Protect important conversations"),
                     self.t("03  Запусти вручную или по расписанию", "03  Run manually or on schedule")]:
            self._label(a, text, size=10).pack(anchor="w", padx=20, pady=(3, 8))
        self._btn(a, self.t("Управлять каналами", "Manage chats"),
                  lambda: self._show_page("chats"), padx=14, pady=8).pack(anchor="w", padx=20, pady=(10, 17))
        b = self._card(row)
        b.pack(side="left", fill="both", expand=True, padx=(9, 0))
        self._label(b, self.t("Последняя операция", "Last activity"), size=14, bold=True).pack(anchor="w", padx=20, pady=(19, 10))
        self.dashboard_last_pass_var = tk.StringVar(master=self.root)
        self._label(b, "", textvariable=self.dashboard_last_pass_var,
                    size=10, color=self.p["primary"]).pack(anchor="w", padx=20, pady=(0, 7))
        self.last_result_var = tk.StringVar(value=self.t("Операций пока нет", "No activity yet"))
        self._label(b, "", textvariable=self.last_result_var, size=11, wraplength=320).pack(anchor="w", padx=20, pady=(5, 12))
        self._update_last_pass_labels()
        self._btn(b, self.t("Открыть журнал", "Open activity log"),
                  lambda: self._show_page("logs"), padx=14, pady=8).pack(anchor="w", padx=20, pady=(12, 17))

    def _build_chats(self):
        frame = tk.Frame(self.body, bg=self.p["bg"])
        self.pages["chats"] = frame
        self._section(frame, self.t("Каналы и чаты", "Chats and channels"),
                      self.t("Отметьте чаты для обработки. Важные переписки можно защитить.",
                             "Select chats to process. Protect important conversations."))
        toolbar = self._card(frame)
        toolbar.pack(fill="x", pady=(0, 11))
        toolbar_inner = tk.Frame(toolbar, bg=self.p["surface"])
        toolbar_inner.pack(fill="x", padx=18, pady=14)
        toolbar_inner.columnconfigure(0, weight=1)
        toolbar_inner.columnconfigure(1, minsize=166)
        toolbar_inner.columnconfigure(2, minsize=154)

        left = tk.Frame(toolbar_inner, bg=self.p["surface"])
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        self._label(left, self.t("Поиск чатов", "Search chats"), size=9, color=self.p["muted"]).pack(anchor="w", pady=(0, 7))
        search_shell = tk.Frame(left, bg=self.p["border"], height=44, bd=0, highlightthickness=0)
        search_shell.pack(fill="x")
        search_shell.pack_propagate(False)
        search_inner = tk.Frame(search_shell, bg=self.p["surface"])
        search_inner.pack(fill="both", expand=True, padx=1, pady=1)
        icon_canvas = tk.Canvas(search_inner, width=28, height=40, bg=self.p["surface"], bd=0, highlightthickness=0)
        icon_canvas.pack(side="left", padx=(8, 1))
        icon_canvas.create_oval(9, 13, 19, 23, outline=self.p["muted"], width=1.6)
        icon_canvas.create_line(18, 22, 23, 27, fill=self.p["muted"], width=1.6)
        self.search_entry = self._flat_entry(search_inner, textvariable=self.search_var)
        self.search_entry.pack(side="left", fill="both", expand=True, padx=(0, 11))

        right = tk.Frame(toolbar_inner, bg=self.p["surface"])
        right.grid(row=0, column=1, sticky="nsew", padx=(0, 14))
        self._label(right, self.t("Фильтр", "Filter"), size=9, color=self.p["muted"]).pack(anchor="w", pady=(0, 7))
        filter_shell = tk.Frame(right, bg=self.p["border"], height=44, bd=0, highlightthickness=0)
        filter_shell.pack(fill="x")
        filter_shell.pack_propagate(False)
        filter_inner = tk.Frame(filter_shell, bg=self.p["surface"])
        filter_inner.pack(fill="both", expand=True, padx=1, pady=1)
        options = [("all", self.t("Все", "All")), ("channel", self.t("Каналы", "Channels")),
                   ("group", self.t("Группы", "Groups")), ("bot", self.t("Боты", "Bots")),
                   ("private", self.t("Личное", "Private")),
                   ("selected", self.t("Выбранные", "Selected")), ("unread", self.t("Непрочитанные", "Unread")),
                   ("protected", self.t("Защищённые", "Protected")),
                   ("hidden", self.t("Скрытые", "Hidden"))]
        self.filter_options = {label: key for key, label in options}
        self.filter_display = tk.StringVar(value=next((label for key, label in options
                                                       if key == self.filter_var.get()), options[0][1]))
        self.filter_button = tk.Button(filter_inner, textvariable=self.filter_display,
                                       bg=self.p["surface"], fg=self.p["text"],
                                       activebackground=self.p["surface"], activeforeground=self.p["text"],
                                       font=("Segoe UI", 10), anchor="w", padx=12,
                                       bd=0, relief="flat", highlightthickness=0, takefocus=0,
                                       cursor="hand2")
        self.filter_button.pack(side="left", fill="both", expand=True)
        arrow = tk.Label(filter_inner, text="⌄", bg=self.p["surface"], fg=self.p["muted"],
                         font=("Segoe UI Semibold", 16), cursor="hand2", width=2)
        arrow.pack(side="right", padx=(0, 3))
        self.filter_menu = tk.Menu(self.filter_button, tearoff=0, bg=self.p["surface"], fg=self.p["text"],
                                   activebackground=self.p["row"], activeforeground=self.p["text"], bd=1)
        for key, label in options:
            self.filter_menu.add_command(label=label, command=lambda k=key, v=label: self._choose_filter(k, v))
        def open_filter(_event=None):
            try:
                self.filter_menu.tk_popup(filter_shell.winfo_rootx(), filter_shell.winfo_rooty()+filter_shell.winfo_height())
            finally:
                self.filter_menu.grab_release()
        self.filter_button.configure(command=open_filter)
        arrow.bind("<Button-1>", open_filter)

        refresh_cell = tk.Frame(toolbar_inner, bg=self.p["surface"])
        refresh_cell.grid(row=0, column=2, sticky="nsew")
        self._label(refresh_cell, "", size=9, color=self.p["surface"]).pack(anchor="w", pady=(0, 7))
        refresh_shell = tk.Frame(refresh_cell, bg=self.p["elevated"], height=44)
        refresh_shell.pack(fill="x")
        refresh_shell.pack_propagate(False)
        self.refresh_button = self._btn(refresh_shell, self.t("Обновить список", "Refresh"),
                                        self._refresh, padx=8, pady=0)
        self.refresh_button.pack(fill="both", expand=True)

        # Compact help strip; keep most of the vertical space for chat rows.
        explain = self._card(frame, bg=self.p["surface"])
        explain.pack(fill="x", pady=(0, 8))
        help_row = tk.Frame(explain, bg=self.p["surface"])
        help_row.pack(fill="x", padx=17, pady=10)
        self._label(help_row, self.t("Выбор", "Select"), bold=True).pack(side="left")
        self._info_button(help_row, self.t("Выбор чатов", "Chat selection"),
                          self.t("Выбранные чаты будут отмечаться прочитанными при ручном или автоматическом запуске.",
                                 "Selected chats will be marked as read manually or automatically.")).pack(side="left", padx=(6, 8))
        self._label(help_row, self.t("- отмечать прочитанным", "- mark as read"), color=self.p["muted"]).pack(side="left")
        tk.Frame(help_row, bg=self.p["border"], width=1, height=22).pack(side="left", padx=18)
        self._label(help_row, self.t("Защита", "Protect"), bold=True).pack(side="left")
        self._info_button(help_row, self.t("Защита чатов", "Chat protection"),
                          self.t("Защищённые чаты не обрабатываются, даже если выбраны массовым действием.",
                                 "Protected chats are never processed, even during bulk selection.")).pack(side="left", padx=(6, 8))
        self._label(help_row, self.t("- никогда не трогать", "- never touch"), color=self.p["muted"]).pack(side="left")
        self._btn(help_row, self.t("Почему чат не обработан?", "Why wasn't a chat processed?"),
                  self._explain_processing, padx=11, pady=4).pack(side="right")

        list_frame = self._card(frame)
        list_inner = tk.Frame(list_frame, bg=self.p["surface"])
        list_inner.pack(fill="both", expand=True, padx=10, pady=10)
        self.chat_table = VirtualChatList(
            list_inner, self.p, language=self.settings.language,
            on_select=self._toggle_selected_row,
            on_protect=self._toggle_protected_row,
            on_visible=self._on_visible_avatar_ids,
            on_hide=self._toggle_hidden_row,
            on_leave_dialog=self._leave_dialog,
            on_diagnose=self._diagnose_dialog,
            on_force_mark=self._force_mark_dialog,
            hidden_ids=self.settings.hidden,
        )
        self.chat_table.pack(fill="both", expand=True)

        control = tk.Frame(frame, bg=self.p["bg"])
        actions = tk.Frame(control, bg=self.p["bg"])
        actions.pack(side="left")
        self._btn(actions, self.t("Выбрать видимые", "Select visible"), self._select_visible, primary=True, padx=13, pady=9).pack(side="left")
        self._btn(actions, self.t("Снять выбор", "Clear selection"), self._unselect_visible, padx=13, pady=9).pack(side="left", padx=(9, 0))
        self.diagnostics_button = self._btn(actions, self.t("Диагностика...", "Diagnostics..."),
                                            self._open_diagnostics, padx=15, pady=9)
        self.diagnostics_button.pack(side="left", padx=(9, 0))
        self.counter_var = tk.StringVar(value="")
        self._label(control, "", textvariable=self.counter_var, size=10, bg=self.p["bg"], color=self.p["muted"]).pack(side="right")

        bottom = self._card(frame, bg=self.p["surface"])
        bottom_inner = tk.Frame(bottom, bg=self.p["surface"])
        bottom_inner.pack(fill="x", padx=18, pady=11)
        action_text = tk.Frame(bottom_inner, bg=self.p["surface"])
        action_text.pack(side="left", fill="x", expand=True)
        self._label(action_text, self.t("Готово к пролистыванию", "Ready to flip"), size=13, bold=True).pack(anchor="w")
        self._label(action_text, self.t("ПКМ по строке: скрыть в FlipZero или покинуть Telegram. Скрытые не обрабатываются.",
                                        "Right-click a row: hide locally or leave Telegram. Hidden chats are never processed."),
                    color=self.p["muted"], wraplength=310).pack(anchor="w", pady=(4, 0))
        right_action = tk.Frame(bottom_inner, bg=self.p["surface"])
        right_action.pack(side="right")
        self.manual_button = self._btn(right_action, self.t("Пролистать все сообщения", "Flip selected to zero"),
                                        self._manual_mark, primary=True, padx=24, pady=12)
        self.manual_button.pack(anchor="e")
        # Keep text and bar together, right-aligned under the action button.
        # Re-packing only this container avoids Tk switching from top to left layout.
        self.progress_group = tk.Frame(right_action, bg=self.p["surface"])
        self.progress_var = tk.StringVar()
        self._label(self.progress_group, "", textvariable=self.progress_var, color=self.p["muted"], bg=self.p["surface"], size=9).pack(anchor="e")
        self.progress = FlatProgressBar(self.progress_group, self.p, length=190, height=8)
        self.progress.pack(anchor="e", pady=(4, 0))
        # Bottom action controls must reserve their height before the virtual viewport.
        # Otherwise Tk's pack geometry clips the buttons on shorter Windows screens.
        bottom.pack(side="bottom", fill="x")
        control.pack(side="bottom", fill="x", pady=(8, 7))
        list_frame.pack(fill="both", expand=True)
        self._populate_chats()

    def _toggle_selected_row(self, ident):
        if self.busy:
            return
        if not self.settings.toggle_selected(ident):
            self._set_status(self.t("Чат защищён или скрыт. Сначала снимите защиту или верните его в список.",
                                    "Chat is protected or hidden. Unprotect or restore it first."))
            return
        self._save_settings()
        self._populate_chats()

    def _toggle_protected_row(self, ident):
        if self.busy:
            return
        self.settings.toggle_protected(ident)
        self._save_settings()
        self._populate_chats()

    def _on_diagnostics_closed(self):
        self.diagnostics_window = None

    def _open_diagnostics(self, ident=None):
        """One visible entry point for forum/topic inspection, without selecting chats to mark."""
        if not self.authorized:
            self._set_status(self.t("Сначала подключите Telegram.", "Connect Telegram first."))
            return
        panel = self.diagnostics_window
        if panel is None or not panel.winfo_exists():
            panel = DiagnosticsWindow(self.root, self.p, language=self.settings.language,
                                      dialogs=self.dialogs, on_check=self._diagnose_dialog,
                                      on_mark=self._diagnostics_mark_dialog,
                                      avatar_paths=getattr(self, "avatar_paths", {}),
                                      protected_ids=getattr(self.settings, "protected", set()),
                                      hidden_ids=getattr(self.settings, "hidden", set()),
                                      last_outcomes=self.last_chat_results,
                                      last_topic_outcomes=self.last_topic_results,
                                      on_close=self._on_diagnostics_closed)
            self.diagnostics_window = panel
        else:
            panel.update_dialogs(self.dialogs)
            panel.set_exclusions(getattr(self.settings, "protected", set()),
                                 getattr(self.settings, "hidden", set()))
            panel.last_outcomes = dict(self.last_chat_results)
            panel.last_topic_outcomes = dict(self.last_topic_results)
        if ident is not None:
            panel.select_dialog(str(ident))
        panel.deiconify()
        panel.lift()
        return panel

    def _diagnose_dialog(self, ident):
        """Explicit, read-only investigation of the channel/server discrepancy."""
        panel = self._open_diagnostics(str(ident))
        if panel is None:
            return
        if self.busy:
            panel.status_var.set(self.t("Дождитесь окончания текущей операции.",
                                        "Wait for the current operation to finish."))
            return
        name = next((d["name"] for d in self.dialogs if str(d["id"]) == str(ident)), str(ident))
        self._set_status(self.t("Получаем состояние Telegram для: ", "Inspecting Telegram: ") + name[:70])
        if self._start("inspect_dialog", str(ident)):
            panel.set_busy(True)

    def _diagnostics_mark_dialog(self, ident):
        """Explicit per-dialog action after inspection. Forum topics are included.

        This reuses the same verified pipeline as the main manual button rather
        than the older force_mark_one path (which cannot process forum topics).
        """
        ident = str(ident)
        panel = getattr(self, "diagnostics_window", None)
        if not self.authorized or self.busy:
            return False
        if ident in self.settings.protected or ident in self.settings.hidden:
            messagebox.showinfo("FlipZero", self.t(
                "Этот чат защищён или скрыт. Снимите защиту, прежде чем отмечать сообщения прочитанными.",
                "This chat is protected or hidden. Remove protection first."))
            return False
        dialog = next((d for d in self.dialogs if str(d["id"]) == ident), None)
        if dialog is None:
            messagebox.showinfo("FlipZero", self.t(
                "Чат отсутствует в актуальном списке. Обновите список Telegram.",
                "This chat is missing. Refresh your Telegram chat list."))
            return False
        remaining = max(0, int(getattr(self, "_telegram_cooldown_until", 0) - time.monotonic() + 0.999))
        if remaining:
            messagebox.showinfo("FlipZero", self.t(
                f"Telegram ограничил запросы. Повторите примерно через {max(1, (remaining+59)//60)} мин.",
                f"Telegram rate limit active. Retry in about {max(1, (remaining+59)//60)} min."))
            return False
        name = str(dialog.get("name", ident))[:95]
        is_forum = bool(dialog.get("is_forum"))
        question = self.t(
            f"Отметить все сообщения в «{name}» прочитанными?\n"
            + ("Включая непрочитанные темы группы.\n" if is_forum else "")
            + "\nДругие чаты не затрагиваются. Состояние синхронизируется на устройствах.",
            f"Mark all messages in '{name}' as read?\n"
            + ("Including its unread topics.\n" if is_forum else "")
            + "\nOther chats will not be affected. Read state syncs across devices.")
        if not messagebox.askyesno("FlipZero", question, parent=panel if panel and panel.winfo_exists() else self.root):
            return False
        if panel is not None and panel.winfo_exists():
            panel.set_processing(True)
        self._diag_mark_pending_id = ident
        self._mark([ident], automatic=False)
        return True

    def _recheck_after_diag_mark(self, ident):
        """Refresh only the chat just processed; never mark anything silently."""
        panel = getattr(self, "diagnostics_window", None)
        if panel is None or not panel.winfo_exists():
            return
        panel.set_processing(False)
        if str(panel.current_id) != str(ident):
            return
        panel.current_result = None
        panel._update_action_state()
        panel.status_var.set(self.t("Проверяем состояние после пролистывания...",
                                    "Checking Telegram after processing..."))
        if self.authorized and not self.busy:
            self._diagnose_dialog(str(ident))

    def _force_mark_dialog(self, ident):
        """User-triggered operation: never silently force-read protected/hidden chats."""
        ident = str(ident)
        if self.busy or not self.authorized or ident in self.settings.hidden or ident in self.settings.protected:
            self._set_status(self.t("Защищённый или скрытый чат нельзя обработать.",
                                    "Protected or hidden chats cannot be processed."))
            return
        name = next((d["name"] for d in self.dialogs if str(d["id"]) == ident), ident)
        question = self.t(
            f"Принудительно отметить «{name[:75]}» прочитанным, даже если Telegram API показывает 0?\n\n"
            "Это изменит состояние прочтения во всех клиентах аккаунта.",
            f"Force-mark «{name[:75]}» as read even if the API currently shows 0?\n\n"
            "This changes read state across the account.")
        if messagebox.askyesno("FlipZero", question):
            self._start("force_mark_one", ident)

    def _show_dialog_diagnostics(self, result):
        panel = getattr(self, "diagnostics_window", None)
        # A closed diagnostics window must not reopen because an API request finishes.
        if panel is not None and panel.winfo_exists():
            panel.show_result(result)
        snapshot = result.get("snapshot_unread")
        server = result.get("server_unread")
        if server is not None and snapshot is not None and server != snapshot:
            self._log(f'Расхождение счётчиков Telegram: {result.get("name", "")[:70]}: '
                      f'список {snapshot}, сервер {server}', mode="sync")
        self._set_status(self.t("Сверка выполнена: ", "Inspection finished: ") +
                         result.get("name", "")[:70])

    def _toggle_hidden_row(self, ident):
        """Hide or restore a Telegram dialog only in FlipZero; never leave remotely."""
        if self.busy:
            return
        hidden = self.settings.toggle_hidden(ident)
        self._save_settings()
        self.chat_table.hidden_ids = set(self.settings.hidden)
        self._populate_chats()
        prefix = self.t("Скрыт из FlipZero: ", "Hidden in FlipZero: ") if hidden else self.t(
            "Возвращён в FlipZero: ", "Restored in FlipZero: ")
        name = next((d["name"] for d in self.dialogs if str(d["id"]) == str(ident)), str(ident))
        self._log(prefix + name[:90])
        self._set_status(self.t("Скрыт только в FlipZero, подписка Telegram не изменена.",
                                "Hidden only in FlipZero; Telegram membership unchanged.") if hidden else
                         self.t("Чат снова отображается в FlipZero.", "Chat is visible in FlipZero again."))

    def _leave_dialog(self, ident):
        """Confirmed Telegram-side action, never invoked by automatic mark/read."""
        ident = str(ident)
        if self.busy or not self.authorized:
            self._set_status(self.t("Дождитесь окончания операции Telegram.",
                                    "Wait for the current Telegram operation."))
            return
        dialog = next((d for d in self.dialogs if str(d["id"]) == ident), None)
        if dialog is None:
            self._set_status(self.t("Диалог отсутствует в текущем списке. Обновите список.",
                                    "Dialog is not in the current list. Refresh it."))
            return
        if ident in self.settings.protected:
            messagebox.showwarning("FlipZero", self.t(
                "Диалог защищён. Сначала снимите защиту, чтобы выйти или удалить его.",
                "This dialog is protected. Remove protection before leaving or deleting it."))
            return
        kind = dialog["kind"]
        name = str(dialog["name"])[:100]
        if kind == "channel":
            text = self.t(f"Покинуть канал «{name}»?\n\nВы отпишетесь от канала в Telegram. Это не просто скрытие в FlipZero.",
                          f"Leave channel «{name}»?\n\nYou will unsubscribe in Telegram, not just hide it in FlipZero.")
        elif kind == "group":
            text = self.t(f"Покинуть группу «{name}»?\n\nВы выйдете из группы в Telegram. Это не просто скрытие в FlipZero.",
                          f"Leave group «{name}»?\n\nYou will leave this Telegram group, not just hide it in FlipZero.")
        elif kind == "bot":
            text = self.t(f"Остановить бота «{name}» и удалить диалог?\n\n"
                          "Бот будет заблокирован в Telegram. История переписки будет удалена из вашего аккаунта. "
                          "Это действие нельзя отменить кнопкой «Вернуть в список».",
                          f"Stop bot «{name}» and remove its conversation?\n\n"
                          "The bot will be blocked in Telegram. Your conversation history will be removed from your account. "
                          "The Show in list action cannot undo this.")
        elif kind == "private":
            text = self.t(f"Удалить переписку «{name}» только у себя?\n\n"
                          "История переписки исчезнет из вашего Telegram. Сообщения у собеседника не удаляются. "
                          "Новые сообщения могут снова открыть диалог.",
                          f"Remove conversation «{name}» for yourself only?\n\n"
                          "Your Telegram conversation history will be removed. Messages on the other side are not revoked. "
                          "New messages may reopen the chat.")
        else:
            return
        if not messagebox.askyesno("FlipZero", text, icon="warning", default="no"):
            return
        if self._start("leave_dialog", ident):
            self._set_status(self.t("Выполняем действие в Telegram: ", "Updating Telegram dialog: ") + name)

    def _on_visible_avatar_ids(self, ids: tuple[str, ...]):
        """Debounce photo downloads so fast scrolling never queues hundreds of requests."""
        if not getattr(self, "authorized", False) or not hasattr(self, "root"):
            return
        if self.avatar_pending_timer is not None:
            try:
                self.root.after_cancel(self.avatar_pending_timer)
            except tk.TclError:
                pass
        self.avatar_pending_timer = self.root.after(320, self._fetch_visible_avatars)

    def _fetch_visible_avatars(self):
        self.avatar_pending_timer = None
        table = getattr(self, "chat_table", None)
        if not table or not table.winfo_exists() or not table.winfo_ismapped():
            return
        if self.avatar_batch_busy or self.busy or not self.authorized or not hasattr(self.worker, "request_avatars"):
            return
        ids = [ident for ident in table._last_view_ids if ident not in self.avatar_requested]
        if not ids:
            return
        batch = ids[:8]
        self.avatar_requested.update(batch)
        self.avatar_batch_busy = True
        self.worker.request_avatars(batch)

    def _explain_processing(self):
        messagebox.showinfo("FlipZero", self.t(
            "Как работает обработка:\n\n"
            "• Уже прочитано: Telegram показывает 0 непрочитанных, действий не требуется.\n"
            "• Группа с темами: общий счётчик может быть 0, но внутри отдельных тем остаются сообщения. FlipZero проверяет темы отдельно.\n"
            "• СВЕРКА: счётчики из двух ответов Telegram различались. Это не ошибка, программа уточнила состояние.\n"
            "• Защищён: всегда исключён.\n"
            "• Скрыт: исключён локально. ПКМ по строке: скрыть/вернуть. Фильтр «Скрытые».\n"
            "• Не выбран: не входит в задачу.\n"
            "• Не найден: после обновления Telegram не вернул чат; причина может быть разной. \n"
            "Это не доказательство того, что чат закрыт.\n"
            "• Не обработан: запуск остановлен, например из-за лимита Telegram.\n"
            "• Ошибка: запрос не выполнен, причина указана в журнале.\n"
            "• Осталось непрочитанное: Telegram всё ещё показывает сообщения после проверки.\n\n"
            "Отметка о прочтении не удаляет сообщения. Новые публикации могут прийти позже.",
            "How processing works:\n\n"
            "• Already read: Telegram reports zero unread, no action needed.\n"
            "• Protected: always excluded.\n"
            "• Hidden: local-only exclusion. Right-click a row to hide/restore. Use Hidden filter.\n"
            "• Not selected: excluded.\n"
            "• Missing: chat was absent from Telegram's refreshed list; cause unknown.\n"
            "This does not prove the chat is private or inaccessible.\n"
            "• Pending: run stopped, for example by Telegram rate limits.\n"
            "• Error: request failed, see log for details.\n"
            "• Still unread: Telegram still reports unread after verification.\n\n"
            "Marking as read never deletes messages. New posts may appear later."))

    def _build_automation(self):
        frame = tk.Frame(self.body, bg=self.p["bg"])
        self.pages["automation"] = frame
        self._section(frame, self.t("Автоматизация", "Automation"),
                      self.t("Программа будет отмечать только выбранные и незащищённые чаты.",
                             "Only explicitly selected and unprotected chats will be processed."))
        card = self._card(frame)
        card.pack(fill="x", pady=(0, 14))
        inside = tk.Frame(card, bg=self.p["surface"])
        inside.pack(fill="x", padx=22, pady=20)
        row = tk.Frame(inside, bg=self.p["surface"])
        row.pack(fill="x")
        self._label(row, self.t("Автоматический режим", "Automatic mode"), size=14, bold=True).pack(side="left")
        self.auto_button = self._btn(row, "", self._toggle_auto, padx=20, pady=9)
        self.auto_button.pack(side="right")
        self._label(inside, self.t("Отметка будет выполняться по установленному интервалу, без подтверждения.",
                                   "Mark read on a schedule, without a confirmation dialog."),
                    color=self.p["muted"]).pack(anchor="w", pady=(8, 16))
        divider = tk.Frame(inside, height=1, bg=self.p["border"])
        divider.pack(fill="x", pady=(0, 17))
        interval = tk.Frame(inside, bg=self.p["surface"])
        interval.pack(fill="x")
        self._label(interval, self.t("Интервал запуска", "Run interval"), size=11).pack(side="left")
        ttk.Combobox(interval, textvariable=self.interval_var, values=[str(x) for x in INTERVALS],
                     width=8, state="readonly").pack(side="left", padx=(18, 8))
        self.interval_var.trace_add("write", lambda *_: self._interval_changed())
        self._label(interval, self.t("минут", "minutes"), color=self.p["muted"]).pack(side="left")
        self.auto_status_var = tk.StringVar()
        self._label(inside, "", textvariable=self.auto_status_var, color=self.p["primary"],
                    size=10).pack(anchor="w", pady=(20, 0))
        self.auto_last_pass_var = tk.StringVar(master=self.root)
        self._label(inside, "", textvariable=self.auto_last_pass_var,
                    color=self.p["muted"], size=9).pack(anchor="w", pady=(6, 0))
        self._update_last_pass_labels()
        self._update_auto_button()
        safety = self._card(frame)
        safety.pack(fill="x")
        sl = tk.Frame(safety, bg=self.p["surface"])
        sl.pack(fill="x", padx=22, pady=18)
        self._label(sl, self.t("Безопасность", "Safety"), size=13, bold=True).pack(anchor="w", pady=(0, 9))
        for line in [self.t("• Новые чаты никогда не добавляются автоматически.", "• New chats are never selected automatically."),
                     self.t("• Защищённые чаты всегда исключаются.", "• Protected chats are always excluded."),
                     self.t("• Лимиты Telegram соблюдаются, при FloodWait проход останавливается.",
                            "• Telegram rate limits are respected; a FloodWait stops the run."),
                     self.t("• Автоматизация работает только пока FlipZero запущен.",
                            "• Automation runs only while FlipZero is open or minimized.")]:
            self._label(sl, line, color=self.p["muted"], size=10).pack(anchor="w", pady=4)

    def _build_logs(self):
        frame = tk.Frame(self.body, bg=self.p["bg"])
        self.pages["logs"] = frame
        head = tk.Frame(frame, bg=self.p["bg"])
        head.pack(fill="x", pady=(0, 12))
        self._label(head, self.t("История операций", "Activity history"), size=21,
                    bold=True, bg=self.p["bg"]).pack(side="left")
        self._btn(head, self.t("Очистить", "Clear"), self._clear_logs, padx=12, pady=8).pack(side="right")
        self._btn(head, self.t("Экспорт .txt", "Export .txt"), self._export_logs, padx=12, pady=8).pack(side="right", padx=8)

        tip = self._card(frame)
        tip.pack(fill="x", pady=(0, 12))
        inner = tk.Frame(tip, bg=self.p["surface"])
        inner.pack(fill="x", padx=17, pady=10)
        strip = tk.Frame(inner, bg=self.p["surface"])
        strip.pack(fill="x")
        self._label(strip, self.t("Сначала новые", "Newest first"), bold=True, size=10).pack(side="left")
        self._btn(strip, self.t("Пояснения", "Help"), self._explain_processing,
                  padx=10, pady=5).pack(side="right")
        filters = tk.Frame(inner, bg=self.p["surface"])
        filters.pack(anchor="w", pady=(8, 0))
        self.log_filter = "all"
        self.log_filter_buttons = {}
        for key, ru, en in (("all", "Все", "All"), ("errors", "Замечания", "Issues"),
                            ("results", "Итоги", "Results")):
            button = self._btn(filters, self.t(ru, en),
                               lambda selected=key: self._change_log_filter(selected),
                               padx=12, pady=5)
            button.pack(side="left", padx=(0, 7))
            self.log_filter_buttons[key] = button
        self._update_log_filter_buttons()
        self._label(inner, self.t(
            "Старые записи «пропущено» объединяли разные причины. Новые итоги показывают их отдельно.",
            "Older skipped counts combined different reasons. New reports show each separately."),
            size=9, color=self.p["muted"]).pack(anchor="w", pady=(5, 0))

        panel_card = self._card(frame)
        panel_card.pack(fill="both", expand=True)
        self.log_panel = JournalPanel(panel_card, self.p, language=self.settings.language)
        self.log_panel.pack(fill="both", expand=True, padx=9, pady=9)
        self.log_widget = self.log_panel.text
        self._show_log_entries()

    def _build_settings(self):
        if not hasattr(self, "update_status_var"):
            self.update_status_var = tk.StringVar(master=self.root, value=self.t(
                "Обновления не проверялись", "Updates not checked"))
        frame = tk.Frame(self.body, bg=self.p["bg"])
        self.pages["settings"] = frame
        self._section(frame, self.t("Настройки FlipZero", "FlipZero settings"),
                      self.t("Оформление, работа в трее и хранение журнала", "Appearance, system tray and journal retention"))
        outer = tk.Frame(frame, bg=self.p["bg"])
        outer.pack(fill="both", expand=True)
        canvas = tk.Canvas(outer, bg=self.p["bg"], highlightthickness=0, bd=0)
        scroll = PillScrollbar(outer, self.p, command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        self.settings_canvas = canvas
        content = tk.Frame(canvas, bg=self.p["bg"])
        window_id = canvas.create_window((0, 0), window=content, anchor="nw")
        content.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window_id, width=e.width))

        card = self._card(content)
        card.pack(fill="x", pady=(0, 12))
        area = tk.Frame(card, bg=self.p["surface"])
        area.pack(fill="x", padx=20, pady=15)
        self._label(area, self.t("Внешний вид", "Appearance"), size=13, bold=True).pack(anchor="w", pady=(0, 10))
        row = tk.Frame(area, bg=self.p["surface"])
        row.pack(fill="x")
        self._label(row, self.t("Тема", "Theme"), size=10).pack(side="left", padx=(0, 15))
        for key, ru, en in (("light", "Светлая", "Light"), ("dark", "Тёмная", "Dark")):
            current = self.settings.theme == key
            self._btn(row, self.t(ru, en), lambda x=key: self._change_theme(x),
                      color=self.p["primary"] if current else None,
                      fg="#FFFFFF" if current else None,
                      padx=12, pady=7).pack(side="left", padx=(0, 8))
        row2 = tk.Frame(area, bg=self.p["surface"])
        row2.pack(fill="x", pady=(12, 0))
        self._label(row2, self.t("Язык", "Language"), size=10).pack(side="left", padx=(0, 15))
        for key, label in (("ru", "Русский"), ("en", "English")):
            current = self.settings.language == key
            self._btn(row2, label, lambda x=key: self._change_language(x),
                      color=self.p["primary"] if current else None,
                      fg="#FFFFFF" if current else None,
                      padx=12, pady=7).pack(side="left", padx=(0, 8))

        journal = self._card(content)
        journal.pack(fill="x", pady=(0, 12))
        j = tk.Frame(journal, bg=self.p["surface"])
        j.pack(fill="x", padx=20, pady=15)
        self._label(j, self.t("Хранение журнала", "Journal retention"), size=13, bold=True).pack(anchor="w")
        self._label(j, self.t("Старые события удаляются локально. По умолчанию - 90 дней.",
                              "Old events are deleted locally. Default: 90 days."),
                    size=9, color=self.p["muted"]).pack(anchor="w", pady=(4, 10))
        days_row = tk.Frame(j, bg=self.p["surface"])
        days_row.pack(anchor="w")
        self.retention_buttons = {}
        for days, ru, en in ((30, "30 дней", "30 days"), (90, "90 дней", "90 days"),
                             (365, "365 дней", "365 days"), (None, "Никогда", "Never")):
            current = self.settings.log_retention_days == days
            btn = self._btn(days_row, self.t(ru, en), lambda x=days: self._change_log_retention(x),
                            color=self.p["primary"] if current else None,
                            fg="#FFFFFF" if current else None, padx=14, pady=8)
            btn.pack(side="left", padx=(0, 8))
            self.retention_buttons[days] = btn
        self._label(j, self.t("Очистка выполняется при запуске, смене срока и раз в сутки.",
                              "Cleanup runs on startup, on retention change and once a day."),
                    size=9, color=self.p["muted"]).pack(anchor="w", pady=(10, 0))

        behavior = self._card(content)
        behavior.pack(fill="x", pady=(0, 12))
        b = tk.Frame(behavior, bg=self.p["surface"])
        b.pack(fill="x", padx=20, pady=15)
        self._label(b, self.t("Программа и системный трей", "Application and notification area"), size=13, bold=True).pack(anchor="w", pady=(0, 10))
        self.minimize_tray_switch = SettingSwitch(
            b, self.p, self.t("Сворачивать по «_» в трей", "Minimize to tray"),
            self.t("Оставлять FlipZero работающим в системном трее.",
                   "Keep FlipZero running in the system tray."),
            self._toggle_minimize_tray, checked=self.settings.minimize_to_tray)
        self.minimize_tray_switch.pack(fill="x", pady=(0, 3))
        self.startup_switch = SettingSwitch(
            b, self.p, self.t("Автозапуск с Windows", "Start with Windows"),
            self.t("Запускать FlipZero при входе в Windows.",
                   "Launch FlipZero when you sign in to Windows."),
            self._toggle_startup, checked=startup_enabled())
        self.startup_switch.pack(fill="x", pady=(0, 8))

        tk.Frame(b, bg=self.p["border"], height=1).pack(fill="x", pady=(5, 14))
        self._label(b, self.t("Какие диалоги показывать", "Dialogs to display"),
                    size=12, bold=True).pack(anchor="w", pady=(0, 6))
        self.bots_switch = SettingSwitch(
            b, self.p, self.t("Боты", "Bots"),
            self.t("Показывать ботов отдельно от личных переписок.",
                   "List bot conversations separately from personal chats."),
            self._toggle_bots, checked=self.settings.show_bots)
        self.bots_switch.pack(fill="x", pady=(0, 3))
        self.private_switch = SettingSwitch(
            b, self.p, self.t("Личные переписки", "Personal conversations"),
            self.t("Показывать диалоги с людьми. Важные беседы можно защитить.",
                   "Show conversations with people. Protect important chats."),
            self._toggle_private, checked=self.settings.show_private)
        self.private_switch.pack(fill="x", pady=(0, 9))
        self._label(b, self.t("Показанные чаты не выбираются автоматически. Отметьте нужные вручную.",
                              "Shown chats are not selected automatically. Choose them yourself."),
                    size=9, color=self.p["muted"]).pack(anchor="w", pady=(0, 10))

        tk.Frame(b, bg=self.p["border"], height=1).pack(fill="x", pady=(2, 14))
        self._label(b, self.t("Крестик × скрывает FlipZero в трей. Для полного выхода используйте кнопку ниже.",
                              "The × button hides FlipZero to the tray. Use Exit below to quit."),
                    size=10, color=self.p["muted"], wraplength=730).pack(anchor="w", pady=(0, 10))
        tray_actions = tk.Frame(b, bg=self.p["surface"])
        tray_actions.pack(fill="x", pady=(0, 4))
        self._btn(tray_actions, self.t("Свернуть в трей", "Hide to tray"), self._hide_to_tray,
                  primary=True, padx=14, pady=8).pack(side="left")
        self._btn(tray_actions, self.t("Полностью выйти", "Exit application"),
                  self._quit_application, padx=14, pady=8).pack(side="left", padx=(10, 0))
        self._update_settings_buttons()

        connection_card = self._card(content)
        connection_card.pack(fill="x", pady=(0, 12))
        connection_area = tk.Frame(connection_card, bg=self.p["surface"])
        connection_area.pack(fill="x", padx=20, pady=15)
        self._label(connection_area, self.t("Подключение к Telegram", "Telegram connection"), size=13, bold=True).pack(anchor="w", pady=(0, 7))
        self._label(connection_area, self.t("Smart Connect: MTProto, SOCKS5, автоматический подбор или VPN.",
                                            "Smart Connect: MTProto, SOCKS5, automatic selection or VPN."),
                    size=10, color=self.p["muted"], wraplength=680).pack(anchor="w", pady=(0, 9))
        self._btn(connection_area, self.t("Настроить подключение", "Configure connection"),
                  self._open_connection_settings, primary=True, padx=14, pady=8).pack(anchor="w")

        updates_card = self._card(content)
        updates_card.pack(fill="x", pady=(0, 12))
        uc = tk.Frame(updates_card, bg=self.p["surface"])
        uc.pack(fill="x", padx=20, pady=15)
        self._label(uc, self.t("Обновления", "Updates"), size=13, bold=True).pack(anchor="w", pady=(0, 7))
        self._label(uc, f"FlipZero {APP_VERSION}", size=10, color=self.p["muted"]).pack(anchor="w", pady=(0, 9))
        self.update_switch = SettingSwitch(
            uc, self.p, self.t("Проверять новые версии", "Check for new versions"),
            self.t("При запуске FlipZero. Установка только с вашего согласия.",
                   "When FlipZero starts. Installation always requires your approval."),
            self._toggle_update_checks, checked=self.settings.check_updates_automatically)
        self.update_switch.pack(fill="x", pady=(0, 8))
        update_actions = tk.Frame(uc, bg=self.p["surface"])
        update_actions.pack(fill="x", pady=(0, 4))
        self._btn(update_actions, self.t("Проверить обновления", "Check for updates"),
                  lambda: self._check_updates(manual=True), primary=True,
                  padx=14, pady=9).pack(side="left")
        self._label(uc, "", textvariable=self.update_status_var, color=self.p["muted"],
                    size=9, wraplength=680).pack(anchor="w", pady=(9, 0))

        pulse_card = self._card(content)
        pulse_card.pack(fill="x", pady=(0, 12))
        pulse_area = tk.Frame(pulse_card, bg=self.p["surface"])
        pulse_area.pack(fill="x", padx=20, pady=15)
        self._label(pulse_area, self.t("Статистика использования", "Usage statistics"), size=13, bold=True).pack(anchor="w", pady=(0, 7))
        self.analytics_switch = SettingSwitch(
            pulse_area, self.p,
            self.t("Помогать улучшать FlipZero", "Help improve FlipZero"),
            self.t("Добровольно: случайный ID установки, версия, запуски и факт пролистывания. "
                   "Без сообщений и данных Telegram. Можно отключить в любой момент.",
                   "Optional: random installation ID, version, launches and completed passes. "
                   "No Telegram data. You can turn it off any time."),
            self._toggle_analytics, checked=self.settings.analytics_enabled)
        self.analytics_switch.pack(fill="x", pady=(0, 8))
        self._label(pulse_area, self.t("По умолчанию выключено. Хранение на сайте до 90 дней.",
                                       "Off by default. Server retention: up to 90 days."),
                    size=9, color=self.p["muted"]).pack(anchor="w")

        account = self._card(content)
        account.pack(fill="x", pady=(0, 9))
        a = tk.Frame(account, bg=self.p["surface"])
        a.pack(fill="x", padx=20, pady=15)
        self._label(a, self.t("Аккаунт и приватность", "Account and privacy"), size=13, bold=True).pack(anchor="w", pady=(0, 9))
        self._label(a, self.t("API Hash и сессия хранятся локально, защищены Windows DPAPI.",
                              "API Hash and session are stored locally and protected with Windows DPAPI."),
                    color=self.p["muted"]).pack(anchor="w", pady=(0, 10))
        self._btn(a, self.t("Выйти из аккаунта", "Log out from Telegram"),
                  self._logout, padx=13, pady=7).pack(side="left")
        self._btn(a, self.t("Открыть папку данных", "Open data folder"),
                  self._open_data_folder, padx=13, pady=7).pack(side="left", padx=10)
        self._bind_settings_wheel(content)

    def _bind_settings_wheel(self, parent):
        """Route wheel events over settings children without installing global hooks."""
        for child in parent.winfo_children():
            child.bind("<MouseWheel>", self._on_settings_wheel, add="+")
            self._bind_settings_wheel(child)

    def _on_settings_wheel(self, event):
        canvas = getattr(self, "settings_canvas", None)
        if canvas is not None and canvas.winfo_exists() and self.page == "settings":
            canvas.yview_scroll(-int(event.delta / 120) * 3, "units")
            return "break"

    def _change_log_retention(self, days):
        if days == self.settings.log_retention_days:
            return
        if days is not None:
            if not messagebox.askyesno("FlipZero", self.t(
                f"Записи старше {days} дней будут удалены без возможности восстановления. Применить?",
                f"Entries older than {days} days will be permanently removed. Apply?")):
                return
        self.settings.log_retention_days = days
        self._save_settings()
        try:
            count = self.history.cleanup(days)
        except OSError:
            self._set_status(self.t("Не удалось удалить старые записи журнала", "Could not clean old journal entries"))
            count = 0
        self._set_status(self.t(f"Срок хранения обновлён. Удалено старых записей: {count}.",
                                f"Retention updated. Removed old entries: {count}."))
        self._show_log_entries()
        self._render()
        self._show_page("settings")

    def _toggle_minimize_tray(self):
        self.settings.minimize_to_tray = not self.settings.minimize_to_tray
        self._save_settings()
        self._update_settings_buttons()

    def _toggle_close_tray(self):
        # Kept only for compatibility with older UI integrations.
        # The close button must always hide to tray in v1.5.4+.
        self.settings.close_to_tray = True
        self._save_settings()
        self._update_settings_buttons()

    def _update_settings_buttons(self):
        """Redraw switch states from saved values, including cancelled actions."""
        for name, value in (("minimize_tray_switch", self.settings.minimize_to_tray),
                            ("bots_switch", self.settings.show_bots),
                            ("private_switch", self.settings.show_private)):
            widget = getattr(self, name, None)
            if widget is not None and widget.winfo_exists():
                widget.set_state(value)
        switch = getattr(self, "startup_switch", None)
        if switch is not None and switch.winfo_exists():
            switch.set_state(startup_enabled() if os.name == "nt" else False,
                             enabled=os.name == "nt")

    def _change_theme(self, theme):
        if theme != self.settings.theme:
            self.settings.theme = theme
            self._save_settings()
            self._render()

    def _change_language(self, language):
        if language != self.settings.language:
            self.settings.language = language
            self._save_settings()
            self._render()
            self._sync_tray_status()

    def _choose_filter(self, key, label):
        self.filter_var.set(key)
        self.filter_display.set(label)
        self._populate_chats()

    def _on_filter_change(self):
        self.filter_var.set(self.filter_options.get(self.filter_display.get(), "all"))
        self._populate_chats()

    def _populate_chats(self):
        table = getattr(self, "chat_table", None)
        if table is None or not table.winfo_exists():
            return
        rows = filtered_dialogs(self.dialogs, self.settings, self.search_var.get(), self.filter_var.get())
        if self.last_chat_results:
            def current_status(d):
                ident = str(d["id"])
                if ident in self.settings.hidden:
                    return "hidden"
                previous = self.last_chat_results.get(ident)
                if (int(d.get("unread", 0)) > 0 or d.get("unread_mark")) and previous in ("already_read", "verified"):
                    return "new_unread"
                return previous
            rows = [dict(d, last_status=current_status(d)) for d in rows]
        elif self.settings.hidden:
            rows = [dict(d, last_status="hidden") if str(d["id"]) in self.settings.hidden else d for d in rows]
        self.visible_ids = [str(d["id"]) for d in rows]
        table.set_selected(self.settings.selected, self.settings.protected)
        table.set_rows(rows, preserve_offset=True)
        for ident in table._last_view_ids:
            if ident in self.avatar_paths:
                table.set_avatar(ident, self.avatar_paths[ident])
        self._update_counters()

    def _select_visible(self):
        if self.busy:
            return
        for ident in self.visible_ids:
            if ident not in self.settings.protected and ident not in self.settings.hidden:
                self.settings.selected.add(ident)
        self._save_settings()
        self._populate_chats()

    def _unselect_visible(self):
        if self.busy:
            return
        self.settings.selected.difference_update(self.visible_ids)
        self._save_settings()
        self._populate_chats()

    def _allowed(self):
        return self.settings.allowed_ids(self.dialogs)

    def _update_counters(self):
        if not self.authorized:
            return
        allowed = set(self._allowed())
        unread = sum(int(d["unread"]) for d in self.dialogs if d["id"] in allowed)
        state = getattr(self, "_dialog_sync_state", "ready")
        unknown = not self.dialogs and state in ("loading", "error")
        placeholder = "…" if state == "loading" else "?"
        selected_text = placeholder if unknown else human_number(len(allowed))
        unread_text = placeholder if unknown else human_number(unread)
        if hasattr(self, "metric_vars"):
            for var, value in zip(self.metric_vars, (selected_text, unread_text,
                                                   human_number(len(self.settings.protected)),
                                                   self.t("ВКЛ", "ON") if self.settings.auto_enabled else self.t("ВЫКЛ", "OFF"))):
                var.set(value)
        if hasattr(self, "hero_metric_var"):
            self.hero_metric_var.set(unread_text)
        if hasattr(self, "last_result_var"):
            self.last_result_var.set(self.last_result or self.t("Операций пока нет", "No activity yet"))
        if hasattr(self, "counter_var"):
            self.counter_var.set(self.t("Выбрано: ", "Selected: ") + selected_text +
                                 self.t("  ·  Непрочитано: ", "  ·  Unread: ") + unread_text)
        state = "normal" if (self.authorized and not self.busy and state == "ready") else "disabled"
        for name in ("hero_button", "manual_button"):
            if hasattr(self, name) and getattr(self, name).winfo_exists():
                getattr(self, name).configure(state=state)
        if hasattr(self, "refresh_button") and self.refresh_button.winfo_exists():
            self.refresh_button.configure(state="normal" if self.authorized and not self.busy else "disabled")

    def _manual_mark(self):
        if getattr(self, "_update_downloading", False):
            self._set_status(self.t("Подождите загрузки обновления.", "Please wait for the update download."))
            return
        if not self.authorized:
            messagebox.showinfo("FlipZero", self.t("Сначала подключите Telegram.", "Connect Telegram first."))
            return
        if self.busy:
            return
        if getattr(self, "_dialog_sync_state", "ready") != "ready":
            self._refresh()
            return
        remaining = max(0, int(getattr(self, "_telegram_cooldown_until", 0) - time.monotonic() + 0.999))
        if remaining:
            messagebox.showinfo("FlipZero", self.t(
                f"Telegram ограничил запросы. Повторите через {remaining // 60 + 1} мин. "
                "Приложение сохранит выбранные чаты.",
                f"Telegram is rate-limiting requests. Retry in {remaining // 60 + 1} min. "
                "Your selections are saved."))
            return
        ids = self._allowed()
        if not ids:
            messagebox.showinfo("FlipZero", self.t("Нет доступных выбранных чатов.", "No eligible chats selected."))
            return
        unread = sum(d["unread"] for d in self.dialogs if d["id"] in ids)
        msg = self.t(f"Отметить прочитанным {len(ids)} чатов?\nНепрочитано сейчас: {unread}.\n\n"
                     "Это изменит состояние сообщений и на других устройствах.",
                     f"Mark {len(ids)} chats as read?\nUnread count now: {unread}.\n\n"
                     "This also changes read status on your other devices.")
        if messagebox.askyesno("FlipZero", msg):
            self._mark(ids, automatic=False)

    def _mark(self, ids: list[str], automatic: bool):
        if self._start("mark_read", ids):
            self.last_mode = "auto" if automatic else "manual"
            if hasattr(self, "progress"):
                self.progress_group.pack(anchor="e", pady=(7, 0))
                self.progress.configure(maximum=max(1, len(ids)), value=0)
                self.progress_var.set(self.t("Подготовка...", "Preparing..."))
            self._set_status(self.t("Отмечаем прочитанным...", "Marking as read..."))
            self._log(self.t("АВТО", "AUTO") if automatic else self.t("ВРУЧНУЮ", "MANUAL") +
                      self.t(f": начата обработка {len(ids)} чатов", f": started {len(ids)} chats"),
                      mode=self.last_mode)

    def _toggle_auto(self):
        if not self.settings.auto_enabled:
            if not messagebox.askyesno("FlipZero", self.t(
                    "Включить автоотметку выбранных чатов?\n\n"
                    "FlipZero будет менять отметки без подтверждения по интервалу."
                    " Это касается всех выбранных и незащищённых чатов.",
                    "Enable automatic marking for selected chats?\n\n"
                    "FlipZero will change read state without confirmation on a schedule.")):
                return
        self.settings.auto_enabled = not self.settings.auto_enabled
        self.auto_var.set(self.settings.auto_enabled)
        self._save_settings()
        if self.settings.auto_enabled:
            self._schedule_next()
        else:
            self._cancel_auto()
        self._update_auto_button()
        self._update_counters()
        self._sync_tray_status()
        self._log(self.t("Автоматизация: ", "Automation: ") +
                  (self.t("включена", "enabled") if self.settings.auto_enabled else self.t("выключена", "disabled")))

    def _update_auto_button(self):
        if hasattr(self, "auto_button"):
            on = self.settings.auto_enabled
            self.auto_button.configure(text=self.t("Включено  ●", "Enabled  ●") if on else
                                       self.t("Выключено  ○", "Disabled  ○"),
                                       bg=self.p["green"] if on else self.p["elevated"],
                                       fg="#FFFFFF" if on else self.p["text"])

    def _interval_changed(self, *_):
        try:
            val = int(self.interval_var.get())
        except ValueError:
            return
        if val not in INTERVALS:
            return
        if self.settings.interval_minutes != val:
            self.settings.interval_minutes = val
            self._save_settings()
            if self.settings.auto_enabled:
                self._schedule_next()

    def _toggle_private(self):
        enabled = not self.settings.show_private
        if enabled and not messagebox.askyesno("FlipZero", self.t(
                "Личные переписки могут отправлять собеседнику отметку о прочтении.\n"
                "Разрешить их отображение и ручной выбор?",
                "Private conversations may send read receipts to other people.\n"
                "Allow showing and selecting private chats?")):
            return
        self.settings.show_private = enabled
        self.private_var.set(enabled)
        self._save_settings()
        self._update_settings_buttons()
        self._populate_chats()
        self._update_counters()

    def _toggle_bots(self):
        self.settings.show_bots = not self.settings.show_bots
        self.bots_var.set(self.settings.show_bots)
        self._save_settings()
        self._update_settings_buttons()
        self._populate_chats()
        self._update_counters()

    def _toggle_startup(self):
        try:
            set_startup(not startup_enabled())
            self._update_settings_buttons()
        except Exception:
            messagebox.showerror("FlipZero", self.t("Не удалось изменить автозапуск Windows.",
                                                    "Failed to change Windows startup."))

    def _schedule_next(self):
        self.auto_deadline = time.monotonic() + self.settings.interval_minutes * 60
        self._update_auto_status()

    def _cancel_auto(self):
        self.auto_deadline = None
        self._update_auto_status()

    def _update_auto_status(self):
        if not hasattr(self, "auto_status_var"):
            return
        if not self.settings.auto_enabled:
            self.auto_status_var.set(self.t("Автоматизация выключена", "Automation disabled"))
        elif not self.authorized:
            self.auto_status_var.set(self.t("Ожидание подключения Telegram", "Waiting for connection"))
        elif getattr(self, "_dialog_sync_state", "ready") != "ready":
            self.auto_status_var.set(self.t("Ожидание списка Telegram", "Waiting for Telegram chat list"))
        elif self.auto_deadline is None:
            self.auto_status_var.set(self.t("Ожидание запуска", "Waiting for scheduled run"))
        else:
            remaining = max(0, int(self.auto_deadline - time.monotonic()))
            cooled = time.monotonic() < getattr(self, "_telegram_cooldown_until", 0)
            prefix = self.t("Пауза Telegram: ", "Telegram cooldown: ") if cooled else self.t(
                "Следующая обработка через ", "Next run in ")
            self.auto_status_var.set(prefix + f"{remaining // 60}m {remaining % 60:02d}s")

    def _toggle_analytics(self):
        enabled = not self.settings.analytics_enabled
        if enabled and not messagebox.askyesno("FlipZero", self.t(
                "Разрешить отправку обезличенной технической статистики на manycms.ru?\n\n"
                "Передаются случайный ID установки, версия программы, запуски и факт обработки (вручную/авто, с замечаниями или нет). "
                "Названия, сообщения, номера и ID Telegram не передаются.\n\n"
                "Данные хранятся до 90 дней. Можно отключить в любой момент.",
                "Allow anonymous technical usage statistics to manycms.ru?\n\n"
                "Sends a random installation ID, app version, launches and mark-read passes (manual/auto, issues). "
                "Never sends Telegram data. Retained for up to 90 days. You can opt out any time.")):
            return
        self.settings.analytics_enabled = enabled
        self._save_settings()
        self.pulse.change_consent(enabled)
        widget = getattr(self, "analytics_switch", None)
        if widget is not None and widget.winfo_exists():
            widget.set_state(enabled)

    def _toggle_update_checks(self):
        self.settings.check_updates_automatically = not self.settings.check_updates_automatically
        self._save_settings()
        switch = getattr(self, "update_switch", None)
        if switch is not None and switch.winfo_exists():
            switch.set_state(self.settings.check_updates_automatically)

    def _check_updates_automatically(self):
        if not self._closed and self.settings.check_updates_automatically:
            self._check_updates(manual=False)

    def _check_updates(self, manual=False):
        if self._closed or getattr(self, "_update_checking", False) or getattr(self, "_update_downloading", False):
            return
        self._update_checking = True
        self.update_status_var.set(self.t("Проверяем новую версию...", "Checking for updates..."))
        def worker():
            try:
                manifest = check_for_update(APP_VERSION)
                self.update_events.put(("checked", manifest, manual))
            except Exception as exc:
                self.update_events.put(("check_error", str(exc), manual))
        threading.Thread(target=worker, daemon=True, name="FlipZeroUpdateCheck").start()

    def _poll_update_events(self):
        events = getattr(self, "update_events", None)
        if events is None:
            return
        try:
            while True:
                kind, value, manual = events.get_nowait()
                if kind in ("checked", "check_error"):
                    self._update_checking = False
                if kind == "check_error":
                    self.update_status_var.set(self.t("Не удалось проверить обновления. Попробуйте позже.",
                                                       "Could not check for updates. Try again later."))
                    if manual:
                        messagebox.showwarning("FlipZero", self.update_status_var.get())
                elif kind == "checked":
                    if value is None:
                        self.update_status_var.set(self.t("Новых версий не найдено", "No newer versions found"))
                        if manual:
                            messagebox.showinfo("FlipZero", self.update_status_var.get())
                    else:
                        self._update_manifest = value
                        self.update_status_var.set(self.t("Доступна версия ", "Version available: ") + value["version"])
                        if not manual and value["version"] == self.settings.skipped_update_version:
                            continue
                        if self.busy:  # don't interrupt processing Telegram messages
                            self.root.after(60000, lambda: self._show_update_if_idle(value))
                        else:
                            self._show_update_dialog(value)
                elif kind == "download_ready":
                    if self.busy:
                        self.update_status_var.set(self.t("Ждём завершения обработки Telegram...",
                                                           "Waiting for Telegram processing..."))
                        self.root.after(5000, lambda v=value: self.update_events.put(("download_ready", v, False)))
                        continue
                    self._update_downloading = False
                    try:
                        start_install(value, self._update_manifest["sha256"])
                    except (UpdateError, OSError) as exc:
                        self.update_status_var.set(self.t("Не удалось начать установку", "Cannot start installation"))
                        messagebox.showerror("FlipZero", str(exc))
                    else:
                        self._quit_application()
                elif kind == "download_error":
                    self._update_downloading = False
                    self.update_status_var.set(self.t("Обновление не скачалось", "Update download failed"))
                    messagebox.showwarning("FlipZero", str(value))
                elif kind == "download_progress":
                    self.update_status_var.set(self.t("Скачиваем обновление: ", "Downloading update: ") + str(value) + "%")
        except queue.Empty:
            pass

    def _show_update_if_idle(self, manifest):
        if self._closed:
            return
        if self.busy:
            self.root.after(60000, lambda: self._show_update_if_idle(manifest))
        else:
            self._show_update_dialog(manifest)

    def _show_update_dialog(self, manifest):
        if self._closed:
            return
        if getattr(self, "_tray_hidden", False):
            self._restore_from_tray()
        choice = update_dialog(self.root, self.p, APP_VERSION, manifest, text_ru=self.settings.language == "ru")
        if choice == "skip":
            self.settings.skipped_update_version = manifest["version"]
            self._save_settings()
        elif choice == "install":
            self._download_update(manifest)

    def _download_update(self, manifest):
        if self.busy:
            messagebox.showinfo("FlipZero", self.t(
                "Сначала дождитесь завершения обработки Telegram.",
                "Please finish processing Telegram messages first."))
            return
        if not can_install():
            messagebox.showinfo("FlipZero", self.t(
                "Установка обновлений доступна в Windows-версии с FlipZeroUpdater.exe."
                " Сборку из исходников обновляйте вручную.",
                "Install updates from the Windows build with FlipZeroUpdater.exe."
                " Source installations must be updated manually."))
            return
        if self._update_downloading:
            return
        self._update_downloading = True
        self._update_manifest = manifest
        def worker():
            try:
                def progress(done, total):
                    self.update_events.put(("download_progress", int(100 * done / max(1, total)), False))
                package = download_package(manifest, data_dir() / "updates", progress=progress)
                self.update_events.put(("download_ready", package, False))
            except Exception as exc:
                self.update_events.put(("download_error", str(exc), False))
        threading.Thread(target=worker, daemon=True, name="FlipZeroUpdateDownload").start()

    def _save_settings(self):
        try:
            self.settings_store.save(self.settings)
        except OSError:
            self._set_status(self.t("Не удалось сохранить настройки", "Cannot save settings"))
            messagebox.showerror("FlipZero", self.t("Ошибка сохранения настроек", "Settings save error"))

    def _log(self, message, *, mode="info"):
        try:
            self.history.append(message, mode=mode)
        except OSError:
            self._set_status(self.t("Ошибка записи локального журнала", "Could not write local activity log"))
        if hasattr(self, "log_widget") and self.log_widget.winfo_exists():
            self._show_log_entries()

    def _change_log_filter(self, key):
        if key not in {"all", "errors", "results"}:
            return
        self.log_filter = key
        self._update_log_filter_buttons()
        self._show_log_entries()

    def _update_log_filter_buttons(self):
        for key, button in getattr(self, "log_filter_buttons", {}).items():
            active = key == self.log_filter
            button.configure(bg=self.p["primary"] if active else self.p["elevated"],
                             fg="#FFFFFF" if active else self.p["muted"],
                             activebackground=self.p["primary"] if active else self.p["elevated"])

    def _show_log_entries(self):
        panel = getattr(self, "log_panel", None)
        if panel is None or not panel.winfo_exists():
            return
        rows = self.history.read()
        if getattr(self, "log_filter", "all") != "all":
            from .log_view import categorize
            selected_kind = "error" if self.log_filter == "errors" else "result"
            rows = [record for record in rows if categorize(record) == selected_kind]
        panel.set_entries(rows)

    def _clear_logs(self):
        if not messagebox.askyesno("FlipZero", self.t("Очистить локальный журнал?", "Clear local activity history?")):
            return
        try:
            self.history.clear()
            self._show_log_entries()
        except OSError:
            messagebox.showerror("FlipZero", self.t("Не удалось очистить журнал", "Could not clear history"))

    def _export_logs(self):
        output = filedialog.asksaveasfilename(title="FlipZero", defaultextension=".txt",
                                               filetypes=[("Text", "*.txt")],
                                               initialfile=export_filename())
        if not output:
            return
        try:
            rows = self.history.read_all() if hasattr(self.history, "read_all") else self.history.read()
            with open(output, "w", encoding="utf-8-sig") as file:
                for entry in reversed(rows):
                    file.write(f"[{entry.get('time', '')}] {entry.get('message', '')}\n")
        except OSError:
            messagebox.showerror("FlipZero", self.t("Не удалось экспортировать журнал", "Log export failed"))

    def _open_data_folder(self):
        folder = self.settings_store.path.parent
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(folder))
        else:
            self._set_status(str(folder))

    def _set_status(self, message):
        self.status_var.set(message)

    def _open_connection_settings(self):
        if self.busy and self.busy != "connect":
            self._set_status(self.t("Дождитесь завершения текущей операции.", "Another operation is running."))
            return
        panel = getattr(self, "connection_dialog", None)
        if panel is not None and not panel.closed and panel.window.winfo_exists():
            panel.window.lift()
            panel.window.focus_force()
            return
        self.connection_dialog = ConnectionDialog(self)

    def _autoconnect(self):
        try:
            saved = self.secret_store.load()
        except Exception:
            self._set_tray_connection('error', 'session_error')
            self._set_status(self.t("Не удалось расшифровать локальную сессию.",
                                    "Cannot decrypt local session."))
            return
        self.api_id_var.set(saved.get("api_id", ""))
        self.api_hash_var.set(saved.get("api_hash", ""))
        if self.busy or self.authorized:
            return
        if saved.get("session") and saved.get("api_id") and saved.get("api_hash"):
            if not ConnectionStore().configured():
                self._open_connection_settings()
            else:
                self._connect()

    def _retry_saved_connection(self):
        if not getattr(self, "_connection_retry_pending", False):
            return False
        self._connection_retry_pending = False
        self._clear_busy()
        self._connect()
        return True

    def _update_connect_button(self):
        button = getattr(self, 'connect_button', None)
        if button is not None and button.winfo_exists():
            button.configure(text=self.t("Остановить", "Stop") if getattr(self, 'busy', '') == 'connect'
                             else self.t("Подключиться", "Connect"))

    def _stop_connection(self):
        self._connection_retry_pending = False
        stop = getattr(self, '_connection_stop', None)
        if stop is not None:
            stop.set()
        self._set_status(self.t("Остановка подключения...", "Stopping connection..."))

    def _set_busy(self, operation):
        self.busy = operation
        self._update_connect_button()
        self._update_counters()
        self._sync_tray_status()

    def _clear_busy(self):
        self.busy = ""
        self._connection_stop = None
        self._update_connect_button()
        self._update_counters()
        self._sync_tray_status()

    def _start(self, operation, *args):
        if self.busy:
            return False
        if operation in ("mark_read", "force_mark_one", "list_dialogs", "leave_dialog", "connect", "logout"):
            # A full snapshot or mark operation supersedes an in-flight read-only
            # counter refresh. Discard responses from the older generation.
            self._unread_refresh_generation += 1
            self._unread_refresh_busy = False
            self._next_unread_refresh = time.monotonic() + 60
        self._set_busy(operation)
        self.worker.submit(operation, *args)
        return True

    def _connect(self):
        if getattr(self, 'busy', '') == 'connect':
            self._stop_connection()
            return False
        if not ConnectionStore().configured():
            self._open_connection_settings()
            return
        api_id = sanitize_credential(self.api_id_var.get())
        api_hash = sanitize_credential(self.api_hash_var.get())
        self.api_id_var.set(api_id)
        self.api_hash_var.set(api_hash)
        if not api_id.isdigit() or int(api_id) <= 0 or not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
            messagebox.showerror("FlipZero", self.t("Введите API ID и API Hash (32 шестнадцатеричных символа).",
                                                     "Enter a valid API ID and API Hash (32 hex characters)."))
            return
        try:
            self.secret_store.save_credentials(api_id, api_hash)
        except Exception:
            messagebox.showerror("FlipZero", self.t("Не удалось защитить ключи Windows DPAPI.",
                                                     "Failed to secure keys with Windows DPAPI."))
            return
        # No new worker operation while the old one is active. The event is
        # checked by the async selector, which awaits cancellation/cleanup.
        stop = threading.Event()
        if self._start("connect", int(api_id), api_hash, stop):
            self._connection_stop = stop
            self._set_tray_connection('connecting')
            self._set_status(self.t("Подключение к Telegram...", "Connecting to Telegram..."))
            return True
        return False

    def _delivery_text(self, result):
        names = {
            "telegram": self.t("Код отправлен в служебный чат «Telegram» на другом устройстве.",
                               "Code was sent to the Telegram service chat on another device."),
            "sms": self.t("Telegram выбрал SMS на указанный номер.", "Telegram selected SMS delivery to your phone."),
            "email": self.t("Telegram отправил код на почту, связанную с аккаунтом.",
                            "Telegram sent the code to your account email."),
            "email_setup": self.t("Telegram требует подтвердить электронную почту. Попробуйте QR-вход.",
                                  "Telegram requires email verification. Try QR login."),
            "fragment": self.t("Telegram направил код через Fragment.", "Telegram selected Fragment delivery."),
            "call": self.t("Telegram выбрал звонок на указанный номер.", "Telegram selected a phone call."),
            "official_mobile": self.t("Telegram требует подтверждения через официальное мобильное приложение. Используйте QR.",
                                      "Telegram requires verification in the official mobile app. Use QR."),
            "unknown": self.t("Telegram принял запрос, но способ доставки неизвестен. Проверьте приложение и почту.",
                              "Telegram accepted the request, delivery channel unknown. Check app and email."),
        }
        return names.get(result.get("delivery", "unknown"), names["unknown"])

    def _start_qr_login(self):
        if self.login_stage < 1 or not self._start("qr_login"):
            return
        self._show_qr_dialog()
        self._set_status(self.t("Создаём QR-код для входа...", "Preparing Telegram login QR..."))

    def _show_qr_dialog(self):
        if not hasattr(self, "qr_picture"):
            return
        self.qr_picture.configure(image="", text=self.t("Создаём QR...", "Generating QR..."))
        self.qr_picture.image = None
        self.qr_dialog_status.set(self.t("Ожидаем ответ Telegram...", "Waiting for Telegram..."))

    def _render_qr(self, url):
        # The temporary login token is rendered only in RAM, never saved to disk or logs.
        if not hasattr(self, "qr_picture"):
            return
        try:
            import qrcode
            from PIL import ImageTk
            qr = qrcode.QRCode(border=3, box_size=7, error_correction=qrcode.constants.ERROR_CORRECT_M)
            qr.add_data(url)
            qr.make(fit=True)
            image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
            image.thumbnail((240, 240))
            self.qr_image = ImageTk.PhotoImage(image, master=self.root)
            self.qr_picture.configure(image=self.qr_image, text="")
            self.qr_picture.image = self.qr_image
            self.qr_dialog_status.set(self.t("Отсканируйте код и подтвердите вход в Telegram. Код действует ограниченное время.",
                                             "Scan and approve this sign-in in Telegram. The code is valid for a limited time."))
        except (ImportError, tk.TclError):
            self.qr_dialog_status.set(self.t("Не удалось построить QR. Запустите install.bat.",
                                             "Cannot render QR. Run install.bat."))

    def _close_qr_dialog(self):
        if hasattr(self, "qr_picture"):
            try:
                self.qr_picture.configure(image="", text=self.t("Нажмите «Войти по QR», чтобы показать код прямо здесь.",
                                                                 "Click Use QR login to show the code here."))
                self.qr_picture.image = None
            except tk.TclError:
                pass
        if hasattr(self, "qr_dialog_status"):
            self.qr_dialog_status.set(self.t("Android: Telegram → Настройки → Устройства → Подключить устройство.",
                                             "Android: Telegram → Settings → Devices → Link Desktop Device."))
        self.qr_dialog = None
        self.qr_image = None

    def _qr_outcome(self, message):
        self._close_qr_dialog()
        if hasattr(self, "qr_dialog_status"):
            self.qr_dialog_status.set(message)
        self._set_status(message)

    def _cancel_qr_login(self):
        self.worker.cancel_qr()
        self._close_qr_dialog()
        self._set_status(self.t("QR-вход отменён", "QR login cancelled"))

    def _request_code(self):
        if self._start("request_code", self.phone_var.get().strip()):
            self._set_status(self.t("Запрашиваем код...", "Requesting code..."))

    def _sign_in_code(self):
        if self._start("sign_in_code", self.code_var.get().strip()):
            self.code_var.set("")

    def _sign_in_password(self):
        if self._start("sign_in_password", self.password_var.get()):
            self.password_var.set("")

    def _reset_session(self):
        if not messagebox.askyesno("FlipZero", self.t(
                "Удалить локальную сессию? Другие клиенты Telegram не затрагиваются.\n"
                "Потребуется перезапуск FlipZero.",
                "Remove this app's local session? Other Telegram clients are not affected.\n"
                "FlipZero must be restarted.")):
            return
        if self.busy:
            return
        try:
            self.secret_store.clear_session()
            self._set_tray_connection('disconnected', 'auth_required')
            self._set_status(self.t("Сессия удалена. Перезапустите FlipZero.",
                                    "Session cleared. Restart FlipZero."))
            messagebox.showinfo("FlipZero", self.t("Перезапустите программу для нового входа.",
                                                   "Restart the app to sign in again."))
        except Exception:
            messagebox.showerror("FlipZero", self.t("Ошибка сброса сессии", "Session reset failed"))

    def _session_failure(self, event):
        # Can arrive from a foreground operation, background counts, avatars,
        # or the tray heartbeat. Do not clear another operation's busy flag.
        self.authorized = False
        self.account_name = ""
        self.login_stage = 0
        self.auto_deadline = None
        self._dialog_retry_at = None
        self._connection_retry_pending = False
        self._dialog_sync_state = 'idle'
        self._unread_refresh_generation += 1
        self._unread_refresh_busy = False
        self.dialogs = []
        self.avatar_paths.clear()
        self.avatar_requested.clear()
        self.avatar_batch_busy = False
        self.last_chat_results.clear()
        self.last_topic_results.clear()
        panel = getattr(self, "diagnostics_window", None)
        if panel is not None and panel.winfo_exists():
            panel._close()
        self._diag_mark_pending_id = None
        self._close_qr_dialog()
        self._render()
        if event.get('restart_required') or event['kind'] == 'session_blocked':
            message = self.t("Старое соединение не закрыто. Выйдите из FlipZero через трей и запустите снова.",
                             "Previous connection did not close. Exit FlipZero from the tray and restart.")
        elif event.get('storage_error'):
            message = self.t("Не удалось очистить недействительную сессию. Нажмите «Подключиться», чтобы повторить сброс.",
                             "Could not clear the invalid session. Click Connect to retry the reset.")
        elif event.get('duplicated'):
            message = self.t("Telegram аннулировал сессию (AuthKeyDuplicatedError). Нажмите «Подключиться» и войдите заново.",
                             "Telegram invalidated the session (AuthKeyDuplicatedError). Click Connect and sign in again.")
        else:
            message = self.t("Telegram аннулировал сессию. Нажмите «Подключиться» и войдите заново.",
                             "Telegram invalidated the session. Click Connect and sign in again.")
        self._session_failure_message = message
        self._set_status(message)
        self._log(message, mode="error")
        panel = getattr(self, 'connection_dialog', None)
        if panel is not None and not panel.closed:
            panel.connection_finished(error=message)

    def _update_dialog_sync_footer(self):
        state = getattr(self, "_dialog_sync_state", "ready")
        connection = getattr(self, '_tray_connection_state', '')
        if connection == 'error' and getattr(self, '_tray_connection_detail', '') == 'auth_lost':
            ru, en, color = "Telegram: требуется повторный вход", "Telegram: sign-in required", "muted"
        elif connection == 'error' and getattr(self, '_tray_connection_detail', '') == 'restart_required':
            ru, en, color = "Telegram: требуется перезапуск FlipZero", "Telegram: restart FlipZero", "muted"
        elif connection == 'error':
            ru, en, color = "Telegram: ошибка соединения", "Telegram: connection error", "muted"
        elif connection == 'connecting' and state != 'loading':
            ru, en, color = "Telegram: подключение…", "Telegram: connecting…", "muted"
        elif not self.authorized:
            ru, en, color = "Telegram: не подключён", "Telegram: disconnected", "muted"
        elif state == "loading":
            ru, en, color = "Telegram: загрузка списка", "Telegram: loading chats", "muted"
        elif state == "error":
            ru, en, color = "Telegram: список не обновлён", "Telegram: chats not refreshed", "muted"
        else:
            ru, en, color = "Telegram: подключён", "Telegram: connected", "green"
        var = getattr(self, "footer_connection_var", None)
        if var is not None:
            var.set(self.t(ru, en))
        label = getattr(self, "footer_connection_label", None)
        if label is not None and label.winfo_exists():
            label.configure(fg=self.p[color])

    def _set_dialog_sync_state(self, state):
        self._dialog_sync_state = state
        self._update_dialog_sync_footer()
        self._update_counters()

    def _authorized(self, name):
        self._dialog_sync_state = "loading"
        self._dialog_retry_at = None
        self.authorized = True
        self.account_name = name
        self.page = "dashboard"
        self._render()
        self._set_status(self.t("Авторизация успешна. Обновляем список...", "Connected. Fetching chats..."))
        if self.settings.auto_enabled:
            self._schedule_next()
        self._refresh()

    def _refresh(self):
        if self._start("list_dialogs"):
            self._dialog_retry_at = None
            self._set_dialog_sync_state("loading")
            self._set_status(self.t("Обновляем список каналов и чатов...", "Loading chats and channels..."))

    def _set_dialogs(self, dialogs):
        self.dialogs = dialogs
        panel = getattr(self, "diagnostics_window", None)
        if panel is not None and panel.winfo_exists():
            panel.update_dialogs(dialogs)
            panel.set_exclusions(getattr(self.settings, "protected", set()),
                                 getattr(self.settings, "hidden", set()))
        self._next_unread_refresh = time.monotonic() + 60
        self.unread_sync_var.set(self.t("Список Telegram: ", "Telegram snapshot: ") +
                                 datetime.now().strftime("%H:%M:%S"))
        self._populate_chats()
        self._update_counters()

    def _logout(self):
        if not messagebox.askyesno("FlipZero", self.t(
                "Выйти из аккаунта в FlipZero? В остальных клиентах вход сохранится.",
                "Log out from FlipZero? Other Telegram sessions stay active.")):
            return
        if self._start("logout"):
            self._cancel_auto()

    def _poll(self):
        if self._closed:
            return
        self._poll_tray_events()
        self._poll_update_events()
        self.pulse.heartbeat_if_due()
        if self._closed:  # An update installer may have closed the main window.
            return
        if self._closed:  # A tray Exit command may have destroyed the Tk root.
            return
        if time.monotonic() >= getattr(self, "_next_history_cleanup", float("inf")):
            self._next_history_cleanup = time.monotonic() + 24 * 3600
            try:
                self.history.cleanup(self.settings.log_retention_days)
            except OSError:
                self._set_status(self.t("Ошибка автоочистки журнала", "Journal cleanup failed"))
        try:
            while True:
                event = self.events.get_nowait()
                kind = event.get("kind")
                if kind == 'connection_state':
                    self._set_tray_connection(event['state'], event.get('detail', ''))
                elif kind in ('session_invalidated', 'session_blocked'):
                    self._session_failure(event)
                elif kind == 'connection_cooldown':
                    self._telegram_cooldown_until = max(
                        getattr(self, '_telegram_cooldown_until', 0.0),
                        time.monotonic() + max(0, int(event.get('seconds', 0))))
                elif kind == "connection_status":
                    self._set_status(event["message"])
                    panel = getattr(self, "connection_dialog", None)
                    if panel is not None and not panel.closed and panel.testing:
                        panel.status.set(event["message"])
                        if getattr(panel,"scan_window",None) is not None and panel.scan_window.winfo_exists() and not panel.scan_stop.is_set():
                            panel.scan_status.set(event["message"])
                elif kind == "proxy_scan_row":
                    panel=getattr(self,"connection_dialog",None)
                    if panel is not None and not panel.closed:
                        panel.scan_row(event["item"])
                elif kind == "progress":
                    if hasattr(self, "progress"):
                        self.progress.configure(maximum=max(1, event["total"]), value=event["index"])
                        self.progress_var.set(self.t(
                            f'Обработано: {event["index"]} из {event["total"]}',
                            f'Progress: {event["index"]} of {event["total"]}'))
                elif kind in ("unread_counts", "unread_counts_error"):
                    if event.get("generation") == self._unread_refresh_generation:
                        self._unread_refresh_busy = False
                        if kind == "unread_counts" and not self.busy:
                            self._apply_unread_counts(event.get("counts", {}))
                        elif kind == "unread_counts_error":
                            self.unread_sync_var.set(self.t(
                                "Не удалось сверить счётчики: ", "Count sync failed: ") +
                                event.get("error", "Ошибка"))
                            self._next_unread_refresh = time.monotonic() + 120
                elif kind == "qr_ready":
                    if self.busy == "qr_login":
                        self._render_qr(event["url"])
                        self._set_status(self.t("QR готов. Подтвердите вход в Telegram.", "QR ready. Approve sign-in in Telegram."))
                elif kind == "avatar_ready":
                    ident = str(event.get("id", ""))
                    path = event.get("path")
                    if path:
                        self.avatar_paths[ident] = path
                        table = getattr(self, "chat_table", None)
                        if table is not None and table.winfo_exists():
                            table.set_avatar(ident, path)
                        panel = getattr(self, "diagnostics_window", None)
                        if panel is not None and panel.winfo_exists():
                            panel.update_avatar(ident, path)
                elif kind == "avatar_batch_done":
                    self.avatar_batch_busy = False
                    self._on_visible_avatar_ids(())
                elif kind == "error":
                    if event.get('auth_failure'):
                        self._clear_busy()
                        message = getattr(self, '_session_failure_message', event['error'])
                        self._set_status(message)
                        if event['operation'] in ('qr_login', 'sign_in_password'):
                            messagebox.showerror("FlipZero", message)
                        continue  # This is not a proxy/settings problem.
                    if event.get("operation") == "connect" and self._retry_saved_connection():
                        continue
                    if event.get("operation") == "scan_proxies":
                        self._clear_busy()
                        panel=getattr(self,"connection_dialog",None)
                        if panel is not None and not panel.closed:
                            panel.scan_result(error=event["error"])
                        self._set_status(event["error"])
                        continue
                    if event.get("operation") == "test_connection":
                        self._clear_busy()
                        panel = getattr(self, "connection_dialog", None)
                        if panel is not None and not panel.closed:
                            panel.result(error=event["error"])
                        self._set_status(event["error"])
                        continue
                    if event.get("operation") == "connect":
                        self.authorized = False
                        self.login_stage = 0
                        self.auto_deadline = None
                        self.account_name = ""
                        self._render()
                    if event.get("operation") == "mark_read" and getattr(self, "_diag_mark_pending_id", None):
                        panel = getattr(self, "diagnostics_window", None)
                        if panel is not None and panel.winfo_exists():
                            panel.set_processing(False)
                            panel.show_error(event.get("error", ""))
                        self._diag_mark_pending_id = None
                    if event.get("operation") == "inspect_dialog":
                        panel = getattr(self, "diagnostics_window", None)
                        if panel is not None and panel.winfo_exists():
                            panel.show_error(event.get("error", ""))
                    self._clear_busy()
                    if event.get("operation") == "list_dialogs":
                        self._set_dialog_sync_state("error")
                        if event.get("retryable"):
                            self._dialog_retry_at = time.monotonic() + 60
                        else:
                            self._dialog_retry_at = None
                    if event.get("operation") == "inspect_dialog":
                        self._set_status(self.t("Сверка не завершена: ", "Check incomplete: ") + event["error"])
                        self._log(self.t("Сверка: ", "Inspection: ") + event["error"], mode="sync")
                    else:
                        self._set_status(self.t("Ошибка: ", "Error: ") + event["error"])
                        self._log(event["operation"] + ": " + event["error"], mode="error")
                    if event["operation"] == "connect":
                        panel = getattr(self, "connection_dialog", None)
                        if panel is not None and not panel.closed and panel.window.winfo_exists():
                            panel.connection_finished(error=event["error"])
                        elif not getattr(self, "_tray_hidden", False):
                            self._open_connection_settings()
                            panel = getattr(self, "connection_dialog", None)
                            if panel is not None and not panel.closed:
                                panel.status.set(event["error"])
                    elif event["operation"] in ("request_code", "qr_login", "sign_in_code", "sign_in_password", "leave_dialog"):
                        if event["operation"] == "qr_login":
                            self._qr_outcome(event["error"])
                        messagebox.showerror("FlipZero", event["error"])
                    if event["operation"] == "list_dialogs" and self._dialog_retry_at is not None:
                        self._set_status(self.t("Нет ответа Telegram. Повтор через 60 сек. / ",
                                                "Telegram unavailable. Retry in 60 sec. / ") + event["error"])
                    if event["operation"] == "mark_read" and self.settings.auto_enabled:
                        self._schedule_next()
                    if event["operation"] in ("sign_in_code", "sign_in_password"):
                        self.password_var.set("")
                elif kind == "done":
                    if event.get("operation") == "connect" and self._retry_saved_connection():
                        continue
                    self._clear_busy()
                    self._on_done(event["operation"], event["result"])
        except queue.Empty:
            pass
        retry_at = getattr(self, "_dialog_retry_at", None)
        if (retry_at is not None and self.authorized and not self.busy
                and not getattr(self, "_update_downloading", False) and time.monotonic() >= retry_at):
            self._refresh()
        if (self.settings.auto_enabled and self.authorized and not self.busy
                and getattr(self, "_dialog_sync_state", "ready") == "ready"
                and not getattr(self, "_update_downloading", False) and self.auto_deadline is not None):
            if time.monotonic() >= self.auto_deadline:
                if time.monotonic() < getattr(self, "_telegram_cooldown_until", 0):
                    self.auto_deadline = self._telegram_cooldown_until
                else:
                    self._schedule_next()
                    ids = self._allowed()
                    if ids:
                        self._mark(ids, automatic=True)
        if (time.monotonic() >= self._next_unread_refresh and not self.busy
                and not self._unread_refresh_busy):
            self._begin_unread_refresh()
        self._maybe_check_tray_health()
        self._sync_tray_status()
        self._update_auto_status()
        self.root.after(500, self._poll)

    def _on_done(self, op, result):
        if op == "scan_proxies":
            panel=getattr(self,"connection_dialog",None)
            if panel is not None and not panel.closed:
                panel.scan_result(result=result)
            self._set_status("Proxy scan: "+result.get("label",""))
        elif op == "test_connection":
            panel = getattr(self, "connection_dialog", None)
            if panel is not None and not panel.closed:
                panel.result(result=result)
            self._set_status(self.t("Проверка Telegram завершена: ", "Telegram check completed: ") + result["label"])
        elif op == "connect":
            panel = getattr(self, 'connection_dialog', None)
            if panel is not None and not panel.closed:
                panel.connection_finished()
            if result["authorized"]:
                self._authorized(result["name"])
            else:
                self.authorized = False
                self.account_name = ""
                self.auto_deadline = None
                self.login_stage = 1
                self._render()
                self._set_status(self.t("Введите номер телефона", "Enter your phone number"))
        elif op == "request_code":
            if result.get("authorized"):
                self._authorized(result["name"])
                return
            self.login_stage = 2
            self.code_delivery_text = self._delivery_text(result)
            self._render()
            self._set_status(self.code_delivery_text)
        elif op == "qr_login":
            if result.get("authorized"):
                self._close_qr_dialog()
                self._authorized(result["name"])
            elif result.get("need_password"):
                self._close_qr_dialog()
                self.login_stage = 3
                self._render()
                self._set_status(self.t("QR подтверждён. Введите пароль 2FA.",
                                        "QR approved. Enter your 2FA password."))
            elif result.get("expired"):
                self._qr_outcome(self.t("Подтверждение QR не получено вовремя. Нажмите «Войти по QR» ещё раз.",
                                        "QR confirmation timed out. Click QR login again."))
            elif result.get("cancelled"):
                self._qr_outcome(self.t("QR-вход отменён", "QR login cancelled"))
            else:
                self._qr_outcome(self.t("Вход не подтверждён. Попробуйте снова.", "Sign-in not confirmed. Try again."))
        elif op == "sign_in_code":
            if result.get("need_password"):
                self.login_stage = 3
                self._render()
                self._set_status(self.t("Введите пароль 2FA", "Enter your 2FA password"))
            else:
                self._authorized(result["name"])
        elif op == "sign_in_password":
            self._authorized(result["name"])
        elif op == "list_dialogs":
            # Full server snapshot, not locally cached dialogs.
            dialogs = result["dialogs"] if isinstance(result, dict) else result
            excluded = result.get("excluded", {}) if isinstance(result, dict) else {}
            self._dialog_retry_at = None
            self._dialog_sync_state = "ready"
            self._set_dialogs(dialogs)
            self._update_dialog_sync_footer()
            excluded_count = sum(excluded.values())
            hidden_count = sum(str(d["id"]) in self.settings.hidden for d in dialogs)
            visible_count = len(dialogs) - hidden_count
            self._set_status(self.t(f"Доступных диалогов: {visible_count}; скрыто вручную: {hidden_count}; недействующих: {excluded_count}",
                                    f"Active chats: {visible_count}; hidden locally: {hidden_count}; inactive: {excluded_count}"))
            excluded_detail = ", ".join(f"{key}={value}" for key, value in sorted(excluded.items()) if value)
            self._log(self.t(f"Обновлено: {len(dialogs)} действующих; недействующих {excluded_count}; скрытых вручную {hidden_count}",
                             f"Refreshed: {len(dialogs)} active; inactive {excluded_count}; hidden locally {hidden_count}")
                      + (" [" + excluded_detail + "]" if excluded_detail else ""))
        elif op == "leave_dialog":
            ident = str(result["id"])
            if result.get("removed", True):
                self.dialogs = [d for d in self.dialogs if str(d["id"]) != ident]
                self.settings.selected.discard(ident)
                self.settings.protected.discard(ident)
                self.settings.hidden.discard(ident)
                self.last_chat_results.pop(ident, None)
                self.last_topic_results.pop(ident, None)
                self.avatar_paths.pop(ident, None)
                self.avatar_requested.discard(ident)
                self._save_settings()
                self._set_dialogs(self.dialogs)
                status = self.t("Изменения в Telegram выполнены: ",
                                "Telegram dialog updated: ") + str(result.get("name", ""))[:80]
            else:
                # Bot block succeeded but dialog removal failed: never pretend it was removed.
                self.settings.selected.discard(ident)
                self._save_settings()
                status = self.t("Бот заблокирован, но диалог не удалён: ",
                                "Bot blocked but dialog could not be removed: ") + str(result.get("error", ""))[:160]
                messagebox.showwarning("FlipZero", status)
                self._populate_chats()
            self._set_status(status)
            self._log(status)
        elif op == "inspect_dialog":
            self._show_dialog_diagnostics(result)
        elif op == "force_mark_one":
            ident = str(result["id"])
            verified = bool(result.get("verified"))
            new = result.get("unread")
            if new is not None:
                self._apply_unread_counts({ident: {"unread": new, "unread_mark": result.get("unread_mark", False)}})
            label = self.t("Сервер Telegram подтвердил 0 непрочитанных.",
                           "Telegram server confirmed zero unread.") if verified else self.t(
                           "Полного подтверждения нет. Проверьте канал повторно.",
                           "Not fully verified. Inspect the chat again.")
            self._log(self.t("Принудительная отметка: ", "Forced read: ") +
                      str(result.get("name", ident))[:80] + " | " + label,
                      mode="info" if verified else "error")
            messagebox.showinfo("FlipZero", label + self.t(
                "\nОбновите Telegram Web, чтобы проверить отображение там.",
                "\nRefresh Telegram Web to compare its displayed status."))
            self._set_status(label)
            if verified:
                self._record_last_pass(issues=False, mode="manual")
        elif op == "mark_read":
            for mismatch in result.get("preflight_mismatches", [])[:20]:
                self._log(self.t("Разница счётчиков перед обработкой: ",
                                 "Counter mismatch before run: ") +
                          mismatch.get("name", "")[:80] +
                          f' ({mismatch.get("snapshot")} -> {mismatch.get("server")})', mode="sync")
            if result.get("preflight_error"):
                self._log(self.t("Дополнительная сверка счётчиков не удалась: ",
                                 "Additional unread precheck failed: ") + result["preflight_error"], mode="error")
            new_outcomes = {str(k): v for k, v in result.get("outcomes", {}).items()}
            if getattr(self, "_diag_mark_pending_id", None):
                # Single-chat diagnostics should not erase last-run labels for
                # hundreds of other chats on the main screen.
                self.last_chat_results.update(new_outcomes)
            else:
                self.last_chat_results = new_outcomes
            for detail in result.get("forum_details", []):
                ident = str(detail.get("id"))
                self.last_topic_results[ident] = topic_outcome_labels(
                    detail.get("before_topics", []), detail.get("after_topics", []))
            panel = getattr(self, "diagnostics_window", None)
            if panel is not None and panel.winfo_exists():
                panel.last_topic_outcomes = dict(self.last_topic_results)
                panel.last_outcomes = dict(self.last_chat_results)
            self._set_dialogs(result["dialogs"])
            requested = int(result.get("requested", result["processed"] + result.get("skipped", 0)))
            attempted = int(result["processed"])
            verified = int(result.get("verified", attempted))
            already = int(result.get("already_read", result.get("skipped", 0)))
            missing = int(result.get("missing", 0))
            pending = int(result.get("pending", 0))
            remaining = result.get("remaining", [])
            forums_checked = int(result.get('forum_checked', 0))
            topics_cleared = int(result.get('forum_topics_cleared', 0))
            topics_remaining = int(result.get('forum_topics_remaining', 0))
            topic_uncertain = result.get('forum_topics_uncertain', [])
            verify_error = result.get("verification_error")
            issues = bool(result["errors"] or remaining or verify_error or missing or pending or topic_uncertain)
            issue_count = len(remaining) + len(result["errors"]) + missing + pending + int(bool(verify_error)) + len(topic_uncertain)
            for detail in result.get("missing_details", [])[:20]:
                self._log(self.t("Не найден в Telegram: ", "Missing from Telegram: ") +
                          detail.get("name", detail.get("id", "?")), mode="error")
            if result["errors"]:
                for error in result["errors"][:40]:
                    self._log(self.t("Ошибка: ", "Error: ") + error, mode="error")
            for dialog in remaining[:40]:
                detail = (f'{dialog["name"]}: {dialog["unread"]} непрочитанных'
                          if dialog.get("unread") is not None else f'{dialog["name"]}: не найден при проверке')
                self._log(self.t("Осталось: ", "Remaining: ") + detail, mode="error")
            if forums_checked:
                self._log(self.t(f'Темы групп: проверено форум-групп {forums_checked}; '
                                 f'отмечено тем {topics_cleared}; осталось непрочитанных тем {topics_remaining}.',
                                 f'Forum topics: checked {forums_checked} forums; '
                                 f'cleared {topics_cleared} topics; remaining {topics_remaining}.'), mode="info")
            for detail in result.get('forum_details', [])[:25]:
                before = detail.get('before', {})
                after = detail.get('after', {})
                self._log(self.t('Темы группы: ', 'Group topics: ') + detail.get('name', '')[:70] +
                          self.t(f' · непрочитанных тем {before.get("unread_topics", "?")} → {after.get("unread_topics", "?")}',
                                 f' · unread topics {before.get("unread_topics", "?")} → {after.get("unread_topics", "?")}'),
                          mode='sync')
            for issue in topic_uncertain[:20]:
                self._log(self.t('Требует проверки: ', 'Needs review: ') + issue, mode='error')
            if verify_error:
                self._log(self.t("Проверка результата: ", "Verification: ") + verify_error, mode="error")
            if issues:
                self._set_status(self.t(
                    f'Проверка: подтверждено {verified} из {attempted}; замечаний {issue_count}. См. журнал.',
                    f'Verified {verified}/{attempted}; issues: {issue_count}. See log.'))
            else:
                self._set_status(self.t(
                    f'Готово: {verified} чатов подтверждено, {already} уже прочитано.',
                    f'Done: {verified} verified, {already} already read.'))
            when = datetime.now().strftime('%H:%M')
            mode_ru = 'Автоматически' if getattr(self, 'last_mode', '') == 'auto' else 'Вручную'
            mode_en = 'Automatic' if getattr(self, 'last_mode', '') == 'auto' else 'Manual'
            if pending and attempted == 0:
                status_ru = f'Проверка отложена: {pending} чатов'
                status_en = f'Check postponed: {pending} chats'
            elif issues:
                status_ru = f'Требуют внимания: {issue_count}'
                status_en = f'Need review: {issue_count}'
            else:
                status_ru = 'Готово, замечаний нет'
                status_en = 'Complete, no issues'
            topic_ru = (f'\nТемы групп: проверено {forums_checked}, очищено {topics_cleared}, осталось {topics_remaining}'
                        if forums_checked else '')
            topic_en = (f'\nGroup topics: checked {forums_checked}, cleared {topics_cleared}, remaining {topics_remaining}'
                        if forums_checked else '')
            self.last_result = self.t(
                f'{when} · {mode_ru}\nПроверено чатов: {requested}\n'
                f'Отмечено прочитанными: {verified}\nУже было прочитано: {already}'
                + topic_ru + f'\n{status_ru}',
                f'{when} · {mode_en}\nChats checked: {requested}\n'
                f'Marked as read: {verified}\nAlready read: {already}'
                + topic_en + f'\n{status_en}')
            self.last_run = datetime.now()
            if pass_completed(attempted, already):
                self._record_last_pass(issues=issues)
            if not issues:
                self._last_successful_check_at = self.last_run.strftime('%H:%M:%S')
            if getattr(self, '_last_successful_check_at', None):
                extra = self.t('\nПоследняя полная проверка: ', '\nLast complete check: ')
                self.last_result += extra + self._last_successful_check_at
            if already or missing or pending:
                self._log(self.t(
                    f"Причины: уже были прочитаны {already} (действий не нужно); "
                    f"не найдены в обновлённом списке {missing} (причина неизвестна); "
                    f"отложены/не обработаны {pending} (например, лимит Telegram).",
                    f"Reasons: already read {already} (no action needed); "
                    f"missing from refreshed list {missing} (cause unknown); "
                    f"pending/not processed {pending} (e.g. Telegram rate limit)."), mode="info")
            # A zero remainder is NOT a result when the entire run was blocked.
            remaining_ru = (f"не проверено (отложены {pending} чатов)" if pending
                            else str(len(remaining)))
            remaining_en = (f"unknown ({pending} chats pending)" if pending
                            else str(len(remaining)))
            self._log(self.t(
                f'Результат: выбрано {requested}, запросов {attempted}, подтверждено {verified}, '
                f'уже прочитано {already}, не найдены {missing}, не обработаны {pending}, '
                f'остаток непрочитанных: {remaining_ru}, ошибок {len(result["errors"])}',
                f'Result: selected {requested}, requested {attempted}, verified {verified}, '
                f'already read {already}, missing {missing}, pending {pending}, '
                f'unread remainder: {remaining_en}, errors {len(result["errors"])}'),
                mode=getattr(self, "last_mode", "info"))
            if hasattr(self, "progress_var"):
                self.progress_var.set(self.t(f'Проверено: {verified}/{attempted}',
                                             f'Verified: {verified}/{attempted}'))
            self._update_counters()
            wait = max(int(result.get("cooldown_seconds", 0)),
                       int(result.get("flood_wait_seconds", 0)))
            if wait:
                self._telegram_cooldown_until = max(
                    self._telegram_cooldown_until, time.monotonic() + wait)
                self._next_unread_refresh = max(self._next_unread_refresh,
                                                self._telegram_cooldown_until + 10)
                self._log(self.t(
                    f"Пауза Telegram: около {max(1, (wait + 59) // 60)} мин. Запросы временно остановлены.",
                    f"Telegram cooldown: ~{max(1, (wait + 59) // 60)} min. Requests paused."), mode="error")
            if self.settings.auto_enabled:
                self._schedule_next()
                if wait:
                    self.auto_deadline = max(self.auto_deadline, self._telegram_cooldown_until)
            # An explicit mark from the diagnostics panel must be followed by
            # a new read-only snapshot. Never treat a prior report as current.
            pending_id = getattr(self, "_diag_mark_pending_id", None)
            if pending_id:
                self._diag_mark_pending_id = None
                self.root.after(650, lambda ident=pending_id: self._recheck_after_diag_mark(ident))
        elif op == "logout":
            self._telegram_cooldown_until = 0.0
            self.authorized = False
            self._dialog_retry_at = None
            self._dialog_sync_state = "idle"
            self.dialogs = []
            self.avatar_paths.clear()
            self.avatar_requested.clear()
            self.last_chat_results.clear()
            self.last_topic_results.clear()
            panel = getattr(self, "diagnostics_window", None)
            if panel is not None and panel.winfo_exists():
                panel._close()
            self.avatar_batch_busy = False
            self.login_stage = 0
            self.account_name = ""
            self.auto_deadline = None
            self._render()
            self._set_status(self.t("Вы вышли из аккаунта FlipZero", "Signed out of FlipZero"))
            self._log(self.t("Выход из Telegram", "Telegram logout"))

    def _on_window_unmap(self, event):
        if event.widget is not self.root or self._closed or self._tray_hidden:
            return
        if not self.settings.minimize_to_tray:
            return
        # Defer until the window manager has actually set the iconic state.
        self.root.after_idle(self._maybe_minimized)

    def _maybe_minimized(self):
        if self._closed or self._tray_hidden or not self.settings.minimize_to_tray:
            return
        try:
            if self.root.state() == "iconic":
                self._hide_to_tray()
        except tk.TclError:
            pass

    def _set_tray_connection(self, state, detail=''):
        self._tray_connection_state = state
        self._tray_connection_detail = detail
        if state == 'connected':
            self._next_tray_health = time.monotonic() + 90
        self._sync_tray_status()
        self._update_dialog_sync_footer()

    def _sync_tray_status(self):
        tray = getattr(self, 'tray', None)
        update = getattr(tray, 'set_status', None)
        if not callable(update):
            return
        update(getattr(self, '_tray_connection_state', 'disconnected'),
               detail=getattr(self, '_tray_connection_detail', ''),
               language=self.settings.language,
               activity=getattr(self, 'busy', ''),
               automation=self.settings.auto_enabled,
               paused=time.monotonic() < getattr(self, '_telegram_cooldown_until', 0.0))

    def _maybe_check_tray_health(self):
        # Even with auto-mark disabled and no selected chats, the tray needs
        # a real liveness signal. Keep it independent of the UI's busy state.
        now = time.monotonic()
        if (not self.authorized or self.busy or getattr(self, '_unread_refresh_busy', False)
                or getattr(self, '_update_downloading', False)
                or now < getattr(self, '_telegram_cooldown_until', 0.0)
                or now < getattr(self, '_next_tray_health', float('inf'))):
            return
        self._next_tray_health = now + 90
        request = getattr(self.worker, 'request_connection_health', None)
        if callable(request):
            request()

    def _ensure_tray(self) -> bool:
        """Start one persistent icon; never hide a window without one."""
        tray = getattr(self, "tray", None)
        if tray is None:
            return False
        self._sync_tray_status()
        started = tray.start(resource_file("FlipZero-256.png"), self.settings.language)
        if not started:
            self._tray_ready = False
        return bool(started)

    def _hide_to_tray(self):
        if self._closed or self._tray_hidden:
            return
        if not self._ensure_tray():
            messagebox.showerror("FlipZero", self.t(
                "Системный трей недоступен. Проверьте установку зависимостей через install.bat.",
                "System tray unavailable. Please run install.bat."))
            return
        self._tray_hidden = True
        self.root.withdraw()

    def _restore_from_tray(self):
        self._tray_hidden = False
        try:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

    def _poll_tray_events(self):
        events = getattr(self, "tray_events", None)
        if events is None:
            return
        try:
            while True:
                kind, details = events.get_nowait()
                if kind == "tray_ready":
                    self._tray_ready = True
                elif kind == "tray_error":
                    self._tray_ready = False
                    # If user was working in a visible window, do not steal focus.
                    if self._tray_hidden:
                        self._restore_from_tray()
                    self._set_status(self.t("Сбой системного трея: ", "System tray error: ") + str(details))
                    tray = getattr(self, "tray", None)
                    if tray is not None:
                        tray.stop()
                elif kind == "tray_open":
                    self._restore_from_tray()
                elif kind == "tray_mark":
                    self._restore_from_tray()
                    if self.authorized:
                        self._show_page("chats")
                        self._manual_mark()  # Always asks for confirmation.
                elif kind == "tray_auto":
                    self._toggle_auto() if self.authorized else self._restore_from_tray()
                elif kind == "tray_exit":
                    if self.busy == "mark_read":
                        self._restore_from_tray()  # Ensure confirmation stays visible.
                    self._quit_application()
        except queue.Empty:
            pass

    def _on_close(self):
        # The X button always keeps FlipZero (and its automation) running.
        # Explicit Exit in the tray or Settings is the only complete shutdown.
        if not self._closed:
            self._hide_to_tray()

    def _quit_application(self):
        if self._closed:
            return
        if self.busy == "mark_read" and not messagebox.askyesno("FlipZero", self.t(
                "Идёт обработка чатов. При выходе она может прерваться. Закрыть?",
                "Marking chats is still in progress. Closing may interrupt it. Exit?")):
            return
        self._closed = True
        stop = getattr(self, '_connection_stop', None)
        if stop is not None:
            stop.set()
        self.worker.cancel_qr()
        self._close_qr_dialog()
        self.worker.shutdown()
        tray = getattr(self, "tray", None)
        if tray is not None:
            tray.stop()
        self.root.destroy()
