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
    if not isinstance(issues, dict) or not issues or issues.keys() - {"primary", "backup"}:
        return False
    for pair in issues.values():
        if not isinstance(pair, list) or len(pair) != 2:
            return False
        stage, cause = pair
        if not isinstance(stage, str) or stage not in STAGE or not isinstance(cause, str):
            return False
        if cause not in CAUSE and not re.fullmatch("http_[1-5][0-9]{2}", cause):
            return False
    return True


def explain(issues: State) -> str:
    if not valid_issues(issues):
        return UNKNOWN
    stages: dict[str, list[str]] = {}
    for key, name in (("primary", "Основной сервис"), ("backup", "Резервный сервис")):
        if key in issues:
            stage, cause = issues[key]
            reason = CAUSE.get(cause, "ответил с кодом HTTP " + cause[-3:])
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


def incident(node: State, recovering: bool) -> str:
    history = node["ip_history"]
    members = history["profiles"]
    states = node["streams"]
    profiles = "[[icon:plans|📋]] Затронутые профили\n" + ", ".join(sorted(members))
    if recovering:
        confirmed = sum(states[k].get("vpn_n") == -2 for k in members)
        if confirmed == len(members):
            status = f"[[icon:shield|🛡️]] VPN работает — {confirmed} из {len(members)} профилей."
            return f"{status}\nДве проверки подряд прошли успешно.\n\n{profiles}"
        return (
            f"[[icon:status_warn|⚠️]] VPN прошёл проверку на {confirmed} из {len(members)} профилей."
            f"\nДля остальных пока нет двух успешных проверок подряд.\n\n{profiles}"
        )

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


def ip_card(node: State, detail: str, at: int) -> str:
    history = node["ip_history"]
    title = "[[icon:status_warn|⚠️]] Не удалось проверить внешний IP"
    footer = f"Начало сбоя — {stamp(history['start'])}\nПоследняя проверка — {stamp(at)}"
    if not detail:
        title = "[[icon:status_check|✅]] Проверка внешнего IP снова работает"
        at = history["last"]
        elapsed = duration(at - history["start"])
        footer = f"[[icon:clock|🕓]] Сбой длился {elapsed}\nВосстановлено — {stamp(at)}"
        detail = incident(node, True)
    elif detail.startswith(WAITING) and MISSING not in detail:
        title = "[[icon:search|🔍]] Внешний IP снова виден"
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
    return f"<b>{title}</b>\n\n<blockquote>{body}</blockquote>\n\n{footer}"
