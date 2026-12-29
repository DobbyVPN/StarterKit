"""Private monitoring pages for the owner."""

import json
import os
import time
from dataclasses import dataclass
from html import escape
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from redis.asyncio import Redis

from src.core.branding import ICONS, personalize
from src.infrastructure.dobby.health import HEALTH, extended
from src.monitoring.engine import timestamp
from src.monitoring.history import HISTORY, entries
from src.monitoring.notices import profile_labels
from src.monitoring.route import activation, approval_key, configured
from src.monitoring.status import status_key

PAGES = {
    "monitor": ("Мониторинг", "net"),
    "vpn": ("VPN-подключения", "net"),
    "keys": ("Выдача ключей", "key"),
    "host": ("Сервер бота", "devices"),
    "history": ("Инциденты", "logs"),
    "memory": ("Память по сервисам", "stats"),
}
FIELDS = ("keys", "delivery", "renew", "host", "db", "jobs")
GOOD = "[[icon:status_check|✅]]"
WARN = "[[icon:status_warn|⚠️]]"
WAIT = "[[icon:status_wait|⏳]]"
SIZE = 4


def allowed(page: str) -> bool:
    base, sep, index = page.partition("-")
    return page in PAGES or (
        bool(sep) and base in ("vpn", "history") and index.isdecimal() and len(index) <= 4
    )


def heading(page: str) -> str:
    name, icon = PAGES[page]
    return f"[[icon:{icon}|🔹]] <b>{name}</b>"


def bar(n: int, high: int) -> str:
    role = "status_warn" if n >= high else "status_wait" if n >= high - 10 else "status_ready"
    filled = round(n / 10)
    return f"[[icon:{role}|🔹]] <code>" + "▰" * filled + "▱" * (10 - filled) + "</code>"


def field(line: str) -> str:
    name, sep, value = line.partition(" — ")
    name = {
        "Оплаченные продления без подтверждения более минуты": "Ждут подтверждения более минуты",
        "До готовности за сутки в среднем": "Среднее время выдачи за сутки",
        "Проб с ошибкой DNS через VPN": "Ошибки DNS через VPN",
        "Подключение в среднем": "Среднее время подключения",
    }.get(name, name)
    return escape(name) + (f" — <b>{escape(value)}</b>" if sep else "")


def detail(lines: list[str], names: tuple[str, ...]) -> list[str]:
    return [field(line) for name in names for line in lines if line.startswith(name + " — ")]


def key_line(line: str) -> str:
    name, _, value = line.partition(" — ")
    mark = ""
    if "нет свежих данных" in line.lower() or value == "нет выгрузок":
        mark = WAIT
    elif name == "Выгрузка":
        mark = GOOD if value == "успешно" else WARN
    elif name == "Дольше всего ждут" or (name == "Ожидают ключ" and value != "0"):
        mark = WAIT
    elif (
        name
        in {
            "Ошибок выгрузки за сутки",
            "Не открываются после выгрузки",
            "Без подтверждения",
            "Другие уведомления без подтверждения",
            "Оплаченные продления без подтверждения более минуты",
        }
        and value.isdecimal()
        and int(value)
    ):
        mark = WARN
    short = {
        "Ошибок выгрузки за сутки": "Ошибок выгрузки",
        "До готовности за сутки в среднем": "Среднее время выдачи",
        "Telegram принял": "Сообщений с ключом принято",
    }
    text = field(short[name] + " — " + value if name in short else line)
    return f"{mark} {text}" if mark else text


def key_rows(data: dict[str, str]) -> list[str]:
    rows = []
    for key, title in (
        ("keys", "[[icon:users|👥]] <b>Очередь</b>"),
        ("delivery", "[[icon:clock|🕓]] <b>Выдача за сутки</b>"),
        ("renew", "[[icon:renew|🔄]] <b>Продления</b>"),
    ):
        rows.append(title)
        for line in (data.get(key) or "Нет свежих данных").splitlines():
            if line == "Сообщения с ключом с начала учёта":
                rows.extend(["", "[[icon:chat|💬]] <b>Доставка в Telegram с начала учёта</b>"])
            elif "нет замеров" not in line:
                rows.append(key_line(line))
        rows.append("")
    return rows[:-1]


def resources(host: str, charts: bool) -> list[str]:
    result = []
    for line in host.splitlines():
        if not line:
            continue
        if charts and "%" in line:
            n = int(line.split("%")[0].split()[-1].strip("("))
            result.extend(["", field(line), bar(n, 85 if line.startswith("ОЗУ") else 90)])
        else:
            result.append(field(line))
    return result


def display_profiles(profiles: list[list[Any]]) -> list[str]:
    labels = profile_labels()
    rows = []
    for key, result, failing in profiles:
        name = escape(str(labels.get(key, key))[:45])
        ok = result == "ok" and not failing
        state = {
            "exit": "внешний IP отличается от ожидаемого",
            "direct": "IP совпадает с адресом без VPN",
            "selection": "проверьте подписку мониторинга",
            "missing": "нет свежих данных",
            "down": "нет соединения",
            "ok": "проверяем восстановление",
            "control": "не удалось проверить IP",
        }.get(result, "нет подтверждения")
        rows.append(f"{GOOD} {name}" if ok else f"{WARN} {name} — {state}")
    return rows


def memory_rows(memory: str) -> list[str]:
    icons = {
        "Бот": "admin",
        "Фоновые задачи": "settings",
        "Мониторинг VPN": "net",
        "PostgreSQL": "database",
        "SQLite": "database",
        "Redis": "backup",
        "Сервис чеков": "store",
    }
    rows = []
    for title, owned in (("StarterKit", True), ("Остальные процессы", False)):
        section = []
        for line in memory.strip().splitlines():
            role = icons.get(line.partition(" — ")[0])
            if bool(role) == owned:
                section.append(f"[[icon:{role or 'folder'}|🔹]] " + field(line))
        if section:
            rows.extend(["", f"<b>{title}</b>", *section])
    if not icons.keys() & {s.partition(" — ")[0] for s in memory.splitlines()}:
        return ["", escape(memory.strip()) or "Нет замеров по сервисам"]
    return rows


def event(row: list[Any], now: int) -> str:
    title, start, end = row
    seconds = max(0, (end or now) - start)
    duration = (
        f"{seconds // 3600} ч {(seconds // 60) % 60} мин"
        if seconds >= 3600
        else (f"{seconds // 60} мин" if seconds >= 60 else f"{seconds} с")
    )
    lines = [f"{GOOD if end else WARN} <b>{escape(title)}</b>", f"Начало  {timestamp(start)}"]
    if end:
        lines.append(f"Восстановлено  {timestamp(end)}")
    lines.append(("Длился — " if end else "Продолжается — ") + duration)
    return "\n".join(lines)


@dataclass
class Panel:
    report: str
    meta: dict[str, Any]
    data: dict[str, str]
    incidents: list[list[Any]]
    now: int

    def summary(self) -> str:
        active = [r for r in self.incidents if not r[2]]
        if active:
            return f"{WARN} <b>Открытых инцидентов — {len(active)}</b>\n" + "\n".join(
                escape(r[0]) for r in active[:3]
            )
        if not self.meta:
            return WAIT + " " + escape(self.report.split("\n")[0])
        if "Ошибка доставки" in self.report:
            return WARN + " Не удалось доставить уведомление"
        if any(result != "ok" or failing for _, result, failing in self.meta["profiles"]):
            return WARN + " Не все подключения подтверждены"
        if not self.data:
            return GOOD + " " + escape(self.report.splitlines()[0])
        if any(not v or "нет свежих данных" in v for v in self.data.values()):
            return WAIT + " Не все данные обновлены"
        if (
            not self.data["keys"].startswith("Выгрузка — успешно")
            or "Не открываются после выгрузки" in self.data["keys"]
            or "Нет отметок" in self.data["jobs"]
            or "нет ответа" in self.data["db"]
        ):
            return WARN + " Требуется проверка сервисов"
        return GOOD + " <b>Все системы работают</b>"

    def overview(self) -> list[str]:
        lines = [self.summary()]
        if self.report == "Уведомления отключены":
            lines.extend(["", "Для подключения отправьте /monitor_on с ID группы."])
        if self.meta and self.meta["profiles"]:
            report = self.report.splitlines()
            lines.extend(
                [
                    "",
                    heading("vpn"),
                    escape(report[0]),
                    *detail(report, ("Успешные проверки за сутки", "Подключение в среднем")),
                ]
            )
        if self.data:
            keys = self.data["keys"] or "Очередь — нет свежих данных"
            host = self.data["host"].partition("\n\n")[0]
            lines.extend(
                [
                    "",
                    heading("keys"),
                    *(field(s) for s in keys.splitlines()),
                    *detail(self.data["delivery"].splitlines(), ("Ошибок выгрузки за сутки",)),
                    "",
                    heading("host"),
                    *resources(host or "Ресурсы — нет данных", False)[:3],
                ]
            )
        return lines

    def page(self, name: str, index: int) -> tuple[list[str], int]:
        if name == "monitor":
            return self.overview(), 0
        lines = [heading(name), ""]
        data = self.data
        host, _, memory = data.get("host", "").partition("Память по сервисам")
        if name == "history":
            rows = self.incidents
            if not self.meta:
                lines.append("Нет свежей истории VPN.")
            lines.extend(event(r, self.now) + "\n" for r in rows[index * SIZE : (index + 1) * SIZE])
            lines.extend([] if rows else ["Записей пока нет."])
            return lines, len(rows)
        if name == "vpn":
            profiles = display_profiles(self.meta.get("profiles", []))
            lines.extend(profiles[index * SIZE * 3 : (index + 1) * SIZE * 3])
            lines.extend(
                [
                    "",
                    *(
                        field(s)
                        for s in self.report.splitlines()
                        if not s.startswith(("Обработано", "Последний отчёт"))
                    ),
                ]
            )
            return lines, len(profiles)
        if name == "keys":
            lines.extend(key_rows(data))
        if name == "host":
            lines.extend(resources(host or "Ресурсы — нет данных", True))
            lines.extend(["", "<b>Состояние сервисов</b>"])
            for state in (
                data.get("db") or "База данных — нет данных",
                "Хранилище SQLite — доступно"
                if os.getenv("DATABASE_SQLITE_PATH")
                else "Redis — доступен",
                data.get("jobs") or "Фоновые задачи — нет данных",
            ):
                mark = (
                    GOOD
                    if state.endswith(("— доступен", "— доступно", "— доступна", "— выполняются"))
                    else WARN
                )
                lines.append(f"{mark} {escape(state)}")
        if name == "memory":
            lines.extend(detail(host.splitlines(), ("ОЗУ",)))
            lines.extend(memory_rows(memory))
        return lines, 0

    def render(self, page: str) -> tuple[str, InlineKeyboardMarkup]:
        if not self.meta and not self.data and not self.incidents:
            page = "monitor"
        base, _, offset = page.partition("-")
        size = SIZE * 3 if base == "vpn" else SIZE
        count = len(self.incidents) if base == "history" else len(self.meta.get("profiles", []))
        index = min(int(offset or 0), max(0, (count - 1) // size))
        lines, total = self.page(base, index)
        rows = []

        def action(target: str, text: str = "", icon: str = "") -> InlineKeyboardButton:
            text, icon = (text, icon) if text else PAGES[target]
            callback = "owner:" + target
            return InlineKeyboardButton(
                text=text, icon_custom_emoji_id=ICONS.get(icon), callback_data=callback
            )

        if base == "monitor":
            if self.meta or self.data or self.incidents:
                rows.append([action("vpn"), action("keys")] if self.data else [action("vpn")])
                rows.append(
                    [action("host"), action("history")] if self.data else [action("history")]
                )

        if base == "host" and "Память по сервисам" in self.data.get("host", ""):
            rows.append([action("memory")])
        if total > size:
            nav = []
            if index:
                nav.append(action(f"{base}-{index - 1}", "Предыдущие", "back"))
            if (index + 1) * size < total:
                nav.append(action(f"{base}-{index + 1}", "Следующие", "logs"))
            rows.append(nav)
            lines.append(f"Страница {index + 1} из {(total + size - 1) // size}")
        back = "status" if base == "monitor" else ("host" if base == "memory" else "monitor")
        rows.append([action(page, "Обновить", "refresh"), action(back, "Назад", "back")])
        if base != "history":
            at = (
                self.meta.get("last" if base == "vpn" else "at", self.now)
                if base in ("monitor", "vpn")
                else self.now
            )
            lines.extend(["", timestamp(at)])
        return personalize("\n".join(lines)), InlineKeyboardMarkup(inline_keyboard=rows)


async def load_panel(redis: Redis, bot_id: int, owner: int) -> Panel:
    now = int(time.time())

    def empty(text: str) -> Panel:
        return Panel(text, {}, {}, [], now)

    if os.getenv("DOBBY_MONITOR_ENABLED") != "1":
        return empty("Модуль отключён")
    try:
        plan = configured(owner, bot_id)
        session = activation(plan, await redis.get(approval_key(bot_id)))
        if not session:
            return empty("Уведомления отключены")
        key = status_key(plan, session)
        fields = FIELDS if extended() else ()
        raw, payload, history, *values = await redis.mget(
            [key, key + ":panel", HISTORY, *[HEALTH + f for f in fields]]
        )

        def decode(value: Any) -> str:
            return value.decode() if isinstance(value, bytes) else str(value or "")

        data = {k: decode(v) for k, v in zip(fields, values, strict=True)}
        meta = json.loads(payload) if raw and payload else {}
        report = decode(raw) or "Свежей сводки VPN пока нет"
        incidents = meta.get("incidents", []) + entries(json.loads(history or "{}"))
        incidents.sort(key=lambda r: (bool(r[2]), -(r[2] or r[1])))
        return Panel(report, meta, data, incidents, now)
    except Exception:
        return empty("Не удалось получить состояние мониторинга")
