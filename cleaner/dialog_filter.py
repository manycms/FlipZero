"""Read-only Telegram membership hints; filtering itself never modifies Telegram."""
from __future__ import annotations

from collections import Counter


def unavailable_reason(dialog) -> str | None:
    """Conservative flags from the Telegram entity, not guessed from unread count.

    An archived chat remains active. A group with unread=0 remains active.
    """
    entity = getattr(dialog, "entity", None)
    if entity is None:
        return "no_entity"
    if type(entity).__name__ in {"ChatForbidden", "ChannelForbidden", "ChatEmpty"}:
        return "forbidden"
    if getattr(entity, "left", False):
        return "left"
    if getattr(entity, "kicked", False):
        return "kicked"
    if getattr(entity, "deactivated", False):
        return "deactivated"
    if getattr(entity, "migrated_to", None) is not None:
        return "migrated"
    return None


def split_active_dialogs(dialogs):
    """(active list, reason counts, excluded IDs)."""
    active, reasons, excluded = [], Counter(), {}
    for dialog in dialogs:
        reason = unavailable_reason(dialog)
        if reason:
            reasons[reason] += 1
            excluded[str(dialog.id)] = reason
        else:
            active.append(dialog)
    return active, dict(reasons), excluded
