"""Windows notification-area integration, independent of Tk's visibility.

Only queue events cross from callbacks to Tk. The controller caches four small
Pillow images and updates the existing native icon, never recreating it for a
state change. Titles are deliberately restricted to non-sensitive status codes.
"""
from __future__ import annotations

import threading
from pathlib import Path
from queue import Queue

STATES = ('disconnected', 'connecting', 'connected', 'error')
_STATUS = {
    'disconnected': ('Не подключён', 'Not connected'),
    'connecting': ('Подключение к Telegram…', 'Connecting to Telegram…'),
    'connected': ('Telegram подключён', 'Telegram connected'),
    'error': ('Ошибка соединения', 'Connection error'),
}
_DETAILS = {
    'auth_required': ('Требуется вход в Telegram', 'Telegram sign-in required'),
    'cancelled': ('Подключение остановлено', 'Connection stopped'),
    'initial_sync': ('Загружаем список чатов…', 'Loading chats…'),
    'reconnecting': ('Переподключение к Telegram…', 'Reconnecting to Telegram…'),
    'network': ('Нет ответа Telegram', 'Telegram not responding'),
    'reconnect_required': ('Требуется переподключение', 'Reconnect required'),
    'auth_lost': ('Требуется повторный вход', 'Please sign in again'),
    'restart_required': ('Требуется перезапуск FlipZero', 'Restart FlipZero'),
    'check_failed': ('Не удалось проверить связь', 'Connection check failed'),
    'connect_failed': ('Не удалось подключиться', 'Connection failed'),
    'sync_failed': ('Не удалось обновить список чатов', 'Chat refresh failed'),
    'sync_paused': ('Список чатов отложен Telegram', 'Chat refresh delayed by Telegram'),
    'session_error': ('Не удалось открыть сессию', 'Cannot open session'),
}
_ACTIVITY = {
    'mark_read': ('Пролистывание', 'Marking read'),
    'force_mark_one': ('Пролистывание', 'Marking read'),
    'list_dialogs': ('Обновление чатов', 'Refreshing chats'),
    'inspect_dialog': ('Проверка чата', 'Checking chat'),
    'logout': ('Выход из аккаунта', 'Signing out'),
}


def tray_title(state: str, detail: str = '', language: str = 'ru',
               activity: str = '', automation: bool = False, paused: bool = False) -> str:
    lang = 0 if language == 'ru' else 1
    # Do not accept arbitrary error strings, account names, proxy URLs or secrets.
    label = _DETAILS.get(detail, _STATUS[state])[lang]
    parts = ['FlipZero: ' + label]
    if state == 'connected':
        if paused:
            parts.append(('Пауза Telegram', 'Telegram cooldown')[lang])
        elif activity in _ACTIVITY:
            parts.append(_ACTIVITY[activity][lang])
        parts.append(('Авто: вкл', 'Auto: on')[lang] if automation else ('Авто: выкл', 'Auto: off')[lang])
    return ' · '.join(parts)[:120]


def load_status_images(image_path: Path):
    from PIL import Image
    images = {}
    for state in STATES:
        with Image.open(image_path.parent / 'tray' / (state + '.png')) as source:
            image = source.convert('RGBA')
        if image.size != (128, 128) or not image.getchannel('A').getbbox():
            raise ValueError('Invalid tray status icon: ' + state)
        images[state] = image
    return images


class TrayController:
    def __init__(self, events: Queue):
        self.events = events
        self.icon = None
        self.thread = None
        self._stop_requested = threading.Event()
        self._lock = threading.RLock()
        self._images = {}
        self._state = 'disconnected'
        self._title = tray_title(self._state)
        self._applied = None
        self._update_failed = False

    def set_status(self, state: str, *, detail: str = '', language: str = 'ru',
                   activity: str = '', automation: bool = False, paused: bool = False):
        """Called by the UI thread, including while its root is withdrawn."""
        if state not in STATES:
            raise ValueError('Unknown tray status')
        title = tray_title(state, detail, language, activity, automation, paused)
        with self._lock:
            self._state, self._title = state, title
            if self.icon is None or self._update_failed:
                return
            if self._applied == (state, title):
                return
            try:
                if self._applied is None or self._applied[0] != state:
                    self.icon.icon = self._images[state]
                if self._applied is None or self._applied[1] != title:
                    self.icon.title = title
                self._applied = (state, title)
            except Exception:
                # Never leave a hidden app with an unreliable/stale green icon.
                self._update_failed = True
                self.events.put(('tray_error', 'Cannot update notification-area status'))

    def start(self, image_path: Path, language: str = 'ru') -> bool:
        with self._lock:
            if self.icon is not None:
                if self.thread is not None and self.thread.is_alive():
                    return not self._update_failed
                self.icon = None
            self._stop_requested = threading.Event()
            self._update_failed = False
            try:
                import pystray
                self._images = load_status_images(image_path)
            except Exception as exc:
                self.events.put(('tray_error', str(exc)))
                return False

            ru = language == 'ru'
            def action(key):
                return lambda icon, item: self.events.put((key, None))

            menu = pystray.Menu(
                pystray.MenuItem('Открыть FlipZero' if ru else 'Open FlipZero', action('tray_open'), default=True),
                pystray.MenuItem('Пролистать сейчас...' if ru else 'Mark read now...', action('tray_mark')),
                pystray.MenuItem('Включить / выключить авто' if ru else 'Toggle automation', action('tray_auto')),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem('Выход' if ru else 'Exit', action('tray_exit')),
            )
            try:
                icon = pystray.Icon('FlipZero', self._images[self._state], self._title, menu)
            except Exception as exc:
                self.events.put(('tray_error', str(exc)))
                return False
            self.icon = icon
            self._applied = (self._state, self._title)
            stop_token = self._stop_requested
            def run():
                failed = False
                try:
                    def setup(active_icon):
                        with self._lock:
                            stopped = stop_token.is_set() or self.icon is not active_icon
                            if not stopped:
                                active_icon.visible = True
                                self.events.put(('tray_ready', None))
                        if stopped:
                            active_icon.stop()
                    icon.run(setup=setup)
                except Exception as exc:
                    failed = True
                    if not stop_token.is_set():
                        self.events.put(('tray_error', str(exc)))
                finally:
                    if not stop_token.is_set() and not failed:
                        self.events.put(('tray_error', 'System tray icon stopped unexpectedly'))

            self.thread = threading.Thread(target=run, name='FlipZeroTray', daemon=True)
            self.thread.start()
            return True

    def stop(self):
        with self._lock:
            self._stop_requested.set()
            icon, self.icon = self.icon, None
            thread, self.thread = self.thread, None
            self._applied = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=1.0)
