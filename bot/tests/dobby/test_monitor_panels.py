import json
from unittest.mock import AsyncMock

from src.core import branding
from src.infrastructure.dobby.operations import State, track_alert
from src.monitoring.evidence import PERIODS, stats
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
    assert p.render("memory")[1].inline_keyboard[-1][-1].callback_data == "owner:host"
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


def test_key_icons_and_counters(monkeypatch):
    for i, role in enumerate(
        ("users", "clock", "chat", "renew", "status_check", "status_warn", "status_wait"), 100
    ):
        monkeypatch.setitem(branding.ICONS, role, str(i))
    p = sample()
    p.data["delivery"] = (
        "Ошибок выгрузки за сутки — 0\nДо готовности за сутки в среднем — 2,1 с (5)\n"
        "Сообщения с ключом с начала учёта\nTelegram принял — 24\n"
        "Без подтверждения — 0\nДругие уведомления без подтверждения — 0"
    )
    text, k = p.render("keys")
    for i in range(100, 105):
        assert f'emoji-id="{i}"' in text
    assert 'emoji-id="105"' not in text
    assert "Сообщений с ключом принято — <b>24</b>" in text
    assert "Среднее время выдачи — <b>2,1 с (5)</b>" in text
    assert k.inline_keyboard[-1][-1].callback_data == "owner:monitor"
    p.data["keys"] = "Выгрузка — ошибка\nОжидают ключ — 3\nНе открываются после выгрузки — 2"
    p.data["renew"] = "Оплаченные продления без подтверждения более минуты — 1"
    text, _ = p.render("keys")
    assert text.count('emoji-id="105"') == 3 and 'emoji-id="106"' in text
    assert 'emoji-id="104"' not in text


def test_per_profile_navigation_and_method(monkeypatch):
    panel = sample()
    monkeypatch.setenv("DOBBY_MONITOR_LABELS", json.dumps({"XRAY.a": "VLESS <gRPC>"}))
    rows = {"samples": [[panel.now, "ok", 500, 300, 1, 1]]}
    summary = {k: stats(rows, panel.now, v) for k, v in PERIODS.items()}
    panel.meta.update(
        profiles=panel.meta["profiles"] * 6,
        breakdown=[["lab", "XRAY.a", summary]] * 6,
        country=True,
        services=[["primary", "ipify"]],
    )
    keys = panel.render("vpn")[1].inline_keyboard[0]
    assert [k.callback_data for k in keys] == ["owner:hour", "owner:method"]
    assert "api.ipify.org" in panel.render("method")[0]
    for key in PERIODS:
        text, keyboard = panel.render(key)
        assert "VLESS &lt;gRPC&gt;" in text and "0,30 с" in text
        assert "DNS — 1" in text and "после повторов DNS — 1 из 1" in text
        assert len(text) < 4096
        assert keyboard.inline_keyboard[-1][-1].callback_data == "owner:vpn"
        assert ui.allowed(key + "-1") and "Страница 2 из 2" in panel.render(key + "-1")[0]
