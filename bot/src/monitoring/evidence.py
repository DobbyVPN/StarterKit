"""Bounded observation data. Never forward a URL, IP, payload or exception message."""

import re
from statistics import median
from typing import Any

State = dict[str, Any]
HOSTS = {"ipify": "api.ipify.org", "aws": "checkip.amazonaws.com", "cf": "www.cloudflare.com"}
ROLES = {"primary": "Основной", "backup": "Резервный", "country": "Страна"}
STAGES = {"before": "До VPN", "vpn": "Через VPN", "after": "После VPN"}
PHASES = {
    "dns": "DNS",
    "tcp": "TCP",
    "tls": "TLS",
    "response": "HTTPS",
    "helper": "Запуск проверки",
}
CODES = {
    "-",
    "EAI_AGAIN",
    "EAI_FAIL",
    "EAI_NONAME",
    "EAI_SYSTEM",
    "ETIMEDOUT",
    "CERT",
    "SSL",
    "OTHER",
    "DEADLINE",
    "ECONNRESET",
    "ECONNREFUSED",
    "EPIPE",
    "ENETUNREACH",
    "EHOSTUNREACH",
    "EACCES",
}
PERIODS = {"hour": 3600, "day": 86400, "week": 604800}


DNS_SERVERS = {"q": "Quad9 9.9.9.9", "c": "Cloudflare 1.1.1.1"}
PATH = re.compile(r"[qc]@(?:eth0|dobby[0-9]{1,6})")


def valid_paths(row: State) -> bool:
    if "dns_paths" not in row:
        return True
    paths = row["dns_paths"]
    if not isinstance(paths, list) or len(paths) != len(row["calls"]):
        return False
    for call, group in zip(row["calls"], paths, strict=True):
        if not isinstance(group, list) or len(group) != len(call[-1]):
            return False
        for path in group:
            if not isinstance(path, str):
                return False
            if path and (
                call[2] == "custom"
                or len(path.split(",")) > 2
                or not all(PATH.fullmatch(x) for x in path.split(","))
            ):
                return False
    return True


def path_text(path: str) -> str:
    if not path:
        return "сервер и интерфейс не подтверждены"
    result = []
    for item in path.split(","):
        alias, interface = item.split("@")
        result.append(f"{DNS_SERVERS[alias]} через {interface}")
    return " → ".join(result)


def valid_calls(row: State) -> bool:
    if "cycle" in row and not (type(row["cycle"]) is int and 0 < row["cycle"] <= row["at"]):
        return False
    if "calls" not in row:
        return "stub" not in row and "dns_paths" not in row
    calls = row["calls"]
    if (
        type(row.get("stub")) is not bool
        or not isinstance(calls, list)
        or not 1 <= len(calls) <= 10
    ):
        return False
    for item in calls:
        if (
            not isinstance(item, list)
            or len(item) != 8
            or not all(isinstance(s, str) for s in item[:6])
        ):
            return False
        stage, source, alias, phase, outcome, code, elapsed, dns = item
        if (
            stage not in STAGES
            or source not in ROLES
            or alias not in (*HOSTS, "custom")
            or phase not in PHASES
            or code not in CODES
        ):
            return False
        if outcome not in (
            "ok",
            "dns",
            "dns_timeout",
            "tcp",
            "tls",
            "response_timeout",
            "invalid",
            "unknown",
        ) and not re.fullmatch("http_[1-5][0-9]{2}", outcome):
            return False
        if (
            not isinstance(dns, list)
            or len(dns) > 2
            or not all(type(v) is int and 0 <= v <= 120000 for v in [elapsed, *dns])
        ):
            return False
    return valid_paths(row)


def seconds(ms: float) -> str:
    return f"{ms / 1000:.2f}".replace(".", ",")


def calls_text(row: State) -> str:
    lines = []
    for index, call in enumerate(row.get("calls", [])):
        stage, source, alias, phase, outcome, code, elapsed, dns = call
        if outcome == "ok" and len(dns) < 2 and (elapsed < 3500 or stage != "vpn"):
            continue
        service = HOSTS.get(alias, ROLES[source])
        result = code if code != "-" else outcome.replace("http_", "HTTP ")
        if outcome == "ok":
            result = "успех после повтора" if len(dns) > 1 else "HTTP 200"
        if phase == "dns":
            result += " (HTTPS пропущен)"
        lines.append(f"{STAGES[stage]} → {service}, {PHASES[phase]} {result}, {elapsed} мс")
        if phase == "dns" or len(dns) > 1 or sum(dns) >= 1000:
            attempts = row["dns_paths"][index] if "dns_paths" in row else [""] * len(dns)
            if not attempts:
                lines.append("DNS — " + path_text(""))
            for i, (path, ms) in enumerate(zip(attempts, dns, strict=True), 1):
                lines.append(f"DNS {i} — {path_text(path)}, {ms} мс")
    return "\n".join(lines)


def record(s: State, row: State) -> None:
    at = row["at"]
    s["cycle"] = row.get("cycle")
    s["latest"] = row
    calls = row.get("calls", [])
    errors = set()
    for stage, _, _, phase, outcome, _, _, dns in calls:
        if len(dns) > 1:
            errors.add("dns")
        if outcome != "ok":
            errors.add(phase)
    for _, cause in row.get("issues", {}).values():
        if cause.startswith("dns"):
            errors.add("dns")
        elif cause.startswith(("http_", "response", "invalid")):
            errors.add("response")
        elif cause in ("tls", "tcp"):
            errors.add(cause)
    timing = row.get("timing", [])
    if timing and timing[2]:
        errors.add("dns")
    retry = "dns_retry_ms" in row or any(len(c[-1]) > 1 for c in calls)
    flags = sum(1 << i for i, k in enumerate(("dns", "tcp", "tls", "response")) if k in errors)
    samples = s.setdefault("samples", [])
    samples.append([at, row["result"], *(timing[:2] or [None, None]), flags, int(retry)])
    while samples and samples[0][0] <= at - 604800:
        samples.pop(0)
    del samples[:-20161]  # 7 days at the minimum supported interval.


def stats(s: State, now: int, period: int) -> State:
    rows = [r for r in s.get("samples", []) if now - period < r[0] <= now]
    if not rows:
        return {}
    timed = [r for r in rows if r[1] == "ok" and r[2] is not None]
    return {
        "total": len(rows),
        "ok": sum(r[1] == "ok" for r in rows),
        "down": sum(r[1] == "down" for r in rows),
        "exit": sum(r[1] == "exit" for r in rows),
        "errors": [sum(bool(r[4] & (1 << i)) for r in rows) for i in range(4)],
        "retries": sum(r[5] for r in rows),
        "recovered": sum(r[5] for r in rows if r[1] == "ok"),
        "connect": round(sum(r[2] for r in timed) / len(timed)) if timed else None,
        "response": median(r[3] for r in timed) if timed else None,
        "last": max((r[0] for r in rows if r[1] != "ok" or r[4]), default=0),
        "first": rows[0][0],
    }


def compare(states: State, keys: list[str], cycle: int | None) -> str:
    if not cycle:
        return ""
    other = [s for k, s in states.items() if k not in keys]
    if not other:
        return ""
    same = [s["result"] for s in other if s.get("cycle") == cycle and s.get("result") != "missing"]
    good = same.count("ok")
    failed = same.count("down") + same.count("exit")
    return (
        f"[[icon:stats|📊]] Остальные профили в этом цикле\n"
        f"Успешно — {good}, сбой — {failed}, без подтверждения — {len(other) - good - failed}"
    )


def slow_detail(states: State) -> str:
    lines = [
        "[[icon:search|🔍]] Проверка",
        "Запуск профиля и запросы через VPN",
        "[[icon:shield|🛡️]] Ожидалось",
        "Подключение быстрее 10 с, проверка быстрее 4,5 с.",
        "[[icon:clock|🕓]] Получено",
        "Порог превышен три раза подряд.",
    ]
    for name, s in sorted(states.items()):
        if not s.get("slow"):
            continue
        rows = s.get("slow_window", [])
        lines.append(name)
        if not rows:
            continue
        for i, title in ((2, "Подключение"), (3, "Проверка")):
            baseline = [
                r[i]
                for r in s["samples"]
                if rows[0][0] - 3600 < r[0] < rows[0][0] and r[1] == "ok" and r[i] is not None
            ]
            typical = (
                f" (медиана за предыдущий час — {seconds(median(baseline))} с)" if baseline else ""
            )
            lines.append(title + " — " + " / ".join(seconds(r[i]) for r in rows) + " с" + typical)
        if sum(map(len, lines)) > 1900:
            lines.append("Остальные результаты в /monitor")
            break
    lines.extend(
        [
            "[[icon:logs|📋]] Как измерено",
            "От запуска до подтверждения профиля. Затем общее время "
            "параллельных запросов с повторами, без паузы 0,5 с.",
        ]
    )
    return "\n".join(lines)


def appendix(states: State, names: list[str], recovered: bool, kind: str) -> str:
    if not names:
        return ""
    rows = {
        k: states[k].get("latest", {}) if recovered else states[k].get(kind + "_evidence", {})
        for k in names
        if k in states
    }
    if not any(rows.values()):
        return ""
    latest = max(rows.values(), key=lambda row: row.get("at", 0))
    comparison = compare(states, names, latest.get("cycle"))
    parts = [comparison] if comparison else []
    if recovered and len(states) > 1:
        parts.append("[[icon:status_check|✅]] Повторная проверка\n" + ", ".join(sorted(rows)))
    traces = []
    times = []
    for name, row in sorted(rows.items()):
        if "timing" in row and (kind != "slow" or recovered):
            a, b, _ = row["timing"]
            times.append(f"{name} — {seconds(a)} с / {seconds(b)} с")
        if not recovered and (info := calls_text(row)):
            traces.append(name + "\n" + info)
    if times:
        parts.append("[[icon:clock|🕓]] Подключение / проверка\n" + "\n".join(times))
    if traces:
        parts.append(
            "[[icon:logs|📋]] Диагностика\n"
            "DNS до 1 с за попытку, запрос до 6 с.\n" + "\n".join(traces)
        )
    return "\n\n".join(parts)
