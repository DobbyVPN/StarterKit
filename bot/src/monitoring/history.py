"""Bounded incident history. Never persist free-form alert bodies or customer records."""

from typing import Any

HISTORY = "starterkit:ops:history:v1"
History = dict[str, Any]


def transition(book: History, key: str, title: str, start: int, end: int = 0) -> None:
    active = book.setdefault("active", {})
    closed = book.setdefault("closed", [])
    if end:
        if key in active:
            label, since = active.pop(key)
            closed.insert(0, [label, since, max(since, end)])
            del closed[30:]
    else:
        active[key] = [title, active.get(key, [title, start])[1]]


def entries(book: History) -> list[list[Any]]:
    return [[*row, 0] for row in book.get("active", {}).values()] + list(book.get("closed", []))
