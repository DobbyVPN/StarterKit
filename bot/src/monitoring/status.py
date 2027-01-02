"""Small owner-only snapshot. No inbox or state mount in the bot container."""

import json
from datetime import datetime
from pathlib import Path

from .engine import MSK, State, profile, summary
from .evidence import PERIODS, stats
from .history import entries
from .observer import Plan
from .quality import quality
from .route import fingerprint


def status_key(plan: Plan, session: str) -> str:
    return f"monitor:status:{fingerprint(plan).decode()}:{session}"


def snapshot(plan: Plan, store: Path, now: int, panel: State | None = None) -> str:
    state = json.loads((store / "monitor.json").read_text())
    if state["route"] != plan.route or state["nodes"].keys() != plan.nodes.keys():
        raise ValueError
    streams: list[State] = []
    issues = 0
    for name, node in state["nodes"].items():
        if node["streams"].keys() != plan.nodes[name]["streams"].keys():
            raise ValueError
        issues += len(node["current"])
        streams.extend(s for k, s in node["streams"].items() if profile(k))
    if panel is not None:
        panel.update(
            at=now,
            last=max((s.get("at", 0) for s in streams), default=0) or now,
            profiles=[
                [
                    key,
                    "direct" if s.get("direct") and s.get("result") == "exit" else s.get("result"),
                    bool(s.get("vpn")),
                ]
                for node in state["nodes"].values()
                for key, s in node["streams"].items()
                if profile(key)
            ],
            breakdown=[
                [name, key, {period: stats(s, now, seconds) for period, seconds in PERIODS.items()}]
                for name, node in state["nodes"].items()
                for key, s in node["streams"].items()
                if profile(key)
            ],
            services=sorted(
                {(c[1], c[2]) for s in streams for c in s.get("latest", {}).get("calls", [])}
            ),
            country=any(s.get("non_ru") for s in streams),
            incidents=[
                row for node in state["nodes"].values() for row in entries(node.get("history", {}))
            ],
        )
    lines = []
    if streams:
        lines.append(summary(streams))
        missing = sum(s.get("result") in (None, "missing") for s in streams)
        if missing:
            lines.append(f"Без свежих данных — {missing}")
        lines.extend(quality(streams, now))
        last = max(s.get("at", 0) for s in streams)
        if last:
            lines.append(
                f"Последний отчёт VPN — {datetime.fromtimestamp(last, MSK):%d.%m.%Y %H:%M} МСК"
            )
    lines.append(f"Открытых инцидентов — {issues}")
    lines.append(f"Обработано в {datetime.fromtimestamp(now, MSK):%H:%M} МСК")
    return "\n".join(lines)
