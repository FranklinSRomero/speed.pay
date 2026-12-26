import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.infrastructure.database import SessionLocal, init_database
from app.infrastructure.repositories_impl import SqlAlchemyConfigRepository
from app.main import fastapi_app
from app.presentation import dependencies

T0 = datetime(2026, 12, 26, 15, 0, 5, 120000, tzinfo=timezone.utc)
PUSH, SMS, EMAIL = "ANDROID_NOTIFICATION", "ANDROID_SMS", "EMAIL_IMAP"


@pytest.fixture
def ingest(monkeypatch):
    async def no_audio(*_args, **_kwargs):
        return None

    monkeypatch.setattr(dependencies._tts_singleton, "synthesize_deposit_phrase", no_audio)
    init_database()
    with SessionLocal() as db:
        token = SqlAlchemyConfigRepository(db).get_settings().api_token
    client = TestClient(fastapi_app)
    alias = f"Caja {uuid4().hex[:8]}"

    def _send(sender, raw, seconds=0.0, source=PUSH, amount="18000"):
        return client.post(
            "/api/deposits/ingest",
            headers={"X-Api-Token": token},
            json={
                "account_alias": alias, "sender_name": sender, "amount_cop": amount,
                "raw_notification": raw, "source": source,
                "captured_at": (T0 + timedelta(seconds=seconds)).isoformat(),
            },
        ).status_code

    return _send


def test_two_anonymous_customers_with_same_amount_are_both_saved(ingest) -> None:
    raw = "Recibiste un pago con QR de $18.000"
    assert ingest("Cliente Nequi", raw) == 201
    assert ingest("Cliente Nequi", raw, 40) == 201


def test_same_person_paying_twice_is_saved_twice(ingest) -> None:
    assert ingest("Ana Ruiz", "Recibiste $18.000 de Ana Ruiz Ref: M1000001") == 201
    assert ingest("Ana Ruiz", "Recibiste $18.000 de Ana Ruiz Ref: M2000002", 30) == 201


def test_network_retry_is_still_a_duplicate(ingest) -> None:
    assert ingest("Ana Ruiz", "Recibiste $18.000 de Ana Ruiz") == 201
    assert ingest("Ana Ruiz", "Recibiste $18.000 de Ana Ruiz") == 409


def test_one_payment_through_three_channels_counts_once(ingest) -> None:
    assert ingest("Luis Paz", "Luis Paz te envió $18.000") == 201
    assert ingest("Cliente QR/SMS", "Nequi: pago QR $18.000", 10, SMS) == 409
    assert ingest("Cliente QR/Email", "Nequi pago QR $18.000", 20, EMAIL) == 409


def test_two_payments_with_two_channels_each_count_twice(ingest) -> None:
    assert ingest("Luis Paz", "Luis Paz te envió $18.000") == 201
    assert ingest("Eva Gil", "Eva Gil te envió $18.000", 5) == 201
    assert ingest("Luis Paz", "Recibiste $18.000 de Luis Paz", 8, SMS) == 409
    assert ingest("Eva Gil", "Recibiste $18.000 de Eva Gil", 9, SMS) == 409
    assert ingest("Cliente QR/SMS", "Nequi: pago QR $18.000", 12, SMS) == 201


def test_billion_amount_does_not_crash(ingest) -> None:
    assert ingest("Ana Ruiz", "x", amount="1000000000") == 201


def test_session_signed_with_the_published_key_is_rejected() -> None:
    import jwt

    forged = jwt.encode({"sub": "1"}, "nequipos-dev-secret-change-in-production-64-bytes-minimum", "HS256")
    res = TestClient(fastapi_app).get("/api/admin/config", headers={"Authorization": f"Bearer {forged}"})
    assert res.status_code == 401
    assert "JWT" in res.json()["detail"]


def _payload(alias, sender, raw, source, seconds=0):
    return {
        "account_alias": alias, "sender_name": sender, "amount_cop": "18000", "raw_notification": raw,
        "source": source, "captured_at": (T0 + timedelta(seconds=seconds)).isoformat(),
    }


def _post_together(monkeypatch, tts, payloads):
    monkeypatch.setattr(dependencies._tts_singleton, "synthesize_deposit_phrase", tts)
    with SessionLocal() as db:
        headers = {"X-Api-Token": SqlAlchemyConfigRepository(db).get_settings().api_token}

    async def run():
        transport = httpx.ASGITransport(app=fastapi_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await asyncio.gather(
                *(client.post("/api/deposits/ingest", headers=headers, json=p) for p in payloads)
            )

    return asyncio.run(run())


def test_two_channels_arriving_during_slow_audio_count_once(ingest, monkeypatch) -> None:
    async def slow(*_args, **_kwargs):
        await asyncio.sleep(0.3)
        return "pago.mp3"

    alias = f"Caja {uuid4().hex[:8]}"
    res = _post_together(monkeypatch, slow, [
        _payload(alias, "Luis Paz", "Luis Paz te envió $18.000", PUSH),
        _payload(alias, "Luis Paz", "Recibiste $18.000 de Luis Paz", SMS, 1),
    ])
    assert sorted(r.status_code for r in res) == [201, 409]
    saved = next(r for r in res if r.status_code == 201).json()
    assert "pago.mp3" in str(saved)


def test_audio_failure_does_not_lose_the_payment(ingest, monkeypatch) -> None:
    async def broken(*_args, **_kwargs):
        raise OSError("disco lleno")

    res = _post_together(monkeypatch, broken, [_payload(f"Caja {uuid4().hex[:8]}", "Eva Gil", "x", PUSH)])
    assert res[0].status_code == 201
