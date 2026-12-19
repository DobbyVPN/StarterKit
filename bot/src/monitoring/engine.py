"""Pure incident reducer. Input records contain neither Telegram routes nor free-form text."""

import re
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any

from .metrics import label, measure, symptom, valid_value

State = dict[str, Any]
PROTOCOLS = ("OUTLINE", "XRAY", "TRUST_TUNNEL")
CT = "conntrack"
MSK = timezone(timedelta(hours=3))
KINDS = {
    "vpn": "VPN",
    "https": "Внешний HTTPS-сервис",
    "checker": "Проверяющий",
    "selection": "Выбор профиля",
    "control": "Контрольная цель",
    CT: "Conntrack",
    "metrics": "Доставка метрик",
}


def profile(key: str) -> bool:
    base, dot, suffix = key.partition(".")
    return base in PROTOCOLS and (not dot or bool(re.fullmatch("[a-z][a-z0-9-]{0,15}", suffix)))


def external(key: str) -> bool:
    return key == "HTTPS" or profile(key)


def natural(value: Any) -> bool:
    return type(value) is int and 0 <= value < 2**64


def valid(stream: str, record: State) -> bool:
    if not natural(record.get("at")):
        return False
    if external(stream):
        if stream == "HTTPS" and record.get("result") in ("exit", "selection"):
            return False
        return set(record) == {"at", "result"} and record["result"] in (
            "ok",
            "down",
            "exit",
            "selection",
            "control",
            "checker",
        )
    if stream != CT:
        return set(record) == {"at", "value"} and valid_value(stream, record["value"])
    fields = {"at", "boot", "used", "limit", "failures", "overflows"}
    return (
        stream == CT
        and set(record) == fields
        and all(natural(record[key]) for key in fields - {"boot"})
        and record["limit"] > 0
        and isinstance(record["boot"], str)
        and bool(re.fullmatch("[a-f0-9]{16,64}", record["boot"]))
    )


def streak(s: State, key: str, bad: bool | None, count: int = 2) -> None:
    # Unknown breaks consecutive evidence but cannot resolve an open incident.
    n = s.get(key + "_n", 0)
    if bad is None:
        n = 0
    elif bad:
        n = min(count, max(0, n) + 1)
    else:
        n = max(-2, min(0, n) - 1)
    if n == count:
        s[key] = True
    if n == -2:
        s[key] = False
    s[key + "_n"] = n


def conntrack(s: State, row: State) -> None:
    at = row["at"]
    prev = s.get("baseline", {})
    reset = (
        not prev
        or prev["boot"] != row["boot"]
        or any(row[k] < prev[k] for k in ("failures", "overflows"))
    )
    if reset or at - s["at"] > 15:
        s["high"] = 0
        s.pop("low", None)
    more = not reset and row["failures"] > prev["failures"]
    overflow = not reset and row["overflows"] > prev["overflows"]
    s["baseline"] = row
    used = row["used"] * 100
    limit = row["limit"]
    pct = used // limit
    s["warning"] = pct >= 80
    s["high"] = min(2, s.get("high", 0) + 1) if used > 90 * limit else 0
    if not s.get(CT) and s["high"] < 2:
        s["peak"] = pct
        s["overflow"] = False
    s["peak"] = max(s["peak"], pct)
    if overflow or s["high"] >= 2:
        s[CT] = True
        s["overflow"] |= overflow
    if used < 75 * limit and not more and not overflow:
        if at - s.setdefault("low", at) >= 60:
            s[CT] = False
    else:
        s.pop("low", None)


def sample(s: State, key: str, row: State, rule: dict[str, int]) -> None:
    at, value = row["at"], row["value"]
    if at - s.get("at", at) > rule["period"] * 1.5:
        s["bad_n"] = s["metrics_n"] = 0
    if value is None:
        streak(s, "bad", None)
        streak(s, "metrics", True)
        return
    s["fresh"] = at
    streak(s, "metrics", False)
    fault = measure(key, value, rule)
    if not s.get("bad") and s.get("bad_n", 0) <= 0:
        s["peak"] = value
    s["peak"] = max(s["peak"], value)
    s["value"] = value
    streak(s, "bad", fault)


def accept(
    s: State, stream: str, record: State, timeout: int, rule: dict[str, int] | None = None
) -> None:
    at = record["at"]
    if at <= s.get("at", -1):
        return
    if rule is not None:
        sample(s, stream, record, rule)
    elif stream == CT:
        conntrack(s, record)
        if at - s.get("at", at) > 15:
            s["metrics_n"] = 0
        streak(s, "metrics", False)
    else:
        result = record["result"]
        if at - s.get("at", at) > timeout:
            for kind in ("vpn", "https", "control", "checker", "selection"):
                s[kind + "_n"] = 0
        streak(s, "checker", result == "checker")
        if profile(stream):
            streak(
                s, "selection", None if result in ("checker", "control") else result == "selection"
            )
        streak(s, "control", None if result in ("checker", "selection") else result == "control")
        failure = result in ("down", "exit")
        kind = "https" if stream == "HTTPS" else "vpn"
        streak(s, kind, failure if failure or result == "ok" else None)
        s["result"] = result
    s["at"] = at


def watchdog(s: State, stream: str, now: int, timeout: int) -> None:
    first = int(s.setdefault("since", now))
    clock = "at" if stream == CT or external(stream) else "fresh"
    if now - s.get(clock, first) <= timeout:
        return
    kind = "checker" if external(stream) else "metrics"
    s[kind] = True
    s[kind + "_n"] = 0
    if external(stream):
        s["result"] = "missing"
        s["selection_n"] = s["vpn_n"] = s["https_n"] = s["control_n"] = 0
    else:
        s.pop("low", None)
        s["bad_n"] = s["high"] = 0


def vpn_detail(profiles: State) -> str:
    affected = [p for p, s in profiles.items() if s.get("vpn")]
    if not affected:
        return ""
    uncertain = [
        p
        for p, s in profiles.items()
        if s.get("result") in (None, "control", "checker", "missing", "selection")
    ]
    confirming = [p for p in affected if profiles[p].get("result") == "ok"]
    down = [p for p in affected if profiles[p].get("result") == "down"]
    if len(profiles) > 1 and len(down) == len(profiles):
        return "Недоступны все проверенные подключения — " + ", ".join(sorted(down))
    details = []
    if down:
        title = "Недоступен профиль" if len(down) == 1 else "Недоступны профили"
        details.append(title + " — " + ", ".join(sorted(down)))
    if confirming:
        details.append("Ожидаем повторную проверку — " + ", ".join(sorted(confirming)))
    mismatch = [p for p in affected if profiles[p].get("result") == "exit"]
    if mismatch:
        details.append("Выход не подтверждён — " + ", ".join(sorted(mismatch)))
    if uncertain:
        details.append("Нет подтверждения — " + ", ".join(sorted(uncertain)))
    return "\n".join(details)


def probe_problems(streams: State) -> dict[str, str]:
    result = {}
    detail = vpn_detail({key: s for key, s in streams.items() if profile(key)})
    if detail:
        result["vpn"] = detail
    probes = {key: s for key, s in streams.items() if external(key)}
    selection = sorted(p for p, s in probes.items() if s.get("selection"))
    if selection:
        result["selection"] = "Проверьте выбор профиля — " + ", ".join(selection)
    for kind in ("checker", "control"):
        affected = [p for p, s in probes.items() if s.get(kind)]
        if affected:
            result[kind] = ", ".join(
                p
                + (
                    " (нет данных)"
                    if kind == "checker" and probes[p].get("result") == "missing"
                    else " (ошибка)"
                )
                for p in sorted(affected)
            )
    https = streams.get("HTTPS", {})
    if https.get("https"):
        result["https"] = (
            "Нет подтверждения восстановления"
            if https.get("result") in ("missing", "control", "checker")
            else "Сервис недоступен с точки проверки"
        )
    return result


def problems(streams: State) -> dict[str, str]:
    result = probe_problems(streams)
    ct = streams.get(CT, {})
    if ct.get(CT):
        why = "переполнение" if ct["overflow"] else "высокая загрузка"
        result[CT] = f"{why}, максимум {ct['peak']}%"
    missing = []
    for key, state in streams.items():
        if external(key):
            continue
        if state.get("metrics"):
            missing.append("conntrack" if key == CT else label(key))
        if state.get("bad"):
            result[key] = symptom(key, state["peak"])
    if missing:
        result["metrics"] = "нет свежих данных: " + ", ".join(sorted(missing))
    return result


def timestamp(at: int) -> str:
    stamp = datetime.fromtimestamp(at, MSK)
    date = f"[[icon:renew|📅]] <i>{stamp:%d.%m}</i>"
    clock = f"[[icon:clock|🕓]] <i>{stamp:%H:%M} МСК</i>"
    return f"{date}   {clock}"


def connected(nodes: State, at: int) -> str:
    lines = ["<b>🟢 Мониторинг подключён</b>"]
    target = escape(next(iter(nodes))) if len(nodes) == 1 else f"Узлов: {len(nodes)}"
    lines.append(f"[[icon:net|🌐]] {target}")
    profiles = [
        stream for node in nodes.values() for key, stream in node["streams"].items() if profile(key)
    ]
    if profiles:
        ok = sum(s.get("result") == "ok" for s in profiles)
        if all(s.get("result") in (None, "missing") for s in profiles):
            lines.append(f"Подключений: {len(profiles)}. Ждём результаты проверок.")
        else:
            lines.append(f"Успешных проверок VPN: {ok} из {len(profiles)}")
    lines.extend(["", "Сюда придут сообщения о сбоях и восстановлении.", "", timestamp(at)])
    return "\n".join(lines)


def text(node: str, kind: str, detail: str, at: int, streams: State) -> str:
    """Render a Telegram card without exposing routing roles or changing incident identity."""
    heading = KINDS[kind] if kind in KINDS else label(kind)
    title = f"🟠 {heading}" if detail else f"🟢 {heading} — восстановлено"
    profiles = [key for key in streams if profile(key)]
    if kind == "vpn":
        title = "🔴 Сбой подключения к VPN"
        if len(profiles) == 1:
            protocol = profiles[0].partition(".")[0]
            names = {"XRAY": "Xray", "OUTLINE": "Outline", "TRUST_TUNNEL": "TrustTunnel"}
            node += f" ({names[protocol]})"
        if not detail:
            title = "🟢 Подключение к VPN восстановлено"
            detail = "Две проверки подряд прошли успешно."
        elif detail.startswith("Ожидаем повторную проверку —") and "\n" not in detail:
            title = "🟠 Проверяем восстановление VPN"
            if len(profiles) == 1:
                detail = "Первая проверка прошла. Ждём вторую."
        elif len(profiles) == 1:
            if detail.startswith("Недоступен профиль —"):
                detail = "Дважды подряд не удалось подключиться."
            elif detail.startswith("Выход не подтверждён —"):
                title = "🟠 Выход через VPN не подтверждён"
                detail = "Проверьте IP-адрес выхода и настройки профиля."
            else:
                title = "🟠 Статус VPN пока неизвестен"
                detail = "После сбоя нет свежего результата проверки."
    lines = [f"<b>{escape(title)}</b>", f"[[icon:net|🌐]] {escape(node)}"]
    if detail:
        lines.extend(["", escape(detail)])
    lines.extend(["", timestamp(at)])
    return "\n".join(lines)
