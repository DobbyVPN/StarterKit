import json
from unittest.mock import AsyncMock

from src.core import branding
from src.infrastructure.dobby.operations import State, track_alert
from src.monitoring.history import entries, transition
from src.monitoring.observer import track_incidents
from src.telegram import monitor_panels as ui


def sample():
    return ui.Panel(
        "Все подключения работают — 1 из 1\nПодключение в среднем — 0,50 с\n"
        "Успешные проверки за сутки — 100%",
        {"at": 1700000000, "profiles": [["XRAY.a", "ok", False]]},
        {
            "keys": "Выгрузка — успешно\nОжидают ключ — 0",
            "delivery": "Ошибок выгрузки за сутки — 0\nВ среднем — нет замеров",
            "renew": "Продления — 0",
            "host": "Загрузка процессора — 10%\nОЗУ — занято 1 из 2 ГиБ (50%)\n"
            "Диск — занято 2 из 4 ГиБ (50%)\n\nПамять по сервисам\nБот — 100 МиБ",
            "db": "PostgreSQL — доступен",
            "jobs": "Фоновые задачи — выполняются",
        },
        [],
        1700000010,
    )


def test_pages(monkeypatch):
    monkeypatch.setitem(branding.ICONS, "net", "123")
    monkeypatch.setenv("DOBBY_MONITOR_LABELS", json.dumps({"XRAY.a": "VLESS <gRPC>"}))
    p = sample()
    home, k = p.render("monitor")
    assert "Все системы работают" in home and "100 МиБ" not in home and "<blockquote>" not in home
    assert k.inline_keyboard[0][0].icon_custom_emoji_id == "123"
    assert 'emoji-id="123"' in home
    assert "VLESS &lt;gRPC&gt;" in p.render("vpn")[0]
    assert "нет замеров" not in p.render("keys")[0]
    assert "100 МиБ" in p.render("memory")[0]
    assert p.render("host")[1].inline_keyboard[0][0].callback_data == "owner:memory"
    assert p.render("memory", True)[1].inline_keyboard[-1][-1].callback_data == "host"
    for page in ui.PAGES:
        body, keyboard = p.render(page)
        assert "[[icon:" not in body and len(body) < 4096
        assert keyboard.inline_keyboard[-1][0].callback_data == "owner:" + page
    p.data["jobs"] = ""
    assert "Все системы работают" not in p.summary()


def test_archive():
    p = sample()
    book = {}
    for i in range(35):
        transition(book, "vpn", "VPN", i + 1)
        transition(book, "vpn", "VPN", i + 2)
        transition(book, "vpn", "VPN", i + 2, i + 3)
    transition(book, "control", "Проверка IP", 100)
    p.incidents = entries(book)
    assert len(p.incidents) == 31 and p.incidents[1][1:] == [35, 37]
    body, buttons = p.render("history")
    assert "Восстановлено" in body and "Продолжается" in body
    assert buttons.inline_keyboard[0][0].callback_data == "owner:history-1"
    assert "Страница 8" in p.render("history-999")[0]
    assert "Проверка IP" in p.summary()
    assert not ui.allowed("history--1") and not ui.allowed("keys-2")


def test_history_independent_of_delivery():
    node = {"pending": {"vpn": ["private detail", 100]}, "current": {"vpn": "private detail"}}
    track_incidents(node, 120)
    node["current"] = {}
    track_incidents(node, 180)
    track_incidents(node, 240)
    assert entries(node["history"]) == [["Сбой VPN", 100, 180]]


async def test_history_after_grace(monkeypatch):
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    monkeypatch.setenv("DOBBY_MONITOR_HEALTH", "1")
    redis = AsyncMock()
    redis.get.return_value = None
    state = State(100)
    await track_alert(redis, "keys", "Очередь", state, 110, 100, 60)
    redis.set.assert_not_awaited()
    await track_alert(redis, "keys", "Очередь", state, 170, 100, 60)
    redis.get.return_value = redis.set.await_args.args[1]
    await track_alert(redis, "keys", "Очередь", state, 180, 0, 60)
    assert entries(json.loads(redis.set.await_args.args[1])) == [["Очередь", 100, 180]]


async def test_route_required(monkeypatch):
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    monkeypatch.setattr(ui, "configured", lambda *_: None)
    monkeypatch.setattr(ui, "activation", lambda *_: None)
    redis = AsyncMock()
    p = await ui.load_panel(redis, 20, 10)
    redis.mget.assert_not_awaited()
    assert "отключены" in p.render("host")[0]
