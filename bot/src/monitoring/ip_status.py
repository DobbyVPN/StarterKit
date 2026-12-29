"""Small, closed diagnostic vocabulary for external address observations."""

import re
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any

State = dict[str, Any]
STAGE = {
    "before": "До подключения к VPN",
    "vpn": "При проверке через VPN",
    "after": "После отключения VPN",
}
CAUSE = {
    "dns": "DNS не смог определить адрес сервиса",
    "dns_timeout": "DNS не ответил вовремя",
    "tcp": "не удалось соединиться с сервисом по TCP",
    "tls": "не удалось установить защищённое соединение (TLS)",
    "response_timeout": "сервис не ответил вовремя",
    "invalid": "в ответе нет корректного IP",
    "changed": "внешний IP без VPN изменился",
    "unknown": "причина неизвестна",
}
UNKNOWN = "Этап и причина неизвестны"
WAITING = "IP получен. Ждём вторую успешную проверку."
MISSING = "Пока нет новых данных о внешнем IP."


def valid_issues(issues: Any) -> bool:
    if (
        not isinstance(issues, dict)
        or not issues
        or issues.keys() - {"primary", "backup", "warp", "country"}
    ):
        return False
    for source, pair in issues.items():
        if not isinstance(pair, list) or len(pair) != 2:
            return False
        stage, cause = pair
        if not isinstance(stage, str) or stage not in STAGE or not isinstance(cause, str):
            return False
        if source == "country":
            if stage != "vpn":
                return False
            if cause == "ru":
                continue
        if source == "warp" and (
            cause == "off" and stage == "vpn" or cause == "baseline" and stage != "vpn"
        ):
            continue
        if cause not in CAUSE and not re.fullmatch("http_[1-5][0-9]{2}", cause):
            return False
    return True


def explain(issues: State) -> str:
    if not valid_issues(issues):
        return UNKNOWN
    stages: dict[str, list[str]] = {}
    for key, name in (
        ("primary", "Основной сервис"),
        ("backup", "Резервный сервис"),
        ("warp", "Проверка маршрута Cloudflare"),
        ("country", "Проверка страны выхода"),
    ):
        if key in issues:
            stage, cause = issues[key]
            reason = CAUSE.get(cause, "ответил с кодом HTTP " + cause[-3:])
            if key == "country":
                reason = {"invalid": "нет корректного кода страны", "ru": "Россия"}.get(
                    cause, reason
                )
            if key == "warp":
                reason = {
                    "invalid": "некорректный ответ",
                    "baseline": "WARP активен и без VPN",
                    "off": "WARP выключен",
                }.get(cause, reason)
            stages.setdefault(stage, []).append(f"{name} — {reason}.")
    lines = []
    for stage, label in STAGE.items():
        if stage in stages:
            lines.extend([f"[[icon:search|🔍]] {label}", *stages[stage]])
    return "\n".join(lines)


def remember(node: State, key: str) -> None:
    streams = node["streams"]
    state = streams[key]
    history = node.get("ip_history")
    if not history:
        if not state.get("control"):
            return
        history = node["ip_history"] = {"profiles": {}, "start": state["at"]}
    members = history["profiles"]
    for name, item in streams.items():
        if name == "HTTPS" or not (item.get("control") or item.get("control_n", 0) > 0):
            continue
        history["start"] = min(history["start"], item.get("ip_start", item["at"]))
        members[name] = item.get("ip_reason", UNKNOWN)
        if item.get("country_unknown"):
            history["country"] = True
    if key in members:
        history["last"] = max(history.get("last", 0), state["at"])


def stamp(at: int) -> str:
    dt = datetime.fromtimestamp(at, timezone(timedelta(hours=3)))
    return f"[[icon:renew|📅]] {dt:%d.%m.%Y}   [[icon:clock|🕓]] {dt:%H:%M} МСК"


def duration(seconds: int) -> str:
    minutes = seconds // 60
    if minutes < 1:
        return "меньше минуты"
    if minutes >= 60:
        hours, remainder = divmod(minutes, 60)
        return f"{hours} ч {remainder} мин" if remainder else f"{hours} ч"
    unit = "минут"
    if minutes % 100 not in (11, 12, 13, 14):
        if minutes % 10 == 1:
            unit = "минуту"
        elif minutes % 10 in (2, 3, 4):
            unit = "минуты"
    return f"{minutes} {unit}"


def group_reasons(members: State, states: State) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for name, reason in sorted(members.items()):
        count = states[name].get("control_n")
        if count == -2:
            continue
        if count == -1:
            reason = WAITING
        elif count == 0:
            reason = MISSING
        groups.setdefault(reason, []).append(name)
    return groups


def recovery(node: State, profiles: list[str]) -> str:
    states = node["streams"]
    members = node["ip_history"]["profiles"]
    # A verified exit mismatch still proves that the IP service answered.
    available = [
        states[k]
        for k in profiles
        if states[k].get("result") in ("ok", "exit") and states[k].get("control_n", 0) < 0
    ]
    if len(available) != len(profiles):
        return (
            "Проверка восстановлена на затронутых подключениях.\n"
            f"Внешний IP получен для {len(available)} из {len(profiles)} подключений."
        )
    status = (
        "Внешний IP снова определяется."
        if len(profiles) == 1
        else f"Внешний IP определён для всех подключений — {len(profiles)} из {len(profiles)}."
    )
    if any("DNS" in reason for reason in members.values()) and all(
        s.get("dns_clear") for s in available
    ):
        return "В последней проверке ошибок DNS нет.\n" + status
    return status


def incident(node: State) -> str:
    history = node["ip_history"]
    members = history["profiles"]
    states = node["streams"]
    profiles = "[[icon:plans|📋]] Затронутые профили\n" + ", ".join(sorted(members))
    groups = group_reasons(members, states)
    lines = []
    if any(states[k].get("result") == "control" for k in members):
        lines.append("Пока неизвестно, работает ли VPN на затронутых профилях.")
    partial = any(states[k].get("control_n") == -2 for k in members)
    for reason, names in groups.items():
        label = "Профиль" if len(names) == 1 else "Профили"
        lines.append(reason + f"\n[[icon:plans|📋]] {label}\n" + ", ".join(names))
    if sum(map(len, lines)) > 2500:
        lines = ["Показана часть результатов.", *lines[:3]]
        partial = True
    if partial:
        lines.append(profiles)
    return "\n\n".join(lines)


def ip_card(node: State, detail: str, at: int, name: str, profiles: list[str]) -> str:
    history = node["ip_history"]
    country = history.get("country")
    title = "[[icon:status_warn|⚠️]] Не удалось проверить внешний IP"
    if country:
        title = "[[icon:status_warn|⚠️]] Не удалось определить страну выхода"
    footer = f"Начало сбоя — {stamp(history['start'])}\nПоследняя проверка — {stamp(at)}"
    if not detail:
        title = "[[icon:status_check|✅]] Проверка внешнего IP восстановлена"
        at = history["last"]
        elapsed = duration(at - history["start"])
        footer = (
            f"[[icon:clock|🕓]] Проверить внешний IP не удавалось {elapsed}.\n"
            f"Восстановлено — {stamp(at)}"
        )
        detail = recovery(node, profiles)
        if country:
            title = "[[icon:status_check|✅]] Страна выхода снова определяется"
            footer = (
                f"[[icon:clock|🕓]] Проверка страны была недоступна {elapsed}.\n"
                f"Восстановлено — {stamp(at)}"
            )
    elif detail.startswith(WAITING) and MISSING not in detail:
        title = "[[icon:search|🔍]] Внешний IP снова виден"
        if country:
            title = "[[icon:search|🔍]] Страна выхода определена"
            detail = detail.replace(WAITING, "Ждём вторую успешную проверку.")
        footer = f"Проверка — {stamp(at)}"
    elif detail.startswith(MISSING) or (detail.startswith(WAITING) and MISSING in detail):
        title = "[[icon:clock|🕓]] Ждём данные о внешнем IP"
    lines = []
    for line in detail.splitlines():
        safe = escape(line)
        if line.startswith(("[[icon:plans|", "[[icon:search|", "[[icon:shield|")):
            safe = f"<b>{safe}</b>"
        lines.append(safe)
    body = "\n".join(lines)
    heading = f"<b>{title}</b>\n[[icon:net|🌐]] {escape(name)}"
    return f"{heading}\n\n<blockquote>{body}</blockquote>\n\n{footer}"
