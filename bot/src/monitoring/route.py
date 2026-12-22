"""A private owner confirmation is valid for one exact local configuration."""

import hashlib
import json
import re
import secrets
from dataclasses import replace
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


def destination(plan: Plan, session: str) -> Plan:
    _, sep, chat = session.partition(":")
    if not sep:
        return plan
    if (
        plan.topic is not None
        or not re.fullmatch(r"-100[1-9][0-9]{5,12}", chat)
        or int(chat) == plan.chat
    ):
        raise ValueError
    return replace(plan, chat=int(chat))


def binding(plan: Plan, session: str) -> bytes:
    target = destination(plan, session)
    if target == plan:
        return fingerprint(plan)
    return hashlib.sha256(fingerprint(plan) + fingerprint(target)).hexdigest().encode()


def new_approval(plan: Plan, migrated: int | None = None) -> bytes:
    session = secrets.token_hex(16)
    if migrated is not None:
        session += f":{migrated}"
    return binding(plan, session) + b":" + session.encode()


def activation(plan: Plan, value: bytes | str | None) -> str | None:
    raw = value.encode() if isinstance(value, str) else value
    if not raw:
        return None
    route, sep, nonce = raw.partition(b":")
    if not sep:
        return "" if route == fingerprint(plan) else None
    if not re.fullmatch(rb"[0-9a-f]{32}(?::-?[0-9]{1,16})?", nonce):
        return None
    session = nonce.decode()
    try:
        return session if route == binding(plan, session) else None
    except ValueError:
        return None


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
