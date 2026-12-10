"""Validation tests for Night Watch /decide request parsing and schema."""

from copy import deepcopy
import json

import httpx
import pytest

from app import _NIGHTS, app


def _start_event(session_id: str = "S-VAL-1") -> dict:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 50000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _transfer_event(session_id: str = "S-VAL-1", seq: int = 2) -> dict:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:02+06:00",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 365,
            "last_active_days": 2,
            "avg_monthly_out": 0,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-99",
            "bank": "Brac Bank",
            "name": "Test Payee",
            "first_seen": None,
        },
        "memo": "",
    }


@pytest.fixture(autouse=True)
def _clear_state():
    _NIGHTS.clear()
    yield
    _NIGHTS.clear()


async def _post_raw(raw: bytes, headers: dict[str, str] | None = None) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post("/decide", content=raw, headers=headers or {})


async def _post_json(obj: dict) -> httpx.Response:
    return await _post_raw(json.dumps(obj).encode("utf-8"), {"Content-Type": "application/json"})


async def test_health_get_and_head():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_get = await client.get("/health")
        assert r_get.status_code == 200
        assert r_get.json() == {"status": "ok"}

        r_head = await client.head("/health")
        assert r_head.status_code == 200


async def test_malformed_json_variants():
    for bad in [b"{bad", b"[]", b'"hello"', b"123", b"null", b'{"a": NaN}', b'{"a": Infinity}', b"\xff\xfe"]:
        r = await _post_raw(bad)
        assert r.status_code == 400
        assert r.json() == {"error": "MALFORMED_JSON"}


async def test_bom_and_missing_content_type_accepted():
    ev = _start_event("S-BOM")
    bom_bytes = b"\xef\xbb\xbf" + json.dumps(ev).encode("utf-8")
    r = await _post_raw(bom_bytes, headers={"Content-Type": "text/plain"})
    assert r.status_code == 200


async def test_missing_fields_and_null_required():
    r = await _post_json(_start_event("S-M1"))
    assert r.status_code == 200

    # Missing envelope field
    ev = _transfer_event("S-M1", 2)
    del ev["ts"]
    res = await _post_json(ev)
    assert res.status_code == 400
    assert res.json() == {"error": "MISSING_FIELD"}

    # Null required field
    ev = _transfer_event("S-M1", 2)
    ev["amount"] = None
    res = await _post_json(ev)
    assert res.status_code == 400
    assert res.json() == {"error": "MISSING_FIELD"}

    # Missing counterparty.first_seen KEY (must be MISSING_FIELD even though value can be null)
    ev = _transfer_event("S-M1", 2)
    del ev["counterparty"]["first_seen"]
    res = await _post_json(ev)
    assert res.status_code == 400
    assert res.json() == {"error": "MISSING_FIELD"}


async def test_optional_memo_and_empty_string_accepted():
    assert (await _post_json(_start_event("S-OPT"))).status_code == 200
    ev = _transfer_event("S-OPT", 2)
    del ev["memo"]
    assert (await _post_json(ev)).status_code == 200

    ev2 = _transfer_event("S-OPT", 3)
    ev2["memo"] = None
    assert (await _post_json(ev2)).status_code == 200


async def test_invalid_field_strict_types_and_bounds():
    assert (await _post_json(_start_event("S-INV"))).status_code == 200

    cases = []

    # bool as amount (True is subclass of int in Python!)
    e = _transfer_event("S-INV")
    e["amount"] = True
    cases.append(e)

    # string as amount
    e = _transfer_event("S-INV")
    e["amount"] = "100"
    cases.append(e)

    # zero amount
    e = _transfer_event("S-INV")
    e["amount"] = 0
    cases.append(e)

    # negative amount
    e = _transfer_event("S-INV")
    e["amount"] = -5
    cases.append(e)

    # bad timestamp timezone
    e = _transfer_event("S-INV")
    e["ts"] = "2026-12-10T22:05:00Z"
    cases.append(e)

    # bad calendar date on ts
    e = _transfer_event("S-INV")
    e["ts"] = "2026-02-30T22:05:00+06:00"
    cases.append(e)

    # bad first_seen date
    e = _transfer_event("S-INV")
    e["counterparty"]["first_seen"] = "2026-13-01"
    cases.append(e)

    # unknown rail
    e = _transfer_event("S-INV")
    e["rail"] = "SWIFT"
    cases.append(e)

    # SESSION_START with seq != 1
    e = _start_event("S-BADSTART")
    e["seq"] = 2
    cases.append(e)

    # int-encoded memo
    e = _transfer_event("S-INV")
    e["memo"] = 123
    cases.append(e)

    for bad_ev in cases:
        res = await _post_json(bad_ev)
        assert res.status_code == 400, f"Expected 400 for {bad_ev}, got {res.status_code} {res.text}"
        assert res.json() == {"error": "INVALID_FIELD"}


async def test_received_at_before_ts_and_different_customer_id_not_rejected():
    assert (await _post_json(_start_event("S-CORR"))).status_code == 200
    ev = _transfer_event("S-CORR", 2)
    ev["received_at"] = "2026-12-10T22:00:00+06:00"
    ev["customer"]["id"] = "C-OTHER"
    res = await _post_json(ev)
    assert res.status_code == 200


async def test_unknown_type_session_and_account():
    assert (await _post_json(_start_event("S-UNK"))).status_code == 200

    # UNKNOWN_TYPE
    ev = _transfer_event("S-UNK", 2)
    ev["type"] = "WIRE_TRANSFER"
    res = await _post_json(ev)
    assert res.status_code == 400
    assert res.json() == {"error": "UNKNOWN_TYPE"}

    # UNKNOWN_SESSION
    ev = _transfer_event("S-DOES-NOT-EXIST", 2)
    res = await _post_json(ev)
    assert res.status_code == 400
    assert res.json() == {"error": "UNKNOWN_SESSION"}

    # UNKNOWN_ACCOUNT (source)
    ev = _transfer_event("S-UNK", 2)
    ev["account_id"] = "A-999"
    res = await _post_json(ev)
    assert res.status_code == 400
    assert res.json() == {"error": "UNKNOWN_ACCOUNT"}

    # UNKNOWN_ACCOUNT (INTERNAL transfer counterparty not in config.accounts)
    ev = _transfer_event("S-UNK", 2)
    ev["rail"] = "INTERNAL"
    ev["counterparty"]["account_id"] = "X-99"
    res = await _post_json(ev)
    assert res.status_code == 400
    assert res.json() == {"error": "UNKNOWN_ACCOUNT"}

    # Valid INTERNAL transfer to A-2
    ev = deepcopy(_transfer_event("S-UNK", 2))
    ev["rail"] = "INTERNAL"
    ev["counterparty"]["account_id"] = "A-2"
    res = await _post_json(ev)
    assert res.status_code == 200
