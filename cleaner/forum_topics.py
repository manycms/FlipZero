"""Small, pure helpers for Telegram forum topics.

Forum topics have independent read pointers and counters. The parent dialog unread
count is NOT a substitute for topic-level unread state.
"""
from __future__ import annotations

from datetime import datetime


def is_forum(dialog) -> bool:
    return bool(getattr(getattr(dialog, 'entity', None), 'forum', False))


def topic_summary(topic) -> dict:
    """Return only non-sensitive metadata. Never retrieve message bodies."""
    return {
        'id': int(topic.id),
        'name': str(getattr(topic, 'title', '') or ('Общая' if int(topic.id) == 1 else 'Тема'))[:90],
        'unread': max(0, int(getattr(topic, 'unread_count', 0) or 0)),
        'top_message': int(getattr(topic, 'top_message', 0) or 0),
        'read_inbox_max_id': int(getattr(topic, 'read_inbox_max_id', 0) or 0),
    }


def page_offset(topic, messages) -> tuple[int, int, int]:
    """Use the last message's date (not the forum's creation date) for pagination."""
    message_id = int(getattr(topic, 'top_message', 0) or 0)
    message = next((m for m in messages if int(getattr(m, 'id', -1)) == message_id), None)
    date = getattr(message, 'date', None) or getattr(topic, 'date', 0)
    if isinstance(date, datetime):
        timestamp = int(date.timestamp())
    else:
        timestamp = int(date or 0)
    return timestamp, message_id, int(topic.id)


def overview(topics: list[dict]) -> dict:
    unread = [t for t in topics if t['unread'] > 0]
    return {'total': len(topics), 'unread_topics': len(unread),
            'unread_messages': sum(t['unread'] for t in unread),
            'names': [t['name'] for t in unread[:8]]}


def topic_outcome_labels(before: list[dict], after: list[dict]) -> dict[int, str]:
    """Classify per-topic results by verified server counters, never by attempted writes."""
    after_by_id = {int(t["id"]): t for t in after}
    outcomes = {}
    for item in before:
        ident = int(item["id"])
        old = int(item.get("unread", 0))
        current = after_by_id.get(ident)
        if current is None:
            outcomes[ident] = "not_verified"
        elif old == 0 and int(current.get("unread", 0)) == 0:
            outcomes[ident] = "already_read"
        elif int(current.get("unread", 0)) == 0:
            outcomes[ident] = "verified"
        else:
            outcomes[ident] = "still_unread"
    return outcomes
