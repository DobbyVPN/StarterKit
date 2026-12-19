"""A private owner confirmation is valid for one exact local configuration."""

import hashlib
import json
import re
import secrets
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


def new_approval(plan: Plan) -> bytes:
    return fingerprint(plan) + b":" + secrets.token_hex(16).encode()


def activation(plan: Plan, value: bytes | str | None) -> str | None:
    raw = value.encode() if isinstance(value, str) else value
    if not raw:
        return None
    route, sep, nonce = raw.partition(b":")
    if route != fingerprint(plan):
        return None
    if not sep:
        return ""  # Existing approvals stay valid without sending an unsolicited greeting.
    return nonce.decode() if re.fullmatch(rb"[0-9a-f]{32}", nonce) else None


def authorized(plan: Plan, value: bytes | str | None) -> bool:
    return activation(plan, value) is not None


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
