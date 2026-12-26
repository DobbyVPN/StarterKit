import os
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from src.core.runtime import RedisConfig
from src.infrastructure.dobby import health, operations
from src.infrastructure.dobby.export_job import LastExport
from src.infrastructure.dobby.health import Load, dashboard, key_stats, pressure, uploaded_pending
from src.infrastructure.dobby.operations import LocalHealth


def test_uploaded_requires_matching_key_and_fresh_checks():
    def count(upload, checked, now):
        return uploaded_pending(
            frozenset({"fake"}), "test-{id}", {"test-fake": 100, "other": 2}, upload, checked, now
        )

    assert count(80, 219, 220) == 0
    assert count(80, 220, 220) == 1
    assert count(200, 220, 220) == 0
    assert count(80, 220, 371) == 0
    assert count(230, 220, 240) == 0


def test_host_samples_and_gaps():
    host = Load()

    def sample(total, idle):
        return health.Resources(total, idle, 55, 100, 70, 100, 25)

    assert "Процессор" not in host.sample(100, sample(100, 60))[1]
    assert host.sample(130, sample(200, 135))[1]["Процессор"] == 25
    assert "Процессор" not in host.sample(500, sample(300, 180))[1]
    state = {}
    for t in (0, 60, 180, 240, 300):
        assert pressure(state, 90, 90, t) is None
    assert pressure(state, 90, 90, 360)
    assert pressure(state, 85, 90, 390) is None
    assert pressure(state, 85, 90, 420) is False


async def test_cache_incident_and_recovery_only_once():
    alerts = AsyncMock()
    alerts.redis.ping.side_effect = [TimeoutError(), TimeoutError(), TimeoutError(), True, True]
    health = LocalHealth()
    for now in (1000, 1060, 1090, 1120, 1150):
        await health.cache(alerts, now)
    assert alerts.send.await_count == 2
    assert "снова доступен" in alerts.send.await_args.args[0]


async def test_dashboard_unknown_not_zero_and_telegram_not_read_receipt():
    redis = AsyncMock()
    redis.mget.return_value = [None] * 6
    assert "Очередь — нет свежих данных" in await dashboard(redis)
    redis.mget.return_value = [b"5", b"1", None, None, b"1"]
    redis.zcount.return_value = 2
    redis.zrangebyscore.return_value = [b"3:private", b"7:private"]
    result = await key_stats(redis, 100000)
    assert "5,0 с (2)" in result
    assert "private" not in result
    assert "Telegram принял — 5" in result
    assert "Без подтверждения — 1" in result


async def test_key_summary_identifies_only_exported_pending(monkeypatch):
    redis = AsyncMock()
    alerts = operations.Alerts(AsyncMock(), 1, redis)
    redis.get.return_value = b"995"
    redis.mget.return_value = [0] * 5
    redis.zrangebyscore.return_value = []
    redis.zcount.return_value = 0
    state = AsyncMock()
    state.get_last.return_value = LastExport(frozenset({"private"}), 800)
    state.get_held.return_value = None
    monkeypatch.setattr(operations, "RedisExportState", lambda _: state)
    template = operations.DobbyConfig().subscription_url_template
    pending = {template.replace("{id}", "private"): 810}
    lines = []
    result = await operations.describe_keys(alerts, 1000, pending, False, "delay", lines)
    assert "Список передан" in result
    assert "private" not in repr(redis.set.await_args_list)
    assert "private" not in str(lines)
    state.get_held.return_value = "held"
    assert await operations.describe_keys(alerts, 1000, pending, False, "delay", []) == "delay"


async def test_real_redis_timing_and_expiry(monkeypatch):
    if os.getenv("DOBBY_DB_TESTS") != "1":
        pytest.skip("CI database environment required")
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    monkeypatch.setenv("DOBBY_MONITOR_HEALTH", "1")
    monkeypatch.setattr(health, "READY", "test:" + uuid4().hex)
    async with Redis.from_url(RedisConfig().dsn) as redis:
        try:
            for now in (100, 100000, 100000):
                await health.ready_sample(redis, datetime.fromtimestamp(now - 3, UTC), now)
            assert await redis.zcard(health.READY) == 2
            assert await redis.ttl(health.READY) > 0
            assert "3,0 с (2)" in await key_stats(redis, 100000)
        finally:
            await redis.delete(health.READY)


def test_display_used_free_and_reserved_blocks():
    gb = 1024**3
    details = health.breakdown(
        '{"at":100,"bytes":{"bot":1048576,"jobs":2097152}}', 101, 5 * health.MIB
    )
    assert "Бот — 1 МиБ" in details
    assert "Фоновые задачи — 2 МиБ" in details
    assert "Система и прочее (оценка) — 2 МиБ" in details
    assert "Redis" not in details
    values = health.Resources(100, 50, gb, 2 * gb, 6 * gb, 10 * gb, 3 * gb, details)
    report, points = Load().sample(100, values)
    assert "ОЗУ — занято 1,00 из 2,00 ГиБ (50%)" in report
    assert "Диск — занято 6,00 из 10,00 ГиБ (60%)" in report
    assert "Доступно на диске — 3,00 ГиБ" in report
    assert points["Диск"] == 70
    assert details in report


def test_overlapping_cache_accounting():
    output = health.breakdown('{"at":100,"bytes":{"bot":10000000}}', 101, 5000000)
    assert "кеша" in output
    assert "Система и прочее" not in output


@pytest.mark.parametrize(
    "data",
    [
        '{"at":1,"bytes":{"bot":123}}',
        '{"at":101,"bytes":{"bot":123}}',
        '{"at":100,"bytes":{"secret":123,"bot":12}}',
        '{"at":100,"bytes":{"bot":true}}',
        '{"at":100,"bytes":{"bot":-1}}',
        '{"at":100,"bytes":[]}',
        "x" * 1025,
        "{",
    ],
)
def test_bad_service_report_does_not_break_host_metrics(monkeypatch, tmp_path, data):
    path = tmp_path / "usage.json"
    monkeypatch.setattr(health, "MEMORY_REPORT", path)
    monkeypatch.setattr(health.time, "time", lambda: 100)
    monkeypatch.delenv("DOBBY_SERVICE_MEMORY", raising=False)
    assert health.memory_details(100) == ""
    monkeypatch.setenv("DOBBY_SERVICE_MEMORY", "1")
    assert "Нет свежих данных" in health.memory_details(100)
    path.write_text(data)
    assert health.memory_details(100).strip() == "Память по сервисам\nНет свежих данных"
