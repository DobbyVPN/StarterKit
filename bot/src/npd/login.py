"""Interactive operator login. No Telegram, income requests or command-line secrets."""

import argparse
import asyncio
import getpass
import os
import re
import sqlite3
import stat
import sys
import tempfile
import warnings
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from . import ledger
from . import session as auth


def secret(prompt: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt).strip()


class SmsError(ValueError):
    """Only predefined messages may reach the terminal."""


def normalize_phone(value: Any) -> str:
    phone = re.sub(r"[\s()\u2010-\u2015\u2212-]", "", value)
    if not re.fullmatch(r"(?:(?:[+]?7|8))?[0-9]{10}", phone):
        raise SmsError("Номер не распознан. Введите +7 и 10 цифр. Запрос не отправлен.")
    return "7" + phone[-10:]


def _diagnostic_parts(response: httpx.Response) -> tuple[str, str]:
    # Return only fixed labels and internal matching text. Never print the latter.
    if not response.content.strip():
        return "пустой ответ", ""
    if len(response.content) > 65536:
        return "слишком большой ответ", ""
    try:
        body = response.json()
    except (ValueError, RecursionError):
        if "html" in response.headers.get("content-type", "").lower():
            return "HTML", ""
        return "ответ вне JSON", ""

    return _json_diagnostics(body)


def _json_diagnostics(body: Any) -> tuple[str, str]:
    allowed = {
        "code",
        "errorcode",
        "exceptioncode",
        "exceptionmessage",
        "message",
        "error",
        "errors",
        "detail",
        "details",
        "description",
        "reason",
        "title",
        "type",
        "field",
        "loc",
        "msg",
        "violations",
        "fielderrors",
        "defaultmessage",
        "error_description",
        "error_code",
        "exception",
        "cause",
        "usermessage",
    }
    parts = []
    labels = set()

    def visit(value: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                name = key.casefold()
                if name in allowed:
                    labels.add(name)
                    visit(child, depth + 1)
                elif name in ("phone", "requiretptobeactive"):
                    parts.append(name)
        elif isinstance(value, list):
            for child in value[:10]:
                visit(child, depth + 1)
        elif isinstance(value, str):
            parts.append(value[:1024].casefold())

    visit(body)
    label = ", ".join(sorted(labels)) or "нет известных полей"
    return "JSON (" + label + ")", " ".join(parts)


def _validation_details(response: httpx.Response) -> str:
    # Only emit fixed protocol vocabulary. Unknown strings may contain personal data.
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return ""
    if not isinstance(body, dict):
        return ""
    result = []
    for field in ("code", "message"):
        value = body.get(field)
        if not isinstance(value, str):
            continue
        words = re.sub(r"([a-z])([A-Z])", r"\1 \2", value[:1024]).casefold()
        tokens = set(re.findall(r"[a-zа-яё]+", words))
        tags = []
        for markers, label in (
            ({"validation", "валидации", "валидация"}, "валидация"),
            ({"required", "обязательное", "обязательный", "обязателен"}, "обязательный"),
            ({"missing", "отсутствует", "заполнен", "заполнено"}, "заполнение"),
            ({"invalid", "некорректный", "неверный"}, "некорректное значение"),
            ({"device", "устройства", "устройство"}, "устройство"),
            ({"version", "версия", "версии"}, "версия"),
            ({"header", "headers", "заголовок", "заголовка"}, "заголовок"),
            ({"token", "токен", "токена"}, "токен"),
            ({"client", "клиент", "клиента"}, "клиент"),
            ({"consent", "согласие"}, "согласие"),
            ({"verification", "подтверждение"}, "подтверждение"),
            ({"update", "обновите", "обновление"}, "обновление"),
            ({"registration", "регистрация"}, "регистрация"),
            ({"session", "сессия"}, "сессия"),
            ({"request", "запроса"}, "запрос"),
            ({"parameter", "параметр", "field", "поле"}, "параметр"),
        ):
            if tokens & markers:
                tags.append(label)
        result.append(field + " — " + (", ".join(tags) or "нет знакомых слов"))
    return " · ".join(result)


def rejection_hint(response: httpx.Response) -> str:
    _, message = _diagnostic_parts(response)
    message = message.replace("-", "_")
    for markers, hint in (
        (
            ("код уже отправлен", "предыдущий код", "код ещё действует", "код еще действует"),
            "В ответе упомянут предыдущий код. Дождитесь окончания срока его действия.",
        ),
        (
            (
                "already_sent",
                "already_exists",
                "повторная отправка",
                "повторный запрос",
                "повторно запросить",
                "не истек",
                "не истёк",
                "код был отправлен",
            ),
            "В ответе упомянут повторный запрос или действующий код.",
        ),
        (
            ("too_many", "rate_limit", "слишком часто", "лимит", "too many", "limit_exceeded"),
            "Указан лимит запросов. Не повторяйте сразу.",
        ),
        (("captcha", "капч"), "Требуется проверка в официальном кабинете."),
        (
            ("не привязан", "не зарегистрирован", "phone_not_found"),
            "Проверьте привязку номера в официальном кабинете.",
        ),
        (
            ("invalid_phone", "phone_invalid", "неверный формат номера", "некорректный номер"),
            "Проверьте формат телефона.",
        ),
        (
            ("blocked", "заблокир", "access_denied", "доступ ограничен"),
            "В ответе упомянуто ограничение доступа.",
        ),
        (
            ("inactive", "not_active", "снят с уч", "не является плательщиком"),
            "Проверьте статус НПД в официальном кабинете.",
        ),
        (
            ("unavailable", "недоступ", "попробуйте позже", "техническ"),
            "В ответе упомянута недоступность сервиса или просьба повторить позже.",
        ),
        (("requiretptobeactive",), "В ответе упомянут параметр проверки статуса НПД."),
        (("phone", "телефон", "номер абонента"), "В ответе упомянут телефон."),
        (
            ("validation", "required", "обязательн", "не заполнен", "missing"),
            "Причину отказа по общим словам определить нельзя.",
        ),
        (("смс", "sms", "challenge"), "В ответе упомянут запрос кода."),
    ):
        if any(marker in message for marker in markers):
            return " " + hint
    return ""


async def request_sms(client: httpx.AsyncClient, phone: str) -> str:
    try:
        response = await client.post(
            "/api/v2/auth/challenge/sms/start", json={"phone": phone, "requireTpToBeActive": True}
        )
        response.raise_for_status()
        return auth.required(response.json(), "challengeToken")
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 429:
            raise SmsError("Запрос СМС ограничен (HTTP 429). Не повторяйте сразу.") from None
        hint = rejection_hint(exc.response) or " Причина не распознана."
        if status == 422:
            label, _ = _diagnostic_parts(exc.response)
            hint += f"\nДиагностика СМС · {label}."
            if label.startswith("JSON") and (details := _validation_details(exc.response)):
                hint += "\nПризнаки · " + details
            if "retry-after" in exc.response.headers:
                hint += " Сервис просит подождать перед повтором."
        raise SmsError(f"Запрос СМС отклонён (HTTP {status})." + hint) from None
    except httpx.TimeoutException:
        raise SmsError("Таймаут запроса СМС. Доставка неизвестна.") from None
    except httpx.RequestError:
        raise SmsError("Ошибка соединения при запросе СМС.") from None
    except (ValueError, KeyError, TypeError):
        raise SmsError("Ответ на запрос СМС не распознан. Вход остановлен.") from None


async def enroll(client: httpx.AsyncClient, path: Path, shop: str, ask: Any = secret) -> None:
    auth.cipher()  # Fail before prompting or requesting an SMS.
    inn = ask("Введите ИНН самозанятого (12 цифр) — ")
    ledger.receipt_url(inn, "validate")
    prior = auth.load(path) if path.exists() or path.is_symlink() else None
    if prior is not None and (prior["shop"] != shop or prior["inn"] != inn):
        raise ValueError
    phone = normalize_phone(ask("Телефон из «Моего налога» (+7…) — "))
    challenge = await request_sms(client, phone)
    code = ask("Код из СМС (6 цифр) — ")
    if not re.fullmatch("[0-9]{6}", code):
        raise ValueError
    device = uuid4().hex
    response = await client.post(
        "/api/v1/auth/challenge/sms/verify",
        json={
            "phone": phone,
            "challengeToken": challenge,
            "code": code,
            "deviceInfo": auth.device(device),
        },
    )
    response.raise_for_status()
    data = response.json()
    await auth.validate(client, data, inn)
    auth.save(
        path,
        {
            "inn": inn,
            "shop": shop,
            "deviceId": device,
            "refreshToken": auth.required(data, "refreshToken"),
        },
    )


def preflight() -> tuple[str, bool]:
    """Caller holds the issuer lock. No network or changes to the ledger or session."""
    if not ledger.enabled() or os.getenv("NPD_ALLOW_SUBMISSION", "no") != "no":
        raise SystemExit("Для входа включите модуль НПД и задайте NPD_ALLOW_SUBMISSION=no.")
    path = ledger.ROOT / "receipts.sqlite"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_nlink != 1:
        raise PermissionError
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        [(shop,)] = db.execute("SELECT shop FROM config").fetchall()
        db.execute("SELECT payment,state FROM jobs LIMIT 0")
    if not re.fullmatch("[0-9]+", shop):
        raise ValueError
    auth.cipher()
    present = auth.SESSION.exists() or auth.SESSION.is_symlink()
    if present:
        saved = auth.load(auth.SESSION)
        if saved["shop"] != shop:
            raise ValueError
        ledger.receipt_url(saved["inn"], "validate")
        auth.required(saved, "refreshToken")
        auth.required(saved, "deviceId")
    with tempfile.TemporaryDirectory(dir=auth.SESSION.parent) as tmp:
        probe = Path(tmp) / "probe"
        auth.save(probe, {"probe": True})
        if auth.load(probe) != {"probe": True}:
            raise ValueError
    return shop, present


async def run(check_only: bool = False) -> None:
    if not check_only and (not sys.stdin.isatty() or not sys.stderr.isatty()):
        raise SystemExit("Нужен интерактивный терминал.")
    with auth.exclusive(auth.SESSION):
        shop, present = preflight()
        if check_only:
            status = "сессия читается" if present else "первый вход"
            sys.stdout.write(
                f"Магазин {shop}. Журнал и шифрование проверены, {status}. "
                "Без сети, СМС и выпуска чеков.\n"
            )
            return
        prompt = (
            f"Магазин {shop}. Вход через неофициальный интерфейс «Моего налога».\n"
            "Сессия сохранится на диске в зашифрованном виде. Для запроса СМС введите ДА — "
        )
        if input(prompt).strip() != "ДА":
            raise SystemExit("Вход отменён.")
        async with auth.client() as client:
            await enroll(client, auth.SESSION, shop)
    sys.stdout.write("ИНН подтверждён. Сессия сохранена. Чеки не выпускались.\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        allow_abbrev=False, description="Подключение «Моего налога» для владельца"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Проверить файлы без сети и СМС")
    mode.add_argument("--live", action="store_true", help="Разрешить реальный вход по СМС")
    args = parser.parse_args()
    if not (args.live or args.check):
        parser.print_help()
        return
    try:
        asyncio.run(run(check_only=args.check))
    except SmsError as exc:
        raise SystemExit(str(exc)) from None
    except BlockingIOError:
        raise SystemExit("Остановите сервис выдачи или завершите другой вход.") from None
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("Вход отменён.") from None
    except Exception:
        raise SystemExit(
            "Вход не выполнен. Проверьте ключ шифрования, права, журнал, ИНН, телефон и код."
        ) from None


if __name__ == "__main__":
    main()
