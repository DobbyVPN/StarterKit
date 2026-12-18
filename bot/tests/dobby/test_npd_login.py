import json
from unittest.mock import Mock

import httpx
import pytest

from src.npd import login, session
from src.npd.issuer import Cabinet

pytestmark = pytest.mark.usefixtures("npd_key")

INN = "000000000000"
PHONE = "+7 (000) 000-00-00"


async def test_login_then_refresh(tmp_path):
    path = tmp_path / "session.json"
    ask = Mock(side_effect=[INN, PHONE, "123456"])
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.method == "GET":
            assert request.url.path == "/api/v1/user"
            assert request.headers["authorization"] == "Bearer second"
            return httpx.Response(200, json={"inn": INN})
        data = json.loads(request.content)
        if len(calls) == 1:
            assert data == {"phone": "70000000000", "requireTpToBeActive": True}
            return httpx.Response(200, json={"challengeToken": "challenge"})
        if len(calls) == 2:
            assert data["code"] == "123456" and data["challengeToken"] == "challenge"
            return httpx.Response(
                200, json={"token": "first", "refreshToken": "renew", "profile": {"inn": INN}}
            )
        assert data["deviceInfo"]["sourceDeviceId"] == session.load(path)["deviceId"]
        assert data["refreshToken"] == "renew"
        return httpx.Response(200, json={"token": "second", "refreshToken": "rotated"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="https://test.invalid"
    ) as client:
        await login.enroll(client, path, "123", ask)
        assert path.stat().st_mode & 0o777 == 0o600
        assert set(session.load(path)) == {"shop", "inn", "refreshToken", "deviceId"}
        await Cabinet(client, path).authorize("123")
    assert session.load(path)["refreshToken"] == "rotated"
    assert calls == [
        "/api/v2/auth/challenge/sms/start",
        "/api/v1/auth/challenge/sms/verify",
        "/api/v1/auth/token",
        "/api/v1/user",
    ]


@pytest.mark.parametrize(
    "reason", ["shop", "inn", "code", "redirect", "missing", "timeout", "wrong"]
)
async def test_failed_login_preserves_previous(tmp_path, reason):
    path = tmp_path / "session.json"
    session.save(path, {"shop": "123", "inn": INN, "refreshToken": "existing"})
    original = path.read_bytes()
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(200, json={"challengeToken": "challenge"})
        if reason == "timeout":
            raise httpx.ReadTimeout("timeout")
        if reason == "redirect":
            return httpx.Response(307, headers={"Location": "https://other.invalid"})
        return httpx.Response(
            200,
            json={
                "profile": {"inn": "111111111111" if reason == "wrong" else INN},
                "token": "mock",
                "refreshToken": None if reason == "missing" else "new",
            },
        )

    ask = Mock(
        side_effect=[
            "111111111111" if reason == "inn" else INN,
            PHONE,
            "12" if reason == "code" else "123456",
        ]
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="https://test.invalid"
    ) as client:
        with pytest.raises((ValueError, httpx.HTTPError)):
            await login.enroll(client, path, "456" if reason == "shop" else "123", ask)
    assert len(calls) == {"shop": 0, "inn": 0, "code": 1}.get(reason, 2)
    assert original == path.read_bytes()


def test_private_and_exclusive(tmp_path):
    path = tmp_path / "session.json"
    tmp_path.chmod(0o700)
    with session.exclusive(path), pytest.raises(BlockingIOError), session.exclusive(path):
        pytest.fail("overlapping sessions")
    tmp_path.chmod(0o755)
    with pytest.raises(PermissionError), session.exclusive(path):
        pytest.fail("insecure directory")


def test_no_live_login_by_default(monkeypatch):
    monkeypatch.setattr(login.sys, "argv", ["login"])
    monkeypatch.setattr(session, "client", lambda: pytest.fail("network"))
    login.main()


@pytest.mark.parametrize("case", ["first", "existing", "wrong_shop", "enabled", "permissions"])
async def test_offline_preflight(tmp_path, monkeypatch, capsys, case):
    path = tmp_path / "session.json"
    monkeypatch.setattr(session, "SESSION", path)
    monkeypatch.setattr(login.ledger, "ROOT", tmp_path)
    monkeypatch.setenv("STARTERKIT_RECEIPTS", login.ledger.MODE)
    monkeypatch.setenv("NPD_ALLOW_SUBMISSION", "yes" if case == "enabled" else "no")
    monkeypatch.setattr(session, "client", lambda: pytest.fail("unexpected network"))
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unexpected prompt"))
    login.ledger.initialize(tmp_path, "123")
    db = tmp_path / "receipts.sqlite"
    original = db.read_bytes()
    if case == "permissions":
        db.chmod(0o644)
    if case in ("existing", "wrong_shop"):
        session.save(
            path,
            {
                "shop": "123" if case == "existing" else "456",
                "inn": INN,
                "refreshToken": "synthetic-token",
                "deviceId": "test",
            },
        )
    before = path.read_bytes() if path.exists() else None
    if case in ("first", "existing"):
        await login.run(check_only=True)
    else:
        with pytest.raises((ValueError, PermissionError, SystemExit)):
            await login.run(check_only=True)
    assert db.read_bytes() == original
    assert (path.read_bytes() if path.exists() else None) == before
    output = capsys.readouterr().out
    assert INN not in output and "synthetic-token" not in output


def test_pasted_phone():
    for value in ("+7\u00a0000\u202f000‑00–00", "80000000000", "0000000000"):
        assert login.normalize_phone(value) == "70000000000"
    with pytest.raises(login.SmsError):
        login.normalize_phone("+700000")


@pytest.mark.parametrize("status", [200, 400, 403, 429, 503])
async def test_safe_sms_error(status):
    def respond(request):
        return httpx.Response(status, json={"error": "private-response"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="https://test.invalid"
    ) as client:
        with pytest.raises(login.SmsError) as error:
            await login.request_sms(client, PHONE)
    assert PHONE not in str(error.value)
    assert "private-response" not in str(error.value)
    assert ("не распознан" if status == 200 else str(status)) in str(error.value)


@pytest.mark.parametrize(
    "reason, expected",
    [
        ("RATE_LIMIT", "лимит"),
        ("PHONE_NOT_FOUND", "привязку"),
        ("CAPTCHA_REQUIRED", "проверка"),
        ("INVALID_PHONE", "формат"),
        ("UNKNOWN", ""),
    ],
)
def test_422_safe_hint(reason, expected):
    response = httpx.Response(422, json={"code": reason, "message": PHONE, "token": INN})
    hint = login.rejection_hint(response)
    assert PHONE not in hint and INN not in hint
    assert (expected in hint) if expected else not hint
    assert not login.rejection_hint(httpx.Response(422, text=PHONE))


def test_sms_exception_message_only_shows_static_hint():
    response = httpx.Response(422, json={"exceptionMessage": f"Код уже отправлен на {PHONE}"})
    hint = login.rejection_hint(response)
    assert "предыдущий код" in hint and PHONE not in hint
    assert not login.rejection_hint(httpx.Response(422, json={"exceptionMessage": PHONE}))


@pytest.mark.parametrize(
    "body,expected",
    [
        ({"detail": [{"loc": ["body", "phone"], "msg": "missing"}]}, "телефон"),
        ({"errors": {"errorCode": "SMS_ALREADY_SENT"}}, "повторный запрос"),
        ({"error": {"reason": "CAPTCHA_REQUIRED"}}, "проверка"),
        ({"exceptionCode": "TP_NOT_ACTIVE"}, "статус НПД"),
        ({"message": "unknown"}, "Причина не распознана"),
    ],
)
async def test_nested_sms_diagnostic(body, expected):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            422,
            headers={"Retry-After": "123456"},
            json={**body, "description": f"{PHONE} {INN} 123456 secret", "secret": "secret"},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="https://test.invalid"
    ) as client:
        with pytest.raises(login.SmsError) as error:
            await login.request_sms(client, PHONE)
    message = str(error.value)
    assert len(calls) == 1
    assert expected in message and "JSON" in message and "подождать" in message
    assert not any(value in message for value in (PHONE, INN, "123456", "secret"))


def test_only_static_diagnostic_words():
    response = httpx.Response(
        422,
        json={"code": "DEVICE_REQUIRED", "message": f"missing header {INN} {PHONE} secret 123456"},
    )
    assert login._validation_details(response) == (
        "code — обязательный, устройство · message — заполнение, заголовок"
    )
    assert login._validation_details(httpx.Response(422, json={"code": "secret"})) == (
        "code — нет знакомых слов"
    )
