"""Connection options, available before and after Telegram authorization."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk
from pathlib import Path
import threading
from .clipboard import read_clipboard_text, shortcut_action
from .credential_input import sanitize_credential
from .smart_connect import DEFAULT_SOURCES, parse_proxy, normalize_sources

from .smart_connect import CacheStore, ConnectOptions, ConnectionStore, ProxyConfigError, SmartConnectionError


class ConnectionDialog:
    def __init__(self, app):
        self.app = app
        self.store = ConnectionStore()
        self.t = app.t
        self.window = tk.Toplevel(app.root)
        self.window.title(self.t("Подключение к Telegram", "Telegram connection"))
        self.window.transient(app.root)
        self.window.resizable(True, True)
        self.window.configure(bg=app.p["surface"])
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _: self.close())
        self.closed = False
        self.testing = False
        self.connecting = False
        self.advanced_open = False
        self.scan_stop = threading.Event()
        self.scan_window = None
        self.scan_table = None
        load_error = ""
        try:
            options = self.store.load()
        except SmartConnectionError as exc:
            options = ConnectOptions()
            load_error = str(exc)
        self.mode = tk.StringVar(self.window, value=options.mode if self.store.configured() else "auto")
        self.consent = tk.BooleanVar(self.window, value=options.public_consent)
        self.link = tk.StringVar(self.window, value=options.link)
        self.saved_sources = options.sources
        self.reveal = tk.BooleanVar(self.window, value=False)
        manager = getattr(app.worker, "smart_connect", None)
        active = getattr(manager, "label", "")
        self.status = tk.StringVar(self.window, value=load_error or active or self.t(
            "Выберите способ подключения.", "Choose a connection method."))
        body = tk.Frame(self.window, bg=app.p["surface"])
        body.pack(fill="both", expand=True, padx=24, pady=20)
        app._label(body, "Smart Connect", size=19, bold=True).pack(anchor="w")
        app._label(body, self.t("Прокси только для Telegram. VPN и другие приложения не меняются.",
                                "Telegram-only proxy. VPN and other apps are unchanged."),
                   size=10, color=app.p["muted"], wraplength=510).pack(anchor="w", pady=(4, 14))
        modes = (("direct", self.t("Напрямую / через системный VPN", "Direct / system VPN")),
                 ("auto", self.t("Автоподбор MTProto / WEB", "Automatic MTProto / WEB")),
                 ("mtproto", self.t("Свой MTProto / WEB", "Custom MTProto / WEB")),
                 ("socks5", self.t("Свой SOCKS5", "Custom SOCKS5")))
        self.radios = []
        for mode, label in modes:
            item = tk.Radiobutton(body, text=label, variable=self.mode, value=mode,
                                  command=self._update_mode, anchor="w", bg=app.p["surface"], fg=app.p["text"],
                                  activebackground=app.p["surface"], activeforeground=app.p["text"],
                                  selectcolor=app.p["elevated"], font=("Segoe UI", 11), highlightthickness=0)
            item.pack(fill="x", pady=3)
            self.radios.append(item)
        self.options_box = tk.Frame(body, bg=app.p["surface"])
        self.options_box.pack(fill="x", pady=(10, 0))
        self.manual = tk.Frame(self.options_box, bg=app.p["surface"])
        app._label(self.manual, self.t("Ссылка на прокси", "Proxy link"), bold=True).pack(anchor="w")
        self.entry = ttk.Entry(self.manual, textvariable=self.link, show="*", width=61)
        self.entry.pack(fill="x", pady=(5, 5))
        self.entry.bind("<KeyPress>", self._link_shortcut, add="+")
        self.paste_button = app._btn(self.manual, self.t("Вставить ссылку", "Paste proxy link"), self.paste_link, padx=10, pady=5)
        self.paste_button.pack(anchor="w")
        menu=tk.Menu(self.entry,tearoff=0)
        menu.add_command(label=self.t("Вставить", "Paste"),command=self.paste_link)
        menu.add_command(label=self.t("Выделить всё", "Select all"),command=lambda:self.entry.selection_range(0,'end'))
        def show_menu(event):
            try: menu.tk_popup(event.x_root,event.y_root)
            finally: menu.grab_release()
            return 'break'
        self.entry.bind('<Button-3>',show_menu)
        self.show_check = tk.Checkbutton(self.manual, text=self.t("Показать ссылку", "Show link"),
                    variable=self.reveal, command=lambda: self.entry.configure(show="" if self.reveal.get() else "*"),
                    bg=app.p["surface"], fg=app.p["text"], activebackground=app.p["surface"],
                    activeforeground=app.p["text"], selectcolor=app.p["elevated"], highlightthickness=0)
        self.show_check.pack(anchor="w")
        self.example = tk.StringVar(self.window)
        app._label(self.manual, "", textvariable=self.example, color=app.p["muted"], size=9,
                   wraplength=510).pack(anchor="w", pady=(3, 5))
        self.auto = tk.Frame(self.options_box, bg=app.p["surface"])
        app._label(self.auto, self.t(
                    "FlipZero сам найдёт рабочий прокси и подключится. Владелец публичного прокси может видеть IP и время подключения.",
                    "FlipZero finds a working proxy and connects automatically. Public proxy operators may see your IP and connection timing."),
                   color=app.p["muted"], size=9, wraplength=510).pack(anchor="w")
        self.consent_check = tk.Checkbutton(self.auto, variable=self.consent,
                    text=self.t("Разрешаю подключение через публичные прокси", "Allow public proxy connections"),
                    bg=app.p["surface"], fg=app.p["text"], activebackground=app.p["surface"],
                    activeforeground=app.p["text"], selectcolor=app.p["elevated"], highlightthickness=0)
        self.consent_check.pack(anchor="w", pady=(6, 0))
        self.advanced_button = app._btn(self.auto, self.t("Источники и импорт +", "Sources and import +"),
                                        self.toggle_advanced, padx=10, pady=5)
        self.advanced_button.pack(anchor="w", pady=(8, 0))
        self.advanced = tk.Frame(self.auto, bg=app.p['surface'])
        app._label(self.advanced,self.t("Списки прокси (URL, по одному на строку)", "Proxy list URLs (one per line)"),bold=True).pack(anchor='w',pady=(8,3))
        source_box=tk.Frame(self.advanced,bg=app.p['surface']); source_box.pack(fill='x')
        self.source_text=tk.Text(source_box,height=4,width=65,wrap='char',font=('Segoe UI',9),undo=True)
        self.source_text.pack(side='left',fill='x',expand=True)
        scroll=ttk.Scrollbar(source_box,orient='vertical',command=self.source_text.yview);scroll.pack(side='right',fill='y')
        self.source_text.configure(yscrollcommand=scroll.set)
        self.source_text.insert('1.0','\n'.join(options.sources))
        self.source_text.bind('<KeyPress>',self._source_shortcut,add='+')
        row=tk.Frame(self.advanced,bg=app.p['surface']);row.pack(fill='x',pady=(6,0))
        self.import_button=app._btn(row,self.t("Импорт TXT", "Import TXT"),self.import_list,padx=8,pady=5);self.import_button.pack(side='left')
        self.clip_import=app._btn(row,self.t("Из буфера", "Paste proxy list"),self.import_clipboard,padx=8,pady=5);self.clip_import.pack(side='left',padx=4)
        self.scan_button=app._btn(row,self.t("Диагностика списка", "Full-list diagnostics"),self.scan,padx=8,pady=5);self.scan_button.pack(side='right')
        app._label(self.advanced,self.t("Диагностика проверяет весь список без подключения аккаунта. Для обычного входа нажмите кнопку ниже.",
                    "Diagnostics checks the entire list without connecting your account. For normal use, use the button below."),
                    color=app.p['muted'],size=9,wraplength=510).pack(anchor='w',pady=(5,0))
        app._label(body, "", textvariable=self.status, size=10, color=app.p["muted"],
                   wraplength=510).pack(fill="x", anchor="w", pady=(12, 12))
        actions = tk.Frame(body, bg=app.p["surface"])
        actions.pack(fill="x")
        self.save_button = app._btn(actions, self.t("Подключиться", "Connect"), self.primary_action,
                                    primary=True, padx=12, pady=8)
        self.save_button.pack(side="right")
        self._update_mode()
        self.window.update_idletasks()
        w, h = self.window.winfo_reqwidth(), self.window.winfo_reqheight()
        x = max(0, app.root.winfo_rootx() + (app.root.winfo_width() - w) // 2)
        y = max(0, app.root.winfo_rooty() + (app.root.winfo_height() - h) // 2)
        self.window.geometry(f"+{x}+{y}")
        self.window.lift()
        # Non-blocking dialog: the Tk event queue continues to receive network status.

    def _update_mode(self):
        self.manual.pack_forget()
        self.auto.pack_forget()
        mode = self.mode.get()
        if mode in ("mtproto", "socks5"):
            self.manual.pack(fill="x")
            self.example.set(self.t(
                "tg://proxy?... (classic, dd, ee) / tg://webproxy?... (WEB)",
                "tg://proxy?... (classic, dd, ee) / tg://webproxy?... (WEB)")
                if mode == "mtproto" else self.t("socks5://user:password@host:port или tg://socks?...",
                                                  "socks5://user:password@host:port or tg://socks?..."))
        elif mode == "auto":
            self.auto.pack(fill="x")
        self._update_action()

    def _update_action(self):
        if self.connecting:
            text = self.t("Остановить", "Stop")
        elif self.mode.get() == 'auto':
            text = self.t("Найти и подключить", "Find and connect")
        else:
            text = self.t("Подключиться", "Connect")
        self.save_button.configure(text=text)

    def toggle_advanced(self):
        if self.testing:
            return
        self.advanced_open = not self.advanced_open
        if self.advanced_open:
            self.advanced.pack(fill='x')
        else:
            self.advanced.pack_forget()
        self.advanced_button.configure(text=self.t("Источники и импорт ", "Sources and import ") +
                                            ("-" if self.advanced_open else "+"))
        self.window.update_idletasks()
        self.window.geometry(f"{self.window.winfo_reqwidth()}x{self.window.winfo_reqheight()}")

    def _options(self):
        try:
            sources=normalize_sources(tuple(self.source_text.get("1.0","end-1c").splitlines())) if self.mode.get()=="auto" else self.saved_sources
            return ConnectOptions(self.mode.get(), self.link.get(), self.consent.get(), sources).validate()
        except ProxyConfigError as exc:
            self.status.set(str(exc))
            return None

    def _credentials(self):
        from .credential_input import sanitize_credential
        import re
        ident = sanitize_credential(self.app.api_id_var.get())
        key = sanitize_credential(self.app.api_hash_var.get())
        if not ident.isdigit() or int(ident) <= 0 or not re.fullmatch(r"[0-9a-fA-F]{32}", key):
            return None
        return int(ident), key

    def _set_testing(self, value):
        self.testing = value
        state = "disabled" if value else "normal"
        for widget in [*self.radios, self.entry, self.show_check, self.consent_check,
                       self.import_button, self.paste_button, self.advanced_button,
                       self.source_text,self.clip_import,self.scan_button]:
            widget.configure(state=state)
        self.save_button.configure(state='normal' if self.connecting or not value else 'disabled')
        self._update_action()

    def _link_shortcut(self,event):
        action=shortcut_action(event.keysym,event.keycode,event.state)
        if action=='paste': self.paste_link();return 'break'
        if action=='select_all': self.entry.selection_range(0,'end');return 'break'
        if action in ('cut','copy'):
            self.entry.event_generate('<<Cut>>' if action=='cut' else '<<Copy>>');return 'break'

    def _source_shortcut(self,event):
        action=shortcut_action(event.keysym,event.keycode,event.state)
        if action=='paste': self.paste_sources();return 'break'
        if action=='select_all': self.source_text.tag_add('sel','1.0','end-1c');return 'break'
        if action in ('cut','copy'):
            self.source_text.event_generate('<<Cut>>' if action=='cut' else '<<Copy>>');return 'break'

    def paste_link(self):
        if self.testing:return
        try: value=sanitize_credential(read_clipboard_text(self.entry))
        except (tk.TclError,RuntimeError,ValueError): self.status.set(self.t("Буфер обмена пуст", "Clipboard is empty"));return
        self.link.set(value)
        if self.mode.get() not in ("mtproto","socks5"):
            self.mode.set("mtproto");self._update_mode()
        try:
            endpoint=parse_proxy(value)
            self.mode.set('socks5' if endpoint.kind=='socks5' else 'mtproto');self._update_mode()
            self.status.set(self.t("Ссылка вставлена: ", "Proxy link pasted: ")+endpoint.label())
        except ProxyConfigError as exc:self.status.set(str(exc))
        self.entry.focus_set();self.entry.icursor('end')

    def paste_sources(self):
        if self.testing:return
        try: text=read_clipboard_text(self.source_text)
        except (tk.TclError,RuntimeError,ValueError):return
        if len(text)>65536: self.status.set('List URLs too large');return
        try:self.source_text.delete('sel.first','sel.last')
        except tk.TclError:pass
        self.source_text.insert('insert',text)

    def import_clipboard(self):
        if self.testing:return
        try:
            count=CacheStore().import_text(read_clipboard_text(self.source_text))
        except Exception:
            self.status.set(self.t("Не удалось импортировать список", "Cannot import proxy list"));return
        self.status.set(self.t(f"Импортировано: {count}",f"Imported: {count}"))

    def scan(self):
        if self.app.busy or self.testing:return
        opts=self._options();creds=self._credentials()
        if opts is None:return
        if creds is None:
            self.status.set(self.t("Сначала заполните API ID и API Hash", "Enter API ID and API Hash first"));return
        try:self.store.save(opts)
        except Exception:self.status.set('Cannot save protected settings');return
        self.scan_stop=threading.Event()
        if not self.app._start('scan_proxies',*creds,opts,self.scan_stop):return
        self._set_testing(True)
        if self.scan_window is not None and self.scan_window.winfo_exists(): self.scan_window.destroy()
        w=self.scan_window=tk.Toplevel(self.window);w.title(self.t("Проверка прокси", "Proxy check"));w.geometry('720x430')
        self.scan_status=tk.StringVar(w,value=self.t("Загрузка списков...", "Loading lists..."))
        ttk.Label(w,textvariable=self.scan_status,wraplength=680).pack(fill='x',padx=10,pady=8)
        box=ttk.Frame(w);box.pack(fill='both',expand=True,padx=10)
        t=self.scan_table=ttk.Treeview(box,columns=('n','proxy','state','ms'),show='headings')
        for col,label,width in [('n','#',55),('proxy',self.t('Прокси','Proxy'),380),('state',self.t('Статус','Status'),120),('ms','ms',70)]:
            t.heading(col,text=label);t.column(col,width=width,stretch=col=='proxy')
        scroll=ttk.Scrollbar(box,orient='vertical',command=t.yview);t.configure(yscrollcommand=scroll.set)
        t.pack(side='left',fill='both',expand=True);scroll.pack(side='right',fill='y')
        self.scan_cancel=ttk.Button(w,text=self.t("Остановить", "Stop"),command=self.stop_scan);self.scan_cancel.pack(pady=8)
        w.protocol('WM_DELETE_WINDOW',self.stop_scan)

    def stop_scan(self):
        self.scan_stop.set()
        if self.scan_window is not None and self.scan_window.winfo_exists():
            self.scan_status.set(self.t("Остановка проверки...", "Stopping check..."))
            if not self.testing:self.scan_window.destroy()

    def scan_row(self,item):
        if self.closed or self.scan_window is None or not self.scan_window.winfo_exists():return
        status=self.t("Работает", "OK") if item['status']=='ok' else self.t("Нет связи", "Failed")
        ident=self.scan_table.insert('','end',values=(item['index'],item['label'],status,item['ms'] if item['ms'] is not None else ''))
        self.scan_table.see(ident)
        if not self.scan_stop.is_set():self.scan_status.set(f"{item['index']}/{item['total']}")

    def scan_result(self,result=None,error=None):
        if self.closed:return
        self._set_testing(False)
        if error: text=error
        else:
            text=self.t(f"Проверено {result['checked']}/{result['total']}, работают: {result['working']}. Недоступных списков: {result['sources_failed']}", f"Checked {result['checked']}/{result['total']}; working: {result['working']}; unavailable lists: {result['sources_failed']}")
            if result.get('truncated'):text+=f"; limit: {result['truncated']} skipped"
        self.status.set(text)
        if result and result.get("cancelled"):
            text=self.t("Проверка остановлена. ","Scan stopped. ")+text
            self.status.set(text)
        if self.scan_window is not None and self.scan_window.winfo_exists():
            if result and result.get("working"):
                text+=self.t(". Рабочий сервер сохранён. Нажмите «Найти и подключить».", ". Working proxy saved. Use Find and connect.")
            self.scan_status.set(text);self.scan_cancel.configure(text=self.t("Закрыть", "Close"),command=self.scan_window.destroy)

    def import_list(self):
        if self.testing:
            return
        path = filedialog.askopenfilename(parent=self.window, title=self.t("Список MTProto", "MTProto list"),
                                          filetypes=[("Text", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            count = CacheStore().import_file(Path(path))
        except ProxyConfigError as exc:
            self.status.set(str(exc))
            return
        except Exception:
            self.status.set(self.t("Не удалось сохранить список в защищённый кеш.", "Cannot save protected proxy list."))
            return
        self.mode.set("auto")
        self._update_mode()
        self.status.set(self.t(f"Импортировано кандидатов: {count}. Нажмите «Найти и подключить».",
                               f"Imported candidates: {count}. Use Find and connect."))

    def test(self):
        # Legacy callers now use the same path as the primary action: an actual
        # connection, not a separate probe that makes the user click twice.
        self.save()

    def primary_action(self):
        if self.connecting:
            self.app._stop_connection()
            self.status.set(self.t("Останавливаем подключение...", "Stopping connection..."))
            self.save_button.configure(state='disabled')
        else:
            self.save()

    def connection_finished(self, error=None):
        if self.closed:
            return
        self.connecting = False
        self._set_testing(False)
        if error:
            self.status.set(error)
        else:
            self.close()

    def result(self, result=None, error=None):
        if self.closed:
            return
        self._set_testing(False)
        if error:
            self.status.set(error)
        elif result:
            self.status.set(self.t("Telegram отвечает: ", "Telegram responded: ") +
                            str(result["label"]) + f" · {result['milliseconds']} ms")

    def save(self):
        if (self.app.busy and self.app.busy != "connect") or self.testing:
            self.status.set(self.t("Дождитесь завершения текущей операции.", "Another operation is running."))
            return
        options = self._options()
        if options is None:
            return
        try:
            self.store.save(options)
        except Exception:
            self.status.set(self.t("Не удалось сохранить защищённые настройки Windows DPAPI.",
                                   "Cannot save protected Windows DPAPI settings."))
            return
        creds = self._credentials()
        if creds:
            if self.app.busy == "connect":
                # Queue exactly one new route, then cancel the old search. The
                # worker finishes disconnecting before the saved session is reused.
                self.app._connection_retry_pending = True
                stop = getattr(self.app, '_connection_stop', None)
                if stop is not None:
                    stop.set()
                started = True
            else:
                started = self.app._connect()
            if started:
                self.connecting = True
                self._set_testing(True)
                self.status.set(self.t("Подключаемся к Telegram...", "Connecting to Telegram..."))
        else:
            self.close()
            self.app._set_status(self.t("Настройки подключения сохранены. Введите API ID и API Hash.",
                                        "Connection settings saved. Enter API ID and API Hash."))

    def close(self):
        if self.closed:
            return
        if self.connecting:
            self.app._stop_connection()
        self.closed = True
        self.scan_stop.set()
        if self.window.winfo_exists():
            self.window.destroy()
