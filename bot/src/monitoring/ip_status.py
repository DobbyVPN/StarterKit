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
MISSING = "Пока нет новых данных о внешнем IP."


# ISO 3166-1 alpha-2 from tzdata iso3166.tab. Unknown codes never pass.
COUNTRIES = frozenset(
    """
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS
BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE
EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM
HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC
LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA
NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW
SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO
TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split()
)


EXPECTED = (
    "[[icon:shield|🛡️]] Ожидалось\n"
    "IP меняется, страна выхода — любая, кроме России. "
    "После отключения возвращается исходный IP."
)


def valid_observation(record: State) -> bool:
    data = record["non_ru"]
    if not isinstance(data, dict) or set(data) != {"ip", "country", "after"}:
        return False
    code = data["country"]
    if code is not None and (not isinstance(code, str) or code not in COUNTRIES):
        return False
    if data["ip"] not in ("same", "changed", "unknown") or data["after"] not in (
        "changed",
        "restored",
        "unknown",
    ):
        return False
    if data["after"] != "restored" and data["ip"] != "unknown":
        return False
    if (data["ip"] == "same") != bool(record.get("direct")):
        return False
    if record.get("direct") or code == "RU":
        return record.get("result") == "exit"
    if data["ip"] == "changed" and code:
        return record.get("result") == "ok"
    return record.get("result") == "control"


def observed(data: State) -> str:
    ip = {"unknown": "изменение не подтверждено", "changed": "изменился", "same": "не изменился"}
    after = {
        "unknown": "нет данных",
        "restored": "IP совпадает с исходным",
        "changed": "IP отличается от исходного",
    }
    country = "Россия (RU)" if data["country"] == "RU" else data["country"] or "не определена"
    return (
        f"[[icon:search|🔍]] Получено\nВнешний IP — {ip[data['ip']]}\n"
        f"Страна выхода — {country}\nПосле отключения — {after[data['after']]}"
    )


def successful(states: list[State]) -> str:
    if not states or not all(
        s.get("non_ru") and s.get("result") == "ok" and not s.get("vpn") for s in states
    ):
        return ""
    codes = sorted({s["non_ru"]["country"] for s in states})
    label = "Страна выхода" if len(codes) == 1 else "Страны выхода"
    return (
        "\n[[icon:search|🔍]] Результаты проверки\nВнешний IP изменился.\n"
        f"{label} — {', '.join(codes)}.\nПосле отключения исходный IP восстановился."
    )


def diagnostic(record: State) -> str:
    issues = record.get("issues", {})
    reason = explain(issues)
    if "non_ru" not in record:
        return reason
    if all(
        issues.get(k) in (["vpn", "dns"], ["vpn", "dns_timeout"])
        for k in ("primary", "backup", "country")
    ):
        reason = "DNS не смог определить адреса всех трёх проверочных сервисов."
        if "dns_retry_ms" in record:
            reason += " Повторная проверка не помогла."
    if not issues:
        reason = "Нет сопоставимых ответов одного сервиса на всех этапах проверки."
    return observed(record["non_ru"]) + "\n\n" + reason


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
        if count == 0:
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
    if any(reason.startswith("[[icon:search|🔍]] Получено") for reason in groups):
        lines.append(EXPECTED)
    partial = any(states[k].get("control_n") == -2 for k in members)
    for reason, names in groups.items():
        label = "Профиль" if len(names) == 1 else "Профили"
        heading = f"[[icon:plans|📋]] {label}\n" + ", ".join(names)
        lines.append(
            heading + "\n\n" + reason
            if reason.startswith("[[icon:search|🔍]] Получено")
            else reason + "\n" + heading
        )
    if sum(map(len, lines)) > 2400:
        while lines and sum(map(len, lines)) > 2300:
            lines.pop()
        lines.append("Показана часть результатов.")
        partial = True
    if partial:
        lines.append(profiles)
    return "\n\n".join(lines)


def extra_block(text: str, budget: int) -> str:
    lines = []
    size = 80
    if budget < size:
        return ""
    for line in text.splitlines():
        safe = escape(line)
        if line.startswith("[[icon:"):
            safe = f"<b>{safe}</b>"
        size += len(safe) + 1
        if size > budget:
            lines.append("Показана часть данных.")
            break
        lines.append(safe)
    return "\n\n<blockquote expandable>" + "\n".join(lines) + "</blockquote>"


def check_header(node: State, title: str, detail: str) -> tuple[str, str]:
    history = node["ip_history"]
    country = history.get("country")
    active = [
        node["streams"][k].get("control_evidence", {})
        for k in history["profiles"]
        if node["streams"][k].get("control_n", 0) > 0
    ]
    if active and all(
        all(
            row.get("issues", {}).get(key) in (["vpn", "dns"], ["vpn", "dns_timeout"])
            for key in ("primary", "backup", "country")
        )
        for row in active
    ):
        title = "[[icon:status_warn|⚠️]] Ошибка DNS через VPN"
        check = "Определение адресов трёх сервисов через VPN"
    else:
        check = "Определение внешнего IP и страны выхода" if country else "Определение внешнего IP"
    detail = "[[icon:search|🔍]] Проверка\n" + check + "\n\n" + detail
    return title, detail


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
            title = "[[icon:status_check|✅]] Проверка страны выхода восстановлена"
            if profiles and all(
                node["streams"][k].get("result") == "ok" and not node["streams"][k].get("vpn")
                for k in profiles
            ):
                detail = f"Проверку прошли все подключения — {len(profiles)} из {len(profiles)}."
            footer = (
                f"[[icon:clock|🕓]] Определить страну выхода не удавалось {elapsed}.\n"
                f"Восстановлено — {stamp(at)}"
            )
        results = successful([node["streams"][k] for k in profiles])
        if results:
            title = "[[icon:status_check|✅]] Проверка VPN восстановлена"
            detail = (
                f"Проверку прошли все подключения — {len(profiles)} из {len(profiles)}." + results
            )
            footer = (
                f"[[icon:clock|🕓]] Подтвердить работу VPN не удавалось {elapsed}.\n"
                f"Восстановлено — {stamp(at)}"
            )
    elif detail.startswith(MISSING):
        title = "[[icon:clock|🕓]] Ждём данные о внешнем IP"
    if footer.startswith("Начало сбоя"):
        title, detail = check_header(node, title, detail)
    lines = []
    for line in detail.splitlines():
        safe = escape(line)
        if line.startswith(("[[icon:plans|", "[[icon:search|", "[[icon:shield|")):
            safe = f"<b>{safe}</b>"
        lines.append(safe)
    body = "\n".join(lines)
    heading = f"<b>{title}</b>\n[[icon:net|🌐]] {escape(name)}"
    return f"{heading}\n\n<blockquote>{body}</blockquote>\n\n{footer}"
