"""Persist the time and outcome of the last Telegram mark-read pass.

A read-only counter refresh must never update this value. A pass that was
entirely deferred (no request and no confirmed already-read chat) does not
count as a completed pass either.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import atomic_write, data_dir


@dataclass(frozen=True)
class LastPass:
    timestamp: datetime
    mode: str
    issues: bool

    def label(self, language: str = "ru", *, compact: bool = False) -> str:
        date = self.timestamp.astimezone().strftime("%d.%m.%Y %H:%M")
        mode_ru = "авто" if self.mode == "auto" else "вручную"
        mode_en = "auto" if self.mode == "auto" else "manual"
        if compact:
            date = self.timestamp.astimezone().strftime("%d.%m %H:%M")
            return (f"{date} · {mode_ru}" + (" · замечания" if self.issues else "")
                    if language == "ru" else
                    f"{date} · {mode_en}" + (" · issues" if self.issues else ""))
        if language == "ru":
            return f"{date} · {mode_ru}" + (" · с замечаниями" if self.issues else "")
        return f"{date} · {mode_en}" + (" · with issues" if self.issues else "")


def pass_completed(attempted: int, already_read: int) -> bool:
    """Do not report a completely deferred/failed run as a last pass."""
    return attempted > 0 or already_read > 0


class LastPassStore:
    def __init__(self, path: Path | None = None):
        self.path = path if path is not None else data_dir() / "last-pass.json"

    def load(self) -> LastPass | None:
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(obj, dict) or obj.get("mode") not in ("auto", "manual"):
                return None
            if not isinstance(obj.get("timestamp"), str):
                return None
            when = datetime.fromisoformat(obj["timestamp"])
            if when.tzinfo is None or when.utcoffset() is None:
                return None
            if type(obj.get("issues")) is not bool:
                return None
            return LastPass(timestamp=when, mode=obj["mode"], issues=obj["issues"])
        except (OSError, ValueError, TypeError, OverflowError):
            return None

    def record(self, *, mode: str, issues: bool, when: datetime | None = None) -> LastPass:
        if mode not in ("auto", "manual"):
            raise ValueError("Unknown mark-read mode")
        now = (when or datetime.now().astimezone())
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Pass timestamp must include a timezone")
        state = LastPass(now, mode, bool(issues))
        payload = {"timestamp": state.timestamp.isoformat(timespec="seconds"),
                   "mode": state.mode, "issues": state.issues}
        atomic_write(self.path, (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        return state
