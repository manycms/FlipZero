"""Discoverable, read-only Telegram diagnostics UI for chats and forum topics.

All UI belongs to the Tk main thread. Telegram requests are delegated to CleanerUI.
The per-topic last-run label is derived from verified server values, never guessed.
"""
from __future__ import annotations

from datetime import datetime
import tkinter as tk
from .forum_topics import topic_outcome_labels

from .log_view import PillScrollbar
from .diagnostic_picker import DiagnosticChatPicker


def summarize_inspection(data: dict) -> dict:
    """Produce safe, human-readable labels for a fresh server snapshot."""
    topics = list(data.get("topic_details") or [])
    unread_topics = [t for t in topics if int(t.get("unread", 0)) > 0]
    server = data.get("server_unread")
    snapshot = data.get("snapshot_unread")
    is_forum = bool(data.get("is_forum"))
    return {
        "server": server,
        "snapshot": snapshot,
        "mismatch": server is not None and snapshot is not None and server != snapshot,
        "topics_total": len(topics) if is_forum and not data.get("topic_error") else None,
        "topics_unread": len(unread_topics) if is_forum and not data.get("topic_error") else None,
        "messages_unread": sum(int(t.get("unread", 0)) for t in unread_topics)
                            if is_forum and not data.get("topic_error") else None,
    }




class DiagnosticsWindow(tk.Toplevel):
    """Searchable chat picker with diagnostics and a topic table inside one window."""

    def __init__(self, master, palette: dict, *, language: str, dialogs: list[dict],
                 on_check, on_mark=None, avatar_paths=None, protected_ids=None, hidden_ids=None,
                 last_outcomes=None, last_topic_outcomes=None, on_close=None):
        super().__init__(master)
        self.p = palette
        self.language = language
        self.on_check = on_check
        self.on_mark = on_mark
        self.avatar_paths = avatar_paths or {}
        self.protected_ids = set(protected_ids or ())
        self.hidden_ids = set(hidden_ids or ())
        self.on_close = on_close
        self.dialogs = list(dialogs)
        self.last_outcomes = dict(last_outcomes or {})
        self.last_topic_outcomes = dict(last_topic_outcomes or {})
        self._visible: list[dict] = []
        self.current_id = None
        self.current_result = None
        self.topic_rows = []
        self.busy = False
        self.processing = False
        self.marked_for_recheck = None
        self.title(self.t("Диагностика Telegram - FlipZero", "Telegram diagnostics - FlipZero"))
        self.geometry("1080x690")
        self.minsize(850, 570)
        self.configure(bg=self.p["bg"])
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.search_var = tk.StringVar()
        self.only_forum = tk.BooleanVar(value=False)
        self.title_var = tk.StringVar(value=self.t("Выберите чат слева", "Select a chat on the left"))
        self.status_var = tk.StringVar(value=self.t("Проверка только читает счётчики. Сообщения не открываются.",
                                                   "Inspection only reads counters. It never opens messages."))
        self.server_var = tk.StringVar(value="-")
        self.snapshot_var = tk.StringVar(value="-")
        self.topics_var = tk.StringVar(value="-")
        self.unread_topics_var = tk.StringVar(value="-")
        self.meta_var = tk.StringVar(value="")
        self._build()
        self.search_var.trace_add("write", lambda *_: self._refresh_dialogs())
        self.only_forum.trace_add("write", lambda *_: (self._style_forum_toggle(), self._refresh_dialogs()))
        self._refresh_dialogs()

    def t(self, ru: str, en: str) -> str:
        return ru if self.language == "ru" else en

    def _label(self, parent, value, *, strong=False, color=None, size=10, **kwargs):
        return tk.Label(parent, text=value if isinstance(value, str) else "",
                        bg=parent.cget("bg"), fg=color or self.p["text"],
                        font=("Segoe UI Semibold" if strong else "Segoe UI", size),
                        **kwargs)

    def _btn(self, parent, text, callback, primary=False):
        return tk.Button(parent, text=text, command=callback,
                         bg=self.p["primary"] if primary else self.p["elevated"],
                         fg="#FFFFFF" if primary else self.p["text"], bd=0, relief="flat",
                         highlightthickness=0, activebackground=self.p["primary"] if primary else self.p["elevated"],
                         activeforeground="#FFFFFF" if primary else self.p["text"],
                         cursor="hand2", font=("Segoe UI Semibold", 10), padx=17, pady=10)

    def _build(self):
        header = tk.Frame(self, bg=self.p["surface"])
        header.pack(fill="x")
        title_row = tk.Frame(header, bg=self.p["surface"])
        title_row.pack(fill="x", padx=23, pady=(18, 4))
        self._label(title_row, self.t("Диагностика каналов и тем", "Chat and topic diagnostics"),
                    strong=True, size=18).pack(side="left")
        self._btn(title_row, self.t("Закрыть", "Close"), self._close).pack(side="right")
        self._label(header, self.t("Выберите чат, затем нажмите «Проверить Telegram». Данные не меняются.",
                                   "Choose a chat and click Check Telegram. No messages are modified."),
                    color=self.p["muted"], size=10).pack(anchor="w", padx=23, pady=(0, 16))
        base = tk.Frame(self, bg=self.p["bg"])
        base.pack(fill="both", expand=True, padx=16, pady=16)
        left = tk.Frame(base, bg=self.p["surface"], width=300)
        left.pack(side="left", fill="y", padx=(0, 12))
        left.pack_propagate(False)
        self._label(left, self.t("Найти чат", "Find a chat"), strong=True).pack(anchor="w", padx=13, pady=(16, 7))
        entry_outer = tk.Frame(left, bg=self.p["border"])
        entry_outer.pack(fill="x", padx=13)
        self.search_entry = tk.Entry(entry_outer, textvariable=self.search_var, font=("Segoe UI", 11),
                                     bd=0, highlightthickness=0, relief="flat",
                                     bg=self.p["surface"], fg=self.p["text"], insertbackground=self.p["text"])
        self.search_entry.pack(fill="x", padx=1, pady=1, ipady=10)
        self.forum_toggle = tk.Button(left, text=self.t("Только группы с темами", "Only groups with topics"),
                                      command=lambda: self.only_forum.set(not self.only_forum.get()),
                                      bg=self.p["elevated"], fg=self.p["text"],
                                      activebackground=self.p["row"], activeforeground=self.p["text"],
                                      relief="flat", bd=0, highlightthickness=0,
                                      font=("Segoe UI", 10), cursor="hand2", padx=12, pady=8)
        self.forum_toggle.pack(anchor="w", padx=13, pady=9)
        self.results_count = tk.StringVar(value="")
        self._label(left, "", color=self.p["muted"], size=9,
                    textvariable=self.results_count).pack(anchor="w", padx=14, pady=(2, 8))
        list_holder = tk.Frame(left, bg=self.p["surface"])
        list_holder.pack(fill="both", expand=True, padx=(10, 7), pady=(0, 12))
        self.chat_list = DiagnosticChatPicker(list_holder, self.p, language=self.language,
                                               avatar_paths=self.avatar_paths,
                                               on_choose=self._choose)
        self.chat_list.pack(fill="both", expand=True)

        right = tk.Frame(base, bg=self.p["surface"])
        right.pack(side="left", fill="both", expand=True)
        top = tk.Frame(right, bg=self.p["surface"])
        top.pack(fill="x", padx=18, pady=(17, 6))
        tk.Label(top, textvariable=self.title_var, bg=self.p["surface"],
                 fg=self.p["text"], font=("Segoe UI Semibold", 13), anchor="w",
                 wraplength=490, justify="left").pack(side="left", fill="x", expand=True)
        self.check_button = self._btn(top, self.t("Проверить Telegram", "Check Telegram"), self.check, primary=True)
        self.check_button.pack(side="right", padx=(8, 0))
        # The action remains visible even when the topic table is long. It is
        # enabled only after a fresh inspection of the selected chat.
        action_bar = tk.Frame(right, bg=self.p["surface"])
        action_bar.pack(side="bottom", fill="x", padx=18, pady=(10, 16))
        tk.Frame(action_bar, bg=self.p["border"], height=1).pack(fill="x", pady=(0, 12))
        self.mark_button = self._btn(action_bar,
                                     self.t("Пролистать все сообщения", "Mark all messages read"),
                                     self.mark_current, primary=True)
        self.mark_button.pack(side="right")
        self.mark_button.configure(state="disabled")
        self._style_mark_button()
        self.action_hint = tk.StringVar(value=self.t(
            "Сначала проверьте чат. Действие затронет только его и его темы.",
            "Check this chat first. The action affects this chat and its topics only."))
        tk.Label(action_bar, textvariable=self.action_hint, bg=self.p["surface"],
                 fg=self.p["muted"], font=("Segoe UI", 9),
                 anchor="w", justify="left", wraplength=220).pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(right, textvariable=self.status_var, bg=self.p["surface"],
                 fg=self.p["muted"], anchor="w", justify="left", wraplength=430,
                 font=("Segoe UI", 10)).pack(fill="x", padx=18, pady=(0, 10))
        metrics = tk.Frame(right, bg=self.p["surface"])
        metrics.pack(fill="x", padx=15, pady=(0, 12))
        items = [(self.t("Счётчик чата", "Chat counter"), self.server_var),
                 (self.t("Список FlipZero", "FlipZero list"), self.snapshot_var),
                 (self.t("Непрочитано в темах", "Unread in topics"), self.topics_var),
                 (self.t("Тем с непрочитанным", "Unread topics"), self.unread_topics_var)]
        for i, (title, var) in enumerate(items):
            cell = tk.Frame(metrics, bg=self.p["elevated"])
            cell.grid(row=0, column=i, sticky="nsew", padx=3)
            metrics.columnconfigure(i, weight=1)
            self._label(cell, title, color=self.p["muted"], size=9).pack(anchor="w", padx=11, pady=(10, 2))
            tk.Label(cell, textvariable=var, bg=self.p["elevated"], fg=self.p["text"],
                     font=("Segoe UI Semibold", 17)).pack(anchor="w", padx=11, pady=(0, 10))
        tk.Label(right, textvariable=self.meta_var, bg=self.p["surface"], fg=self.p["muted"],
                 font=("Segoe UI", 9), anchor="w", justify="left", wraplength=430).pack(
                     fill="x", padx=18, pady=(0, 9))
        self._label(right, self.t("Темы группы", "Group topics"), strong=True, size=12).pack(anchor="w", padx=18, pady=(0, 7))
        table_header = tk.Frame(right, bg=self.p["elevated"], height=34)
        table_header.pack(fill="x", padx=18)
        table_header.pack_propagate(False)
        table_header.bind("<Configure>", lambda e: self._draw_topics())
        headers = [(self.t("ТЕМА", "TOPIC"), "name"),
                   (self.t("КОЛ-ВО", "COUNT"), "count"),
                   (self.t("СТАТУС", "STATUS"), "status"),
                   (self.t("ПОСЛЕ ПРОХОДА", "LAST RUN"), "last")]
        self.topic_heading = tk.Canvas(table_header, height=34, highlightthickness=0,
                                       bd=0, bg=self.p["elevated"])
        self.topic_heading.pack(fill="both", expand=True)
        self.topic_heading.bind("<Configure>", lambda e: self._draw_topics())
        self._topic_headers = headers
        table_area = tk.Frame(right, bg=self.p["surface"])
        table_area.pack(fill="both", expand=True, padx=18, pady=(0, 4))
        self.topic_canvas = tk.Canvas(table_area, bg=self.p["surface"], highlightthickness=0, bd=0)
        self.topic_scroll = PillScrollbar(table_area, self.p, command=self._topic_yview)
        self.topic_scroll.pack(side="right", fill="y")
        self.topic_canvas.pack(side="left", fill="both", expand=True)
        self.topic_canvas.bind("<Configure>", lambda e: self._draw_topics())
        self.topic_canvas.bind("<MouseWheel>", self._topic_wheel)
        self.topic_scroll.bind("<MouseWheel>", self._topic_wheel)
        self._initial_draw_job = self.after_idle(self._draw_topics)

    def update_dialogs(self, dialogs: list[dict]):
        self.dialogs = list(dialogs)
        self._refresh_dialogs()

    def _style_forum_toggle(self):
        active = self.only_forum.get()
        self.forum_toggle.configure(bg=self.p["primary"] if active else self.p["elevated"],
                                    fg="#FFFFFF" if active else self.p["text"],
                                    activebackground=self.p["primary"] if active else self.p["elevated"],
                                    activeforeground="#FFFFFF" if active else self.p["text"])

    def _refresh_dialogs(self):
        needle = self.search_var.get().casefold().strip()
        forum = self.only_forum.get()
        self._visible = sorted((d for d in self.dialogs if (not forum or d.get("is_forum")) and
                                needle in d.get("name", "").casefold()),
                               key=lambda d: d.get("name", "").casefold())
        self.chat_list.set_rows(self._visible)
        self.results_count.set(self.t(f"Чатов в списке: {len(self._visible)}",
                                      f"Chats: {len(self._visible)}"))
        if len(self._visible) == 1 and self.current_id is None:
            self.select_dialog(str(self._visible[0]["id"]))

    def _choose(self, ident: str):
        if ident == self.current_id:
            return
        self.current_id = ident
        d = next((x for x in self.dialogs if str(x["id"]) == ident), None)
        self.title_var.set(d.get("name", ident) if d else ident)
        self.current_result = None
        for var in (self.server_var, self.snapshot_var, self.topics_var, self.unread_topics_var):
            var.set("-")
        self.meta_var.set(self.t("Нажмите «Проверить Telegram», чтобы увидеть актуальные данные.",
                                 "Click Check Telegram to load current data."))
        self.status_var.set(self.t("Проверка не меняет состояние прочтения.",
                               "This check never changes read markers."))
        self.action_hint.set(self.t("После проверки можно пролистать только этот чат и его темы.",
                                    "After checking, you can mark only this chat and its topics as read."))
        self.topic_rows = []
        self._update_action_state()
        self._draw_topics()

    def select_dialog(self, ident: str):
        ident = str(ident)
        if self.chat_list.select_id(ident):
            return True
        # Also support links from the main list when a filter excluded the chat.
        self.search_var.set("")
        self.only_forum.set(False)
        return self.chat_list.select_id(ident)

    def update_avatar(self, ident: str, path: str):
        self.chat_list.set_avatar(ident, path)

    def _style_mark_button(self):
        """Keep the label legible in both enabled and disabled states on Windows.

        The default Tk disabled text color is too light against the blue button.
        Use a muted light-blue surface with dark text when disabled; white on
        brand blue when enabled. This styling never changes the action state.
        """
        if not hasattr(self, "mark_button"):
            return
        disabled = str(self.mark_button.cget("state")) == "disabled"
        if disabled:
            self.mark_button.configure(bg="#DDE8F6", fg="#334E72",
                                       disabledforeground="#334E72",
                                       activebackground="#DDE8F6", activeforeground="#334E72")
        else:
            self.mark_button.configure(bg=self.p["primary"], fg="#FFFFFF",
                                       disabledforeground="#334E72",
                                       activebackground=self.p["primary"], activeforeground="#FFFFFF")

    def _update_action_state(self):
        ready = (self.on_mark is not None and self.current_result is not None
                 and str(self.current_result.get("id")) == str(self.current_id)
                 and str(self.current_id) not in self.protected_ids
                 and str(self.current_id) not in self.hidden_ids
                 and not self.busy and not self.processing)
        if hasattr(self, "mark_button"):
            self.mark_button.configure(state="normal" if ready else "disabled")
            self._style_mark_button()

    def set_exclusions(self, protected, hidden):
        self.protected_ids = set(str(v) for v in protected)
        self.hidden_ids = set(str(v) for v in hidden)
        self._update_action_state()
        if self.current_id in (self.protected_ids | self.hidden_ids):
            self.action_hint.set(self.t("Этот чат защищён или скрыт. Сначала измените настройки выбора.",
                                        "This chat is protected or hidden. Update its settings first."))

    def mark_current(self):
        if self.current_id is None or self.current_result is None or self.busy or self.processing:
            self.status_var.set(self.t("Сначала завершите проверку выбранного чата.",
                                        "Complete the selected chat's check first."))
            return
        if self.on_mark is not None:
            self.on_mark(self.current_id)

    def set_processing(self, value: bool):
        self.processing = bool(value)
        self.check_button.configure(state="disabled" if self.processing or self.busy else "normal")
        self._update_action_state()
        if self.processing:
            self.status_var.set(self.t("Отмечаем сообщения и темы прочитанными...",
                                       "Marking this chat and its topics as read..."))
            self.action_hint.set(self.t("После прохода автоматически повторим проверку Telegram.",
                                        "We will check Telegram again after processing."))

    def check(self):
        if self.current_id is None or self.busy:
            self.status_var.set(self.t("Сначала выберите чат слева.", "Select a chat first."))
            return
        self.on_check(self.current_id)

    def set_busy(self, value: bool):
        self.busy = bool(value)
        self.check_button.configure(state="disabled" if self.busy or self.processing else "normal")
        self._update_action_state()
        if self.busy:
            self.status_var.set(self.t("Проверяем Telegram...", "Checking Telegram..."))

    def show_error(self, error: str):
        self.set_busy(False)
        self.status_var.set(self.t("Сверка не завершена: ", "Check did not complete: ") + str(error)[:160])

    def show_result(self, result: dict):
        # If another chat was selected while the request was running, ignore its result here.
        if str(result.get("id")) != str(self.current_id):
            return False
        self.set_busy(False)
        self.current_result = result
        self.processing = False
        self._update_action_state()
        info = summarize_inspection(result)
        def value(v):
            return "-" if v is None else str(v)
        self.server_var.set(value(info["server"]))
        self.snapshot_var.set(value(info["snapshot"]))
        self.topics_var.set(value(info["messages_unread"]))
        self.unread_topics_var.set(value(info["topics_unread"]))
        now = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        self.status_var.set(self.t(f"Сверка выполнена: {now}", f"Last checked: {now}"))
        self.topic_rows = list(result.get("topic_details") or [])
        name = str(result.get("name", ""))
        extra = self.t("Данные получены непосредственно от Telegram. ",
                       "Data from Telegram directly. ")
        if info["mismatch"]:
            extra += self.t("Список FlipZero может показывать старый счётчик. ",
                            "FlipZero list may contain an older count. ")
        if not result.get("is_forum"):
            extra += self.t("В этом чате нет отдельных форум-тем.",
                            "This chat has no separate forum topics.")
        elif result.get("topic_error"):
            extra += self.t("Не удалось проверить темы: ", "Could not read topics: ") + str(result["topic_error"])[:110]
        else:
            extra += self.t("Состояние тем указано на момент проверки.",
                            "Topic statuses reflect the moment of this check.")
        last = self.last_outcomes.get(str(result["id"]))
        if last:
            status = {"verified": self.t("подтверждено", "verified"),
                      "already_read": self.t("уже прочитано", "already read"),
                      "still_unread": self.t("осталось непрочитанное", "unread remains"),
                      "pending": self.t("отложено", "pending"),
                      "failed": self.t("не завершено", "failed")}.get(last, self.t("требует проверки", "check needed"))
            extra += self.t(" Последний проход: ", " Last run: ") + status + "."
        self.meta_var.set(extra)
        topics = int(info.get("messages_unread") or 0)
        unread = int(info.get("server") or 0)
        if str(self.current_id) in (self.protected_ids | self.hidden_ids):
            self.action_hint.set(self.t("Чат защищён или скрыт. Отметка прочитанным недоступна.",
                                        "Chat protected or hidden. Read operation unavailable."))
        elif unread or topics or result.get("server_unread_mark"):
            self.action_hint.set(self.t("Есть непрочитанное. Обработка затронет только этот чат.",
                                        "Unread items found. Only this chat will be processed."))
        elif result.get("topic_error"):
            self.action_hint.set(self.t("Темы не проверены. Пролистывание возможно, но потребуется повторная сверка.",
                                        "Topics not verified. Processing will require another check."))
        else:
            self.action_hint.set(self.t("Telegram показывает 0. Повторная отметка доступна при необходимости.",
                                        "Telegram shows 0. You can still re-mark this chat if needed."))
        self._draw_topics()
        return True

    def _topic_yview(self, *args):
        self.topic_canvas.yview(*args)
        self._draw_topics()

    def _topic_wheel(self, event):
        self.topic_canvas.yview_scroll(-int(event.delta / 120) * 3 if event.delta else 0, "units")
        self._draw_topics()
        return "break"

    @staticmethod
    def _topic_columns(width: int) -> dict[str, float]:
        # Reserve reliable fixed widths for status and last-run fields on small windows.
        return {"name": 12, "count": max(155, width - 332),
                "status": max(218, width - 260), "last": width - 12}

    def _draw_topics(self):
        if not hasattr(self, "topic_canvas") or not self.topic_canvas.winfo_exists():
            return
        canvas = self.topic_canvas
        width = max(100, canvas.winfo_width())
        height = max(40, canvas.winfo_height())
        if hasattr(self, "topic_heading"):
            h = self.topic_heading
            h.delete("all")
            w = max(100, h.winfo_width())
            coords = self._topic_columns(w)
            for title, col in self._topic_headers:
                x = coords[col]
                anchor = "e" if col == "last" else "center" if col == "count" else "w"
                h.create_text(x, 17, text=title, fill=self.p["muted"], anchor=anchor,
                              font=("Segoe UI Semibold", 9))
        canvas.delete("all")
        row_h = 44
        n = len(self.topic_rows)
        canvas.configure(scrollregion=(0, 0, width, max(height, row_h * n)))
        a, b = canvas.yview()
        self.topic_scroll.set(a, b)
        if not self.current_result:
            canvas.create_text(20, 23, text=self.t("Выберите чат и выполните проверку.",
                                                   "Select a chat and run a check."),
                               anchor="w", fill=self.p["muted"], font=("Segoe UI", 10))
            return
        if not n:
            message = self.t("Нет тем для отображения.", "No topics to display.")
            if self.current_result.get("is_forum") and self.current_result.get("topic_error"):
                message = self.t("Темы пока не удалось загрузить.", "Could not load topics.")
            canvas.create_text(20, 23, text=message, anchor="w", fill=self.p["muted"], font=("Segoe UI", 10))
            return
        y0 = a * max(height, n * row_h)
        first = max(0, int(y0 // row_h))
        last = min(n, int((y0 + height) // row_h) + 2)
        old_results = self.last_topic_outcomes.get(str(self.current_id), {})
        for i in range(first, last):
            t = self.topic_rows[i]
            y = i * row_h
            bg = self.p["surface"] if i % 2 == 0 else self.p["elevated"]
            canvas.create_rectangle(0, y, width, y + row_h, fill=bg, outline="")
            title = str(t.get("name") or self.t("Без названия", "Untitled"))
            # Avoid overflowing name into numeric/status columns.
            columns = self._topic_columns(width)
            maxchars = max(9, int((columns["count"] - 30) / 7.5))
            if len(title) > maxchars:
                title = title[:maxchars - 1] + "…"
            unread = int(t.get("unread") or 0)
            state = self.t("Непрочитано", "Unread") if unread else self.t("Прочитано", "Read")
            color = "#D97726" if unread else self.p["green"]
            last_run = old_results.get(int(t["id"]))
            last_text = {
                "verified": self.t("Подтверждено", "Verified"),
                "already_read": self.t("Было прочитано", "Already read"),
                "still_unread": self.t("Осталось", "Remains"),
                "not_verified": self.t("Нет подтверждения", "Not verified"),
            }.get(last_run, self.t("Нет данных", "No data"))
            canvas.create_text(12, y + 22, text=title, anchor="w", fill=self.p["text"], font=("Segoe UI", 10))
            canvas.create_text(columns["count"], y + 22, text=str(unread), anchor="center",
                               fill=self.p["text"], font=("Segoe UI Semibold", 10))
            canvas.create_text(columns["status"], y + 22, text=state, anchor="w", fill=color,
                               font=("Segoe UI", 9))
            canvas.create_text(columns["last"], y + 22, text=last_text, anchor="e", fill=self.p["muted"],
                               font=("Segoe UI", 9))

    def _close(self):
        if callable(self.on_close):
            self.on_close()
        self.destroy()

    def destroy(self):
        job = getattr(self, "_initial_draw_job", None)
        if job is not None:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
            self._initial_draw_job = None
        super().destroy()
