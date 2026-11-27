"""Opt-in, best-effort anonymous usage counters. Never block Telegram or UI.

Sends only: event, client-version, random install ID, pass-mode/issues.
No Telegram user information, names, chat IDs, message counts, sessions or log text.
"""
from __future__ import annotations
import json
import threading
import time
import uuid
import urllib.request
from pathlib import Path
from .config import data_dir, atomic_write
from .version import APP_VERSION

EVENT_URL = "https://manycms.ru/flipzero/pulse/event.php"
MAX_BYTES = 512

class PulseTelemetry:
    def __init__(self, enabled: bool = False, id_path: Path | None = None, sender=None):
        self.enabled = bool(enabled)
        self.id_path = id_path or (data_dir() / "pulse-id.txt")
        self.sender = sender or self._post
        self._last_heartbeat = 0.0
        self._lock = threading.Lock()

    def _id(self) -> str:
        if not self.enabled:
            return ""
        try:
            val = self.id_path.read_text("ascii").strip()
            if len(val) == 32 and all(x in "0123456789abcdef" for x in val):
                return val
        except OSError:
            pass
        value = uuid.uuid4().hex
        atomic_write(self.id_path, (value + "\n").encode("ascii"))
        return value

    @staticmethod
    def _post(payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        if len(data) > MAX_BYTES:
            return
        req = urllib.request.Request(EVENT_URL, data=data, headers={
            "Content-Type": "application/json",
            "User-Agent": "FlipZero-Pulse/1",
        }, method="POST")
        with urllib.request.urlopen(req, timeout=4) as response:
            response.read(256)

    def send(self, event: str, *, mode: str = "", issues: bool = False) -> None:
        if not self.enabled or event not in ("launch", "active", "pass"):
            return
        try:
            ident = self._id()
        except OSError:
            return
        payload = {"event": event, "install_id": ident, "version": APP_VERSION}
        if event == "pass":
            if mode not in ("auto", "manual"):
                return
            payload.update(mode=mode, issues=bool(issues))
        def background():
            try:
                self.sender(payload)
            except Exception:
                pass  # Telemetry must never affect Telegram actions.
        threading.Thread(target=background, daemon=True, name="FlipZeroPulse").start()

    def heartbeat_if_due(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            now = time.monotonic()
            if self._last_heartbeat and now - self._last_heartbeat < 24 * 3600:
                return
            self._last_heartbeat = now
        self.send("active")

    def change_consent(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if not self.enabled:
            self._last_heartbeat = 0.0
            try:
                self.id_path.unlink(missing_ok=True)
            except OSError:
                pass
        else:
            self.send("launch")
            with self._lock:
                self._last_heartbeat = time.monotonic()
