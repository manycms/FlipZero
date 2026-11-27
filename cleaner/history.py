"""Local activity journal with optional calendar-age retention.

Unlike pre-1.5 versions this module does NOT silently discard records after 350
messages. The UI still renders only the most recent entries for responsiveness.
"""
from __future__ import annotations

import json
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

from .config import atomic_write, data_dir


def valid_retention(days: object) -> int | None:
    """None means never, 30/90/365 days are the permitted ages."""
    if days is None:
        return None
    if type(days) is int and days in (30, 90, 365):
        return days
    return 90


class HistoryStore:
    def __init__(self, path: Path | None = None):
        self.path = path if path is not None else data_dir() / "history.jsonl"

    def _iter_rows(self) -> Iterator[dict]:
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                for line in stream:
                    try:
                        record = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(record, dict) and isinstance(record.get("message"), str):
                        yield record
        except FileNotFoundError:
            return
        except OSError:
            return

    def read(self, limit: int | None = 350) -> list[dict]:
        if limit is None:
            return list(self._iter_rows())
        if limit <= 0:
            return []
        return list(deque(self._iter_rows(), maxlen=limit))

    def read_all(self) -> list[dict]:
        return self.read(limit=None)

    def append(self, message: str, *, mode: str = "info") -> None:
        record = {"time": datetime.now().isoformat(timespec="seconds"),
                  "mode": mode, "message": message[:700]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Append only; do not rewrite an ever-growing journal on each event.
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    def cleanup(self, retention_days: int | None, *, now: datetime | None = None) -> int:
        retention_days = valid_retention(retention_days)
        if retention_days is None or not self.path.is_file():
            return 0
        now = now or datetime.now()
        if now.tzinfo is not None:
            now = now.astimezone().replace(tzinfo=None)
        cutoff = now - timedelta(days=retention_days)
        kept = []
        removed = 0
        for record in self._iter_rows():
            try:
                timestamp = datetime.fromisoformat(record.get("time", ""))
                if timestamp.tzinfo is not None:
                    timestamp = timestamp.astimezone().replace(tzinfo=None)
                expired = timestamp < cutoff
            except (TypeError, ValueError, OverflowError):
                # Unknown age: preserve the entry rather than silently lose it.
                expired = False
            if expired:
                removed += 1
            else:
                kept.append(record)
        if removed:
            data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept)
            atomic_write(self.path, data.encode("utf-8"))
        return removed

    def clear(self) -> None:
        atomic_write(self.path, b"")
