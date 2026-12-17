"""A private owner confirmation is valid for one exact local configuration."""

import hashlib
import json
from pathlib import Path
from typing import Any

from .observer import Plan

ROOT = Path("/monitor")


def configured(owner: int, bot: int) -> Plan:
    return Plan.load(json.loads((ROOT / "route.json").read_text()), owner, bot)


def approval_key(bot: int) -> str:
    return f"monitor:approved:{bot}"


def fingerprint(plan: Plan) -> bytes:
    raw = json.dumps([plan.route, plan.nodes], sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest().encode()


def authorized(plan: Plan, value: bytes | str | None) -> bool:
    return (value.encode() if isinstance(value, str) else value) == fingerprint(plan)


def owner_request(owner: int, sender: int, chat: int, private: bool, is_owner: bool) -> bool:
    return private and is_owner and owner == sender == chat and owner > 0


def matches_target(plan: Plan, target: Any) -> bool:
    if target.id != plan.chat:
        return False
    if plan.topic is not None:
        return target.type == "supergroup" and target.is_forum is True
    return (
        target.type in ("group", "supergroup")
        and not target.is_forum
        and not target.username
        and not target.active_usernames
    )
