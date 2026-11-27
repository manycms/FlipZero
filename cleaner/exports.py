"""Safe Windows-compatible timestamped export filename."""
from __future__ import annotations
from datetime import datetime


def export_filename(now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")
    return f"FlipZero-{stamp}.txt"
