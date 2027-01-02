"""Pure incident reducer. Input records contain neither Telegram routes nor free-form text."""

import re
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any

from .evidence import record as record_evidence
from .evidence import slow_detail, valid_calls
from .ip_status import EXPECTED, diagnostic, observed, successful, valid_issues, valid_observation
from .metrics import label, measure, symptom, valid_value
from .quality import instability, record_quality

State = dict[str, Any]
PROTOCOLS = ("OUTLINE", "XRAY", "TRUST_TUNNEL")
CT = "conntrack"
MSK = timezone(timedelta(hours=3))
KINDS = {
    "vpn": "VPN",
    "slow": "VPN отвечает медленно",
    "unstable": "VPN работает нестабильно",
    "https": "Внешний HTTPS-сервис",
    "checker": "Нет свежих результатов проверки",
    "selection": "Проверьте подписку мониторинга",
    "control": "Не удалось проверить внешний IP",
    "reference": "Не удалось проверить контрольный HTTPS-сервис",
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


def valid_direct(stream: str, record: State) -> bool:
    return "direct" not in record or (
        profile(stream)
        and record["direct"] is True
        and record.get("result") == "exit"
        and "unverified" not in record
    )


def valid_timing(stream: str, record: State) -> bool:
    if "timing" not in record:
        return "dns_retry_ms" not in record
    data = record["timing"]
    if not (
        profile(stream)
        and isinstance(data, list)
        and len(data) == 3
        and all(natural(v) and v <= 120000 for v in data)
        and data[2] <= 1
    ):
        return False
    return "dns_retry_ms" not in record or (
        data[2] == 1 and natural(record["dns_retry_ms"]) and record["dns_retry_ms"] <= data[1]
    )


def valid_probe_details(stream: str, record: State) -> bool:
    if {"calls", "stub", "cycle", "dns_paths"} & record.keys() and (
        stream == "HTTPS" or not valid_calls(record)
    ):
        return False
    return valid_timing(stream, record)


def valid(stream: str, record: State) -> bool:
    if not natural(record.get("at")):
        return False
    if external(stream):
        if stream == "HTTPS" and record.get("result") in ("exit", "selection"):
            return False
        if "non_ru" in record and (stream == "HTTPS" or not valid_observation(record)):
            return False
        if not valid_direct(stream, record):
            return False
        if "issues" in record and (stream == "HTTPS" or not valid_issues(record["issues"])):
            return False
        if "unverified" in record and not (
            record["unverified"] is True
            and "issues" in record
            and record.get("result") in ("down", "exit")
        ):
            return False
        if not valid_probe_details(stream, record):
            return False
        return set(record) - {
            "calls",
            "dns_paths",
            "stub",
            "cycle",
            "non_ru",
            "issues",
            "unverified",
            "timing",
            "direct",
            "dns_retry_ms",
        } == {
            "at",
            "result",
        } and record["result"] in (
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


def update_control(s: State, stream: str, record: State) -> None:
    result = record["result"]
    if stream == "HTTPS":
        streak(s, "control", None if result == "checker" else result == "control")
        return
    dns_error = any(
        cause in ("dns", "dns_timeout") for _, cause in record.get("issues", {}).values()
    )
    s["dns_clear"] = not dns_error
    if record.get("unverified") or (record.get("direct") and "country" in record.get("issues", {})):
        result = "control"
    if result == "control":
        if not s.get("control") and s.get("control_n", 0) <= 0:
            s["ip_start"] = record["at"]
        s["control_evidence"] = record
        s["ip_reason"] = diagnostic(record)
        s["country_unknown"] = "country" in record.get("issues", {}) and not s.get("exit_ru")
    # A CLI start failure does not exercise the tunneled IP service.
    streak(s, "control", result == "control" if result in ("control", "ok", "exit") else None)


def slow_check(row: State) -> bool | None:
    if row["result"] == "ok" and "timing" in row:
        connect, response, _ = row["timing"]
        if connect >= 10000 or response >= 4500:
            return True
        if connect < 8000 and response < 3500:
            return False
    return None


def timing_streak(s: State, record: State) -> None:
    at, result = record["at"], record["result"]
    if result in ("down", "exit") and not s.get("vpn") and s.get("vpn_n", 0) <= 0:
        s["vpn_start"] = at
    if result in ("down", "exit"):
        s["vpn_evidence"] = record
    streak(s, "slow", slow_check(record), 3)
    if s["slow_n"] == 3:
        s["slow_evidence"] = record
        s["slow_window"] = s["samples"][-3:]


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
            for kind in ("vpn", "https", "control", "checker", "selection", "slow"):
                s[kind + "_n"] = 0
        streak(s, "checker", result == "checker")
        if profile(stream):
            record_quality(s, record)
            record_evidence(s, record)
            instability(s, record, timeout)
            s["non_ru"] = record.get("non_ru")
            s["direct"] = record.get("direct", False)
            s["exit_ru"] = record.get("issues", {}).get("country") == ["vpn", "ru"]
            s["warp_off"] = record.get("issues", {}).get("warp") == ["vpn", "off"]
            timing_streak(s, record)
            streak(
                s, "selection", None if result in ("checker", "control") else result == "selection"
            )
        update_control(s, stream, record)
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
        s["slow_n"] = 0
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
    uncertain.extend(p for p in affected if profiles[p].get("result") == "ok")
    down = [p for p in affected if profiles[p].get("result") == "down"]
    if len(profiles) > 1 and len(down) == len(profiles):
        return "Недоступны все проверенные подключения — " + ", ".join(sorted(down))
    details = []
    if down:
        title = "Недоступен профиль" if len(down) == 1 else "Недоступны профили"
        details.append(title + " — " + ", ".join(sorted(down)))
    direct = [
        p for p in affected if profiles[p].get("result") == "exit" and profiles[p].get("direct")
    ]
    if direct:
        details.append("Внешний IP такой же, как без VPN — " + ", ".join(sorted(direct)))
    mismatch = [p for p in affected if profiles[p].get("result") == "exit" and p not in direct]
    russian = [p for p in mismatch if profiles[p].get("exit_ru")]
    if russian:
        details.append("Страна выхода — Россия. Профили — " + ", ".join(sorted(russian)))
        mismatch = [p for p in mismatch if p not in russian]
    unexpected = [p for p in mismatch if profiles[p].get("warp_off")]
    if unexpected:
        details.append("Трафик прошёл без Cloudflare WARP — " + ", ".join(sorted(unexpected)))
        mismatch = [p for p in mismatch if p not in unexpected]
    if mismatch:
        details.append("Внешний IP отличается от ожидаемого — " + ", ".join(sorted(mismatch)))
    if uncertain:
        details.append("Нет подтверждения — " + ", ".join(sorted(uncertain)))
    return "\n".join(details)


def probe_problems(streams: State) -> dict[str, str]:
    result = {}
    detail = vpn_detail({key: s for key, s in streams.items() if profile(key)})
    if detail:
        result["vpn"] = detail
    probes = {key: s for key, s in streams.items() if external(key)}
    unstable = [k for k, s in probes.items() if s.get("unstable")]
    if unstable:
        result["unstable"] = "За последний час связь прерывалась несколько раз.\n" + ", ".join(
            sorted(unstable)
        )
    selection = sorted(p for p, s in probes.items() if s.get("selection"))
    if selection:
        result["selection"] = (
            "Не удалось выбрать профиль. Проверьте доступ к подписке и состав подключений.\n"
            + ", ".join(selection)
        )
    checker = sorted(k for k, s in probes.items() if s.get("checker"))
    if checker:
        result["checker"] = ", ".join(
            k
            + (" (нет данных)" if probes[k].get("result") == "missing" else " (проверка прервана)")
            for k in checker
        )
    affected = sorted(k for k, s in probes.items() if profile(k) and s.get("control"))
    if affected:
        result["control"] = ", ".join(affected)
    if streams.get("HTTPS", {}).get("control"):
        result["reference"] = "Статус HTTPS-сервиса неизвестен."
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
    slow_count = sum(bool(s.get("slow")) for k, s in streams.items() if profile(k))
    if slow_count:
        result["slow"] = slow_detail(streams)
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
    date = f"[[icon:renew|📅]] <i>{stamp:%d.%m.%Y}</i>"
    clock = f"[[icon:clock|🕓]] <i>{stamp:%H:%M} МСК</i>"
    return f"{date}   {clock}"


def card(icon: str, title: str, target: str, detail: str, at: int) -> str:
    lines = [f"<b>{icon} {escape(title)}</b>", f"[[icon:net|🌐]] {escape(target)}"]
    if detail:
        rendered = "\n".join(
            f"<b>{escape(line)}</b>" if line.startswith("[[icon:") else escape(line)
            for line in detail.splitlines()
        )
        lines.extend(["", f"<blockquote>{rendered}</blockquote>"])
    lines.extend(["", timestamp(at)])
    return "\n".join(lines)


def summary(profiles: list[State]) -> str:
    ok = sum(s.get("result") == "ok" and not s.get("vpn") for s in profiles)
    size = len(profiles)
    if any(s.get("result") not in ("ok", "down", "exit") for s in profiles):
        return f"Подтверждено подключений: {ok} из {size}"
    if ok == size:
        return f"Все подключения работают — {size} из {size}"
    if not ok:
        return f"Работа подключений не подтверждена — 0 из {size}"
    verb = "Работает" if ok % 10 == 1 and ok % 100 != 11 else "Работают"
    return f"{verb} {ok} из {size} подключений"


def connected(nodes: State, at: int) -> str:
    target = next(iter(nodes)) if len(nodes) == 1 else f"Узлов: {len(nodes)}"
    profiles = [
        stream for node in nodes.values() for key, stream in node["streams"].items() if profile(key)
    ]
    detail = "Сюда придут сообщения о сбоях и восстановлении."
    if profiles:
        if all(s.get("result") in (None, "missing") for s in profiles):
            detail = f"Подключений: {len(profiles)}. Ждём результаты проверок."
        else:
            detail = summary(profiles)
    return card("[[icon:bell|🔔]]", "Мониторинг подключён", target, detail, at)


def single_failure(detail: str) -> tuple[str, str]:
    if detail.startswith("Недоступен профиль —"):
        return "Сбой подключения к VPN", "Дважды подряд не удалось подключиться."
    if detail.startswith("Страна выхода — Россия"):
        return "Выход через Россию", "Сервис геолокации определил страну выхода как RU."
    if detail.startswith("Трафик прошёл без Cloudflare"):
        return "Неожиданный маршрут трафика", "Запрос прошёл без Cloudflare WARP."
    if detail.startswith("Внешний IP отличается от ожидаемого —"):
        return (
            "Не удалось подтвердить работу VPN",
            "Внешний IP отличается от ожидаемого. Проверьте настройки маршрутизации.",
        )
    if detail.startswith("Внешний IP такой же"):
        return "Трафик может идти в обход VPN", "После подключения внешний IP не изменился."
    return "Статус VPN пока неизвестен", "После сбоя нет свежего результата проверки."


def text(node: str, kind: str, detail: str, at: int, streams: State) -> str:
    """Render a Telegram card without exposing routing roles or changing incident identity."""
    heading = KINDS[kind] if kind in KINDS else label(kind)
    icon = "[[icon:status_warn|⚠️]]" if detail else "[[icon:shield|🛡️]]"
    title = heading if detail else f"{heading} — восстановлено"
    if not detail and kind == "unstable":
        title = "Соединение стабилизировалось"
        detail = "Пять проверок подряд прошли успешно."
    if not detail and kind == "selection":
        title = "Профиль снова доступен для проверки"
    if not detail and kind == "checker":
        title = "Мониторинг снова получает результаты"
    if kind == "slow" and detail:
        title = "Превышено время проверки VPN"
    if kind == "slow" and not detail:
        title = "Время проверки VPN вернулось в норму"
        detail = "Две проверки подряд. Подключение быстрее 8 с, проверка быстрее 3,5 с."
    if kind == "vpn":
        return vpn_card(node, detail, at, streams, icon)
    return card(icon, title, node, detail, at)


def vpn_title(detail: str) -> str:
    if "Внешний IP такой же" in detail:
        return "Трафик может идти в обход VPN"
    if detail.startswith("Недоступны все"):
        return "VPN недоступен"
    if "Недоступ" in detail:
        return "Часть подключений недоступна"
    if "Страна выхода — Россия" in detail:
        return "Выход через Россию"
    if "Трафик прошёл без Cloudflare" in detail:
        return "Неожиданный маршрут трафика"
    return "Не удалось подтвердить работу VPN"


def vpn_card(node: str, detail: str, at: int, streams: State, icon: str) -> str:
    profiles = [key for key in streams if profile(key)]
    title = "Сбой подключения к VPN"
    if len(profiles) == 1:
        protocol = profiles[0].partition(".")[0]
        names = {"XRAY": "Xray", "OUTLINE": "Outline", "TRUST_TUNNEL": "TrustTunnel"}
        node += f" ({names[protocol]})"
    recovered = not detail
    if not detail:
        title = "Работа VPN подтверждена"
        detail = "Две проверки подряд прошли успешно."
        if len(profiles) > 1:
            title = "Затронутые профили прошли проверку"
            detail = summary([streams[k] for k in profiles])
        if len(profiles) > 1 and all(streams[k].get("result") == "ok" for k in profiles):
            title = summary([streams[k] for k in profiles])
            detail = "Две проверки подряд прошли успешно."
    elif len(profiles) == 1:
        title, detail = single_failure(detail)
    elif any(streams[k].get("vpn") for k in profiles):
        status = summary([streams[k] for k in profiles])
        title = vpn_title(detail)
        detail = status + "\n" + detail
    if not recovered:
        detail = (
            "[[icon:search|🔍]] Проверка\nЗапуск VPN и проверка выхода\n"
            "[[icon:plans|📋]] Получено\n" + detail
        )
    if recovered:
        detail += successful([streams[k] for k in profiles])
    else:
        detail = exit_results(detail, profiles, streams)
    return card(icon, title, node, detail, at)


def exit_results(detail: str, profiles: list[str], streams: State) -> str:
    results: dict[str, list[str]] = {}
    for k in profiles:
        state = streams[k]
        if state.get("vpn") and state.get("result") == "exit" and state.get("non_ru"):
            results.setdefault(observed(state["non_ru"]), []).append(k)
    if results:
        detail += "\n\n" + EXPECTED
        for body, keys in results.items():
            part = "\n\n" + ", ".join(sorted(keys)) + "\n" + body
            if len(detail + part) > 2800:
                detail += "\nПоказана часть результатов."
                break
            detail += part
    return detail
