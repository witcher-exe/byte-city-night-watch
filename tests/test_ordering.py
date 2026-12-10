"""Ordering, out-of-order, gap timeout, idempotency, concurrency, and isolation tests."""

import asyncio
from copy import deepcopy
import time

import httpx
import pytest

import app as app_mod
from app import NIGHTS, app


def _start_event(session_id: str = "S-ORD-1", gap_timeout_ms: int = 300) -> dict:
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
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _login_event(session_id: str, seq: int, geo: str = "Dhaka") -> dict:
    sec = seq % 60
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": f"2026-12-10T22:01:{sec:02d}+06:00",
        "received_at": f"2026-12-10T22:01:{sec:02d}+06:00",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 500,
            "last_active_days": 1,
            "avg_monthly_out": 20000,
            "home_geo": "Dhaka",
        },
        "device_id": "D-1",
        "geo": geo,
        "success": True,
    }


def _rules_update_event(session_id: str, seq: int) -> dict:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "RULES_UPDATE",
        "ts": f"2026-12-10T22:01:{seq:02d}+06:00",
        "received_at": f"2026-12-10T22:01:{seq:02d}+06:00",
        "rules": {
            "version": "R-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        },
    }


@pytest.fixture(autouse=True)
def _reset():
    NIGHTS.clear()
    orig = app_mod._PROCESS_FN
    yield
    NIGHTS.clear()
    app_mod.set_process_fn(orig)


async def test_ooo_wave_reorders_cleanly():
    order_seen: list[int] = []

    async def rec(night, ev):
        order_seen.append(ev["seq"])
        return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

    app_mod.set_process_fn(rec)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post("/decide", json=_start_event("S-1", gap_timeout_ms=500))).status_code == 200
        assert (await client.post("/decide", json=_login_event("S-1", 2))).status_code == 200

        async def send_later(seq: int, delay: float):
            await asyncio.sleep(delay)
            return await client.post("/decide", json=_login_event("S-1", seq))

        r4, r3 = await asyncio.gather(send_later(4, 0.0), send_later(3, 0.05))
        assert r4.status_code == 200
        assert r3.status_code == 200
        assert order_seen == [1, 2, 3, 4]


async def test_gap_timeout_skips_missing_and_stale_seq_returns_409():
    order_seen: list[int] = []

    async def rec(night, ev):
        order_seen.append(ev["seq"])
        return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

    app_mod.set_process_fn(rec)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post("/decide", json=_start_event("S-GAP", gap_timeout_ms=200))).status_code == 200
        t0 = time.monotonic()
        # Skip seq 2 and 3, send seq 4
        r4 = await client.post("/decide", json=_login_event("S-GAP", 4))
        elapsed = time.monotonic() - t0
        assert r4.status_code == 200
        assert elapsed >= 0.18
        assert order_seen == [1, 4]

        # Late seq 2 and 3 arrive -> 409 STALE_SEQ
        r2 = await client.post("/decide", json=_login_event("S-GAP", 2))
        r3 = await client.post("/decide", json=_login_event("S-GAP", 3))
        assert r2.status_code == 409 and r2.json() == {"error": "STALE_SEQ"}
        assert r3.status_code == 409 and r3.json() == {"error": "STALE_SEQ"}


async def test_duplicate_idempotency_and_payload_mismatch():
    calls = 0

    async def rec(night, ev):
        nonlocal calls
        calls += 1
        return 200, {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [f"call-{calls}"],
            "actions": [],
        }

    app_mod.set_process_fn(rec)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        s = _start_event("S-DUP")
        r1a = await client.post("/decide", json=s)
        assert r1a.status_code == 200

        # Duplicate SESSION_START with different received_at + unlisted extra_note -> identical cached response
        s_dup = deepcopy(s)
        s_dup["received_at"] = "2026-12-10T22:00:59+06:00"
        s_dup["extra_note"] = "retry-with-unlisted-field"
        r1b = await client.post("/decide", json=s_dup)
        assert r1b.status_code == 200
        assert r1b.json() == r1a.json()

        # Different payload on seq 1 -> 409 PAYLOAD_MISMATCH
        s_diff = deepcopy(s)
        s_diff["config"]["hold_capacity_per_hour"] = 99
        r1c = await client.post("/decide", json=s_diff)
        assert r1c.status_code == 409
        assert r1c.json() == {"error": "PAYLOAD_MISMATCH"}

        # Duplicate while pending in OOO buffer returns same answer and calls processor once
        ev2 = _login_event("S-DUP", 2)
        ev3 = _login_event("S-DUP", 3)

        async def send_3a():
            return await client.post("/decide", json=ev3)

        async def send_3b():
            await asyncio.sleep(0.03)
            return await client.post("/decide", json=ev3)

        async def send_3_bad():
            await asyncio.sleep(0.05)
            bad = deepcopy(ev3)
            bad["geo"] = "Khulna"
            return await client.post("/decide", json=bad)

        async def send_2():
            await asyncio.sleep(0.08)
            return await client.post("/decide", json=ev2)

        r3a, r3b, r3bad, r2 = await asyncio.gather(send_3a(), send_3b(), send_3_bad(), send_2())
        assert r2.status_code == 200
        assert r3a.status_code == 200
        assert r3b.status_code == 200
        assert r3b.json() == r3a.json()
        assert r3bad.status_code == 409 and r3bad.json() == {"error": "PAYLOAD_MISMATCH"}
        assert calls == 3  # seq 1, 2, 3 once each


async def test_400_does_not_take_seq_slot():
    order_seen: list[int] = []

    async def rec(night, ev):
        order_seen.append(ev["seq"])
        return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

    app_mod.set_process_fn(rec)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post("/decide", json=_start_event("S-400"))).status_code == 200

        bad = _login_event("S-400", 2)
        bad["success"] = "yes"
        r_bad = await client.post("/decide", json=bad)
        assert r_bad.status_code == 400 and r_bad.json() == {"error": "INVALID_FIELD"}

        # seq 2 valid arrives later -> accepted cleanly
        r_ok = await client.post("/decide", json=_login_event("S-400", 2))
        assert r_ok.status_code == 200
        assert order_seen == [1, 2]


async def test_slow_rules_update_does_not_cause_gap_skip():
    """E3 fix: while seq=2 is compiling (inflight), seq=3 must NOT skip seq=2 even if > gap_timeout_ms."""
    order_seen: list[int] = []

    async def slow_rec(night, ev):
        if ev["type"] == "RULES_UPDATE":
            await asyncio.sleep(0.35)  # longer than gap_timeout_ms=100
        order_seen.append(ev["seq"])
        return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

    app_mod.set_process_fn(slow_rec)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post("/decide", json=_start_event("S-SLOW", gap_timeout_ms=100))).status_code == 200

        async def send_upd():
            return await client.post("/decide", json=_rules_update_event("S-SLOW", 2))

        async def send_after():
            await asyncio.sleep(0.05)
            return await client.post("/decide", json=_login_event("S-SLOW", 3))

        r2, r3 = await asyncio.gather(send_upd(), send_after())
        assert r2.status_code == 200
        assert r3.status_code == 200
        assert order_seen == [1, 2, 3]


async def test_rush_hour_30_concurrent_and_session_isolation():
    seen: dict[str, list[int]] = {"S-A": [], "S-B": []}

    async def rec(night, ev):
        seen[night.session_id].append(ev["seq"])
        return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

    app_mod.set_process_fn(rec)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await asyncio.gather(
            client.post("/decide", json=_start_event("S-A", gap_timeout_ms=1500)),
            client.post("/decide", json=_start_event("S-B", gap_timeout_ms=1500)),
        )
        # Send seq 2..31 shuffled simultaneously across both sessions
        coros = []
        for seq in reversed(range(2, 32)):
            coros.append(client.post("/decide", json=_login_event("S-A", seq)))
            coros.append(client.post("/decide", json=_login_event("S-B", seq)))
        responses = await asyncio.gather(*coros)
        assert all(r.status_code == 200 for r in responses)
        assert seen["S-A"] == list(range(1, 32))
        assert seen["S-B"] == list(range(1, 32))
