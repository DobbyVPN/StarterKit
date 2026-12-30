"""Minute buckets of classified VPN attempts. Never retain endpoints or errors."""

from typing import Any

State = dict[str, Any]


def record_quality(stream: State, row: State) -> None:
    minute = row["at"] // 60
    history = stream.setdefault("quality", [])
    if not history or history[-1][0] != minute:
        while history and history[0][0] <= minute - 1440:
            history.pop(0)
        history.append([minute, 0, 0, 0, 0, 0, 0, 0])
    bucket = history[-1]
    result = row["result"]
    bucket[1] += int(result == "ok")
    bucket[2] += int(result in ("ok", "down", "exit"))
    bucket[3] += int(result not in ("ok", "down", "exit"))
    if "dns_retry_ms" in row:
        retries = stream.setdefault("dns_retries", [])
        retries.append([row["at"], result == "ok", row["dns_retry_ms"]])
        while retries and retries[0][0] <= row["at"] - 86400:
            retries.pop(0)
    if "timing" in row:
        connect, response, dns = row["timing"]
        bucket[7] += dns
        if result == "ok":
            bucket[4] += 1
            bucket[5] += connect
            bucket[6] += response


def quality(streams: list[State], now: int) -> list[str]:
    lines = []
    for minutes, label in ((60, "час"), (1440, "сутки")):
        rows = [
            r
            for s in streams
            for r in s.get("quality", [])
            if now // 60 - minutes < r[0] <= now // 60
        ]
        if not rows:
            continue
        _, good, known, unknown, timed, connect, response, dns = map(sum, zip(*rows, strict=True))
        rate = (
            f"{100 * good / known:.1f}% ({good}/{known})".replace(".", ",")
            if known
            else "нет данных"
        )
        lines.append(f"Успешные проверки за {label} — {rate}")
        if unknown:
            lines.append(f"Без результата за {label} — {unknown}")
        if minutes == 60:
            if timed:
                lines.append(
                    f"Подключение в среднем — {connect / timed / 1000:.2f} с".replace(".", ",")
                )
                lines.append(f"Проверка IP через VPN — {round(response / timed)} мс")
            if timed or dns:
                lines.append(f"Проб с ошибкой DNS через VPN — {dns}")
    retries = [r for s in streams for r in s.get("dns_retries", []) if now - 86400 < r[0] <= now]
    if retries:
        lines.append(f"Повторы после сбоя DNS за сутки — {len(retries)}")
        lines.append(f"VPN прошёл проверку при повторе — {sum(r[1] for r in retries)}")
        delays = [r[2] for r in retries if r[2]]
        if delays:
            lines.append(f"До первого ответа DNS в среднем — {round(sum(delays) / len(delays))} мс")
    return lines


def instability(stream: State, row: State, timeout: int) -> None:
    """Track distinct interruptions, never IP mismatches or missing evidence."""
    now = row["at"]
    samples = stream.setdefault("attempts", [])
    while samples and samples[0][0] <= now - 3600:
        samples.pop(0)
    result = row["result"]
    if result not in ("ok", "down") or now - stream.get("at", now) > timeout:
        stream["stable_run"] = 0
    if result not in ("ok", "down"):
        return
    failed = result == "down"
    samples.append([now, failed])
    stream["stable_run"] = 0 if failed else min(5, stream.get("stable_run", 0) + 1)
    if stream.get("unstable"):
        if stream["stable_run"] == 5:
            stream["unstable"] = False
            samples.clear()
        return
    if not failed or len(samples) < 10:
        return
    failures = sum(x[1] for x in samples)
    episodes = sum(x[1] and (not i or not samples[i - 1][1]) for i, x in enumerate(samples))
    if episodes >= 3 and failures * 5 >= len(samples):
        stream["unstable"] = True
