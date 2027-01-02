"""Presentation and delivery decisions for a single monitoring incident."""

import json
import os
import re
from html import escape
from typing import Any

from .engine import profile
from .ip_status import duration

State = dict[str, Any]


def profile_labels() -> dict[str, str]:
    try:
        labels = json.loads(os.getenv("DOBBY_MONITOR_LABELS", "{}"))
    except ValueError:
        return {}
    if not isinstance(labels, dict):
        return {}
    return {
        k: v
        for k, v in labels.items()
        if profile(k)
        and isinstance(v, str)
        and 0 < len(v) <= 45
        and v.isprintable()
        and "[" not in v
        and "]" not in v
    }


def named(body: str) -> str:
    labels = profile_labels()
    if not labels:
        return body

    def replace(match: re.Match[str]) -> str:
        key = match[0]
        return escape(labels.get(key, key))

    rendered = re.sub(
        r"(?<![\w.-])(?:OUTLINE|XRAY|TRUST_TUNNEL)(?:\.[a-z][a-z0-9-]{0,15})?(?![\w-])",
        replace,
        body,
    )
    return rendered if len(rendered) <= 4000 else body


def vpn_state(node: State) -> tuple[list[str], bool]:
    profiles = {k: s for k, s in node["streams"].items() if profile(k)}
    affected = sorted(k for k, s in profiles.items() if s.get("vpn"))
    total = bool(profiles) and all(
        s.get("vpn") and s.get("result") == "down" for s in profiles.values()
    )
    return affected, total


def annotate(
    body: str,
    old: State,
    affected: list[str],
    started: int,
    at: int,
    recovery: bool,
    reminder: bool,
) -> str:
    if recovery:
        if started:
            head, footer = body.rsplit("\n\n", 1)
            elapsed = duration(at - started)
            return f"{head}\n\nМониторинг не мог подтвердить работу VPN {elapsed}.\n{footer}"
    elif reminder:
        return "<b>[[icon:bell|🔔]] Напоминание о сбое</b>\n" + body
    elif affected and set(affected) < set(old.get("affected", [])):
        return "<b>[[icon:net|🌐]] VPN частично восстановлен</b>\n" + body
    return body
