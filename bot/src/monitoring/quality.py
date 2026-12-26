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
    return lines
