"""One local, owner-configured route. No admin fanout or default notification route."""

import asyncio
import fcntl
import json
import os
import re
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .engine import (
    CT,
    KINDS,
    State,
    accept,
    connected,
    external,
    problems,
    profile,
    text,
    valid,
    watchdog,
)
from .evidence import appendix
from .history import transition
from .ip_status import extra_block, incident, ip_card, remember
from .metrics import label, validate_rule
from .notices import annotate, named, vpn_state

Publish = Callable[[int, int | None, str, int | None], Awaitable[int]]


def validate_node(node: str, spec: State) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,23}", node):
        raise ValueError
    if not isinstance(spec, dict) or set(spec) != {"roles", "streams"}:
        raise ValueError
    roles, streams = spec["roles"], spec["streams"]
    if (
        not isinstance(roles, list)
        or not 1 <= len(roles) <= 8
        or not all(isinstance(r, str) and re.fullmatch("[a-z][a-z0-9-]{0,15}", r) for r in roles)
    ):
        raise ValueError
    if not isinstance(streams, dict) or not 1 <= len(streams) <= 32:
        raise ValueError
    for name, rule in streams.items():
        if name == CT or external(name):
            minimum = 10 if name == "HTTPS" else 30
            if type(rule) is not int or not (rule == 10 if name == CT else minimum <= rule <= 600):
                raise ValueError
        else:
            validate_rule(name, rule)


@dataclass(frozen=True)
class Plan:
    owner: int
    bot: int
    chat: int
    topic: int | None
    nodes: dict[str, State]

    @classmethod
    def load(cls, raw: State, owner: int, bot: int) -> "Plan":
        if raw.keys() != {"owner", "bot", "chat", "topic", "nodes"}:
            raise ValueError
        plan = cls(**raw)
        if not (
            all(type(x) is int for x in (plan.owner, plan.bot, plan.chat))
            and plan.owner == owner > 0
            and plan.bot == bot > 0
            and -(2**52) < plan.chat < 0
            and (
                plan.topic is None
                or (
                    type(plan.topic) is int
                    and 1 < plan.topic < 2**31
                    and re.fullmatch(r"-100[1-9][0-9]{5,12}", str(plan.chat))
                )
            )
            and isinstance(plan.nodes, dict)
            and 0 < len(plan.nodes) <= 64
        ):
            raise ValueError
        for node, spec in plan.nodes.items():
            validate_node(node, spec)
        return plan

    @property
    def route(self) -> list[int | None]:
        return [self.owner, self.bot, self.chat, self.topic]


def read_record(path: Path) -> State:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError
        data = f.read(2049)
    if len(data) > 2048:
        raise ValueError
    parsed = json.loads(data)
    if not isinstance(parsed, dict):
        raise ValueError
    return parsed


def records(folder: Path, key: str, now: int, since: int) -> list[State]:
    # Accept only recent, atomic snapshots from the per-source read-only inbox.
    rows: list[State] = []
    if folder.is_symlink() or folder.parent.is_symlink():
        return rows
    try:
        paths = list(folder.glob("*.json"))
    except OSError:
        return rows
    for p in paths:
        if not re.fullmatch("[0-9]{10}", p.stem) or not since < int(p.stem) <= now:
            continue
        try:
            row = read_record(p)
            if row.get("at") == int(p.stem) and valid(key, row):
                rows.append(row)
        except (OSError, ValueError, RecursionError):
            continue
    return sorted(rows, key=lambda row: row["at"])


def timeout_for(key: str, spec: Any) -> int:
    if isinstance(spec, dict):
        return max(30, 3 * int(spec["period"]))
    if key == "HTTPS":
        return 3 * int(spec) + 15
    return 40 if key == CT else 2 * int(spec) + 90


def reduce_batch(node: State, sources: State, batch: list[tuple[int, str, State]]) -> None:
    streams, pending = node["streams"], node["pending"]
    # Fold in event-time order. A failure followed by recovery in the same
    # minute must still be observable even though only one summary is sent.
    for at, key, row in sorted(batch, key=lambda event: event[0]):
        spec = sources[key]
        rule = spec if isinstance(spec, dict) else None
        accept(streams[key], key, row, timeout_for(key, spec), rule)
        if profile(key):
            remember(node, key)
            if "ip_history" in node and streams[key].get("control") and row["result"] == "control":
                pending["control"] = [incident(node), at]
        for kind, detail in problems(streams).items():
            if kind == "control":
                continue
            if (
                kind == "slow"
                and kind in pending
                and not any(s.get("slow_n") == 3 for s in streams.values())
            ):
                continue
            if kind in ("vpn", "https") and kind in pending and row.get("result") != "down":
                # Preserve the symptom if recovery also arrives in this batch.
                continue
            pending[kind] = [detail, pending.get(kind, [None, at])[1]]


def observe(node: State, sources: State, folder: Path, now: int) -> None:
    streams = node.setdefault("streams", {})
    node.setdefault("pending", {})
    if set(streams) - sources.keys():
        # Removing a source is not proof of recovery.
        raise ValueError("Monitoring inventory changed; review active incidents")
    batch: list[tuple[int, str, State]] = []
    for key, spec in sources.items():
        s = streams.setdefault(key, {})
        timeout = timeout_for(key, spec)
        since = max(s.get("at", 0), now - max(timeout, 120))
        for row in records(folder / key, key, now, since):
            batch.append((row["at"], key, row))
    reduce_batch(node, sources, batch)
    for key, spec in sources.items():
        watchdog(streams[key], key, now, timeout_for(key, spec))
    node["current"] = problems(streams)
    if "ip_history" in node:
        members = node["ip_history"]["profiles"]
        if any(streams[k].get("control_n") != -2 for k in members):
            node["current"]["control"] = incident(node)
    # A missing feed never closes an incident on stale good samples.
    for key, old in node.get("sent", {}).items():
        if streams.get(key, {}).get("metrics"):
            node["current"].setdefault(key, old["detail"])

    track_incidents(node, now)


def track_incidents(node: State, now: int) -> None:
    book = node.setdefault("history", {})
    current = node["current"]
    pending = node["pending"]
    for key in current.keys() | pending.keys() | book.get("active", {}).keys():
        title = KINDS.get(key) or label(key)
        if key == "vpn":
            title = "Сбой VPN"
        if key in current or key in pending:
            start = pending[key][1] if key in pending else now
            if key == "vpn":
                start = min(
                    [start]
                    + [
                        s["vpn_start"]
                        for s in node.get("streams", {}).values()
                        if s.get("vpn") and "vpn_start" in s
                    ]
                )
            if key == "control":
                start = node.get("ip_history", {}).get("start", start)
            # A failed Telegram send can leave a transient symptom pending for many ticks.
            if key in current or not any(
                row[:2] == [title, start] for row in book.get("closed", [])
            ):
                transition(book, key, title, start)
        if key not in current:
            transition(book, key, title, now, now)


def save(path: Path, state: State) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as out:
        json.dump(state, out)
        out.flush()
        os.fsync(out.fileno())
    tmp.replace(path)


def message(node: State, name: str, kind: str, detail: str, at: int) -> str:
    if kind == "control" and "ip_history" in node:
        return ip_card(node, detail, at, name, [k for k in node["streams"] if profile(k)])
    return text(name, kind, detail, at, node["streams"])


def confirming(node: State, kind: str) -> bool:
    """Keep the original warning visible until the second clean observation."""
    streams = node["streams"]
    if kind == "control" and "ip_history" in node:
        members = node["ip_history"]["profiles"]
        return all(streams[k].get("control_n", 0) < 0 for k in members)
    if kind == "slow":
        return all(s.get("slow_n") == -1 for s in streams.values() if s.get("slow"))
    if kind == "vpn":
        affected, _ = vpn_state(node)
        return bool(affected) and all(streams[k].get("result") == "ok" for k in affected)
    return False


def notification(node: State, kind: str, old: State, now: int) -> tuple[str, int] | None:
    detail = node["current"].get(kind, "")
    pending = node["pending"].get(kind)
    if detail and confirming(node, kind):
        if old:
            return None
        # A failed send or a batch can leave the initial warning unpublished.
        if pending:
            return pending[0], pending[1]
    if pending and not old:
        previous, now = pending
        detail = detail or previous
    if kind == "control" and kind in node["current"] and "ip_history" in node:
        now = node["ip_history"]["last"]
    return detail, now


def with_evidence(
    node: State, kind: str, old: State, body: str, detail: str
) -> tuple[str, list[str]]:
    members: list[str] = []
    participants: list[str] = []
    if kind in ("control", "vpn", "slow"):
        profiles = {k: s for k, s in node["streams"].items() if profile(k)}
        participants = sorted(k for k, s in profiles.items() if s.get(kind))
        if kind == "control":
            participants = [
                k
                for k in sorted(node.get("ip_history", {}).get("profiles", {}))
                if profiles[k].get("control_n", 0) > 0
            ] or participants
        previous = old.get("members", [])
        members = sorted(set(previous + participants))
        extra = appendix(profiles, participants if detail else members, not detail, kind)
        if extra:
            start_body, footer = body.rsplit("\n\n", 1)
            body = start_body + extra_block(extra, 3700 - len(body)) + "\n\n" + footer
    return named(body), members if participants else []


async def deliver(
    node: State, name: str, plan: Plan, publish: Publish, now: int, commit: Callable[[], None]
) -> int:
    sent = node.setdefault("sent", {})
    errors = 0
    for kind in sorted(set(sent) | node["current"].keys() | node["pending"].keys()):
        old = sent.get(kind, {})
        notice = notification(node, kind, old, now)
        if notice is None:
            continue
        detail, at = notice
        refresh = kind == "control" and detail and at // 60 != old.get("minute")
        affected, total = vpn_state(node)
        active = node.get("history", {}).get("active", {}).get(kind)
        start = old.get("started") or (active[1] if active else at)
        escalate = (
            kind == "vpn"
            and total
            and bool(old)
            and not old.get("total", False)
            and detail != old.get("detail")
        )
        reminder = (
            kind == "vpn"
            and bool(old)
            and bool(detail)
            and not old.get("reminded")
            and now - start >= 3600
            and not escalate
            and any(node["streams"][k].get("result") in ("down", "exit") for k in affected)
        )
        if detail == old.get("detail", "") and not (refresh or escalate or reminder):
            node["pending"].pop(kind, None)
            continue
        body = message(node, name, kind, detail, at)
        if kind == "vpn":
            body = annotate(body, old, affected, start, at, not detail, reminder)
        body, members = with_evidence(node, kind, old, body, detail)
        try:
            mid = await publish(
                plan.chat,
                plan.topic,
                body,
                old.get("id") if detail and not (escalate or reminder) else None,
            )
        except Exception:
            errors += 1
            continue
        if detail:
            sent[kind] = {"id": mid, "detail": detail, "minute": at // 60}
            if members:
                sent[kind]["members"] = members
            if kind == "vpn":
                sent[kind].update(
                    started=start,
                    affected=affected,
                    total=total or (old.get("total", False) and affected == old.get("affected")),
                    reminded=bool(
                        reminder or old.get("reminded") or (escalate and now - start >= 3600)
                    ),
                )
        else:
            sent.pop(kind, None)
            if kind == "control":
                node.pop("ip_history", None)
        node["pending"].pop(kind, None)
        commit()
    return errors


async def tick(
    plan: Plan,
    inbox: Path,
    store: Path,
    now: int,
    publish: Publish,
    *,
    session: str = "",
    delivery_chat: int | None = None,
) -> int:
    with (store / "monitor.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        path = store / "monitor.json"
        state: dict[str, Any] = (
            json.loads(path.read_text()) if path.exists() else {"route": plan.route, "nodes": {}}
        )
        if state["route"] != plan.route or set(state["nodes"]) - plan.nodes.keys():
            raise ValueError("Monitoring route or inventory changed; archive old state first")
        # Message IDs belong to one chat. Preserve the probe history, but
        # announce active incidents anew after a confirmed migration.
        chat = delivery_chat if delivery_chat is not None else plan.chat
        if state.get("delivery_chat", plan.chat) != chat:
            for node in state["nodes"].values():
                node["sent"] = {}
        state["delivery_chat"] = chat
        for name, spec in plan.nodes.items():
            node = state["nodes"].setdefault(name, {})
            await asyncio.to_thread(observe, node, spec["streams"], inbox / name, now)
        save(path, state)
        errors = 0
        if session and state.get("announced") != session:
            try:
                await publish(plan.chat, plan.topic, connected(state["nodes"], now), None)
            except Exception:
                errors += 1  # Do not suppress incident delivery if the greeting fails.
            else:
                state["announced"] = session
                save(path, state)
        for name, node in state["nodes"].items():
            errors += await deliver(node, name, plan, publish, now, lambda: save(path, state))
        return errors
