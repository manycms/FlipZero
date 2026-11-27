"""Windows notification-area integration.

All tray callbacks run outside Tk. Only queue.put() crosses threads; the Tk
main loop polls and performs all UI operations on its own thread.
"""
from __future__ import annotations

import threading
from pathlib import Path
from queue import Queue


class TrayController:
    def __init__(self, events: Queue):
        self.events = events
        self.icon = None
        self.thread = None
        self._stop_requested = threading.Event()

    def start(self, image_path: Path, language: str = "ru") -> bool:
        if self.icon is not None:
            if self.thread is not None and self.thread.is_alive():
                return True
            self.icon = None
        self._stop_requested.clear()
        try:
            import pystray
            from PIL import Image
            icon_image = Image.open(image_path).convert("RGBA")
            if not icon_image.getbbox():
                raise ValueError("Empty tray icon")
        except Exception as exc:
            self.events.put(("tray_error", str(exc)))
            return False

        ru = language == "ru"
        def action(key):
            return lambda icon, item: self.events.put((key, None))

        menu = pystray.Menu(
            pystray.MenuItem("Открыть FlipZero" if ru else "Open FlipZero", action("tray_open"), default=True),
            pystray.MenuItem("Пролистать сейчас..." if ru else "Mark read now...", action("tray_mark")),
            pystray.MenuItem("Включить / выключить авто" if ru else "Toggle automation", action("tray_auto")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выход" if ru else "Exit", action("tray_exit")),
        )
        icon = pystray.Icon("FlipZero", icon_image, "FlipZero", menu)
        self.icon = icon

        stop_token = self._stop_requested
        def run():
            failed = False
            try:
                def setup(active_icon):
                    active_icon.visible = True
                    self.events.put(("tray_ready", None))
                icon.run(setup=setup)
            except Exception as exc:
                failed = True
                if not stop_token.is_set():
                    self.events.put(("tray_error", str(exc)))
            finally:
                if not stop_token.is_set() and not failed:
                    self.events.put(("tray_error", "System tray icon stopped unexpectedly"))

        self.thread = threading.Thread(target=run, name="FlipZeroTray", daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self._stop_requested.set()
        icon, self.icon = self.icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        thread, self.thread = self.thread, None
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=1.0)
