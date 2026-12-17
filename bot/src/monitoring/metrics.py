"""Registry for sanitized, independent streams. Units are part of the wire contract."""

import re
from typing import Any

# label, unit, maximum accepted value. None means a rate up to uint64.
REGISTRY: dict[str, tuple[str, str, int | None]] = {
    "node": ("Доступность узла", "", 1),
    "service": ("Служба", "", 1),
    "cpu": ("Процессор", "%", 100),
    "memory": ("Память", "%", 100),
    "disk": ("Диск", "%", 100),
    "rx_bps": ("Входящий трафик", " бит/с", None),
    "tx_bps": ("Исходящий трафик", " бит/с", None),
    "errors": ("Ошибки сети", " за интервал", None),
    "loss_bp": ("Потери пакетов", " б.п.", 10000),
}


def metric(key: str) -> str:
    base, _, _ = key.partition(".")
    return base


def label(key: str) -> str:
    base, _, suffix = key.partition(".")
    return REGISTRY[base][0] + (" · " + suffix if suffix else "")


def validate_rule(key: str, rule: Any) -> None:
    base = metric(key)
    if base not in REGISTRY or not isinstance(rule, dict):
        raise ValueError
    if key != base and (
        base not in ("service", "disk")
        or not re.fullmatch(r"(service|disk)\.[a-z][a-z0-9-]{0,15}", key)
    ):
        raise ValueError
    if not all(type(v) is int for v in rule.values()) or not 5 <= rule.get("period", 0) <= 600:
        raise ValueError
    if base in ("node", "service"):
        if set(rule) != {"period"}:
            raise ValueError
        return
    if set(rule) != {"period", "high", "low"}:
        raise ValueError
    maximum = REGISTRY[base][2] or 2**64 - 1
    if not 0 <= rule["low"] < rule["high"] <= maximum:
        raise ValueError


def valid_value(key: str, value: Any) -> bool:
    base = metric(key)
    if base not in REGISTRY:
        return False
    maximum = REGISTRY[base][2] or 2**64 - 1
    return value is None or (type(value) is int and 0 <= value <= maximum)


def measure(key: str, value: int, rule: dict[str, int]) -> bool | None:
    if metric(key) in ("node", "service"):
        return value == 0
    if value >= rule["high"]:
        return True
    if value <= rule["low"]:
        return False
    return None


def symptom(key: str, peak: int) -> str:
    base = metric(key)
    if base in ("node", "service"):
        return "недоступно"
    return f"максимум {peak}{REGISTRY[base][1]}"
