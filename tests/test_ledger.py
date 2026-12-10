"""Tests for 7-step bank decision pipeline, holds, capacity, freeze, verdicts, and INTERNAL transfers."""

import httpx
import pytest

import engine
from app import NIGHTS, app


@pytest.fixture(autouse=True)
def _reset():
    NIGHTS.clear()
    orig_compile = engine._COMPILE_FN
    yield
    NIGHTS.clear()
    engine.set_compile_fn(orig_compile)


def _cust(cid: str = "C-1") -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


async def test_pipeline_capacity_internal_verdicts_and_freeze():
    # Custom deterministic compiler based on memo tag
    async def test_compiler(ruleset: dict):
        compiled = []
        for r in ruleset["rules"]:
            if r["id"] == "R-HOLD":
                compiled.append({
                    "id": "R-HOLD",
                    "priority": r["priority"],
                    "enabled": r["enabled"],
                    "when": {"fact": "event.memo", "op": "eq", "value": "holdme"},
                    "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
                    "stop": True,
                })
            elif r["id"] == "R-FREEZE":
                compiled.append({
                    "id": "R-FREEZE",
                    "priority": r["priority"],
                    "enabled": r["enabled"],
                    "when": {"fact": "event.memo", "op": "eq", "value": "freezeme"},
                    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                    "stop": True,
                })
            elif r["id"] == "R-FRAUD-CHECK":
                compiled.append({
                    "id": "R-FRAUD-CHECK",
                    "priority": r["priority"],
                    "enabled": r["enabled"],
                    "when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
                    "stop": True,
                })
        return compiled

    engine.set_compile_fn(test_compiler)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Start night with hold_capacity_per_hour = 1, A-1: 10000, A-2: 5000
        start = {
            "session_id": "S-LED",
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 1,
                "gap_timeout_ms": 1500,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
                ],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {"id": "R-HOLD", "priority": 10, "enabled": True, "text": "hold"},
                        {"id": "R-FREEZE", "priority": 20, "enabled": True, "text": "freeze"},
                        {"id": "R-FRAUD-CHECK", "priority": 30, "enabled": True, "text": "fraud"},
                    ],
                },
            },
        }
        assert (await client.post("/decide", json=start)).status_code == 200

        # seq 2: INTERNAL transfer A-1 -> A-2 for 4000, HOLD -> A-1=6000, A-2 still 5000!
        tx2 = {
            "session_id": "S-LED", "seq": 2, "type": "TRANSFER",
            "ts": "2026-12-10T22:10:00+06:00", "received_at": "2026-12-10T22:10:00+06:00",
            "customer": _cust("C-1"), "account_id": "A-1", "amount": 4000, "rail": "INTERNAL",
            "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "A-2", "bank": "Byte", "name": "C2", "first_seen": None},
            "memo": "holdme",
        }
        r2 = (await client.post("/decide", json=tx2)).json()
        assert r2["decision"] == "HOLD"
        assert r2["balance_after"] == 6000
        assert NIGHTS["S-LED"].accounts["A-2"] == 5000  # Not credited yet!

        # seq 3: another HOLD in same hour 22 -> capacity exceeded -> APPROVE with HOLD_CAPACITY_EXCEEDED!
        tx3 = {
            "session_id": "S-LED", "seq": 3, "type": "TRANSFER",
            "ts": "2026-12-10T22:15:00+06:00", "received_at": "2026-12-10T22:15:00+06:00",
            "customer": _cust("C-1"), "account_id": "A-1", "amount": 1000, "rail": "INTERNAL",
            "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "A-2", "bank": "Byte", "name": "C2", "first_seen": None},
            "memo": "holdme",
        }
        r3 = (await client.post("/decide", json=tx3)).json()
        assert r3["decision"] == "APPROVE"
        assert r3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r3["matched_rules"] == ["R-HOLD"]  # Preserved!
        assert r3["balance_after"] == 5000
        assert NIGHTS["S-LED"].accounts["A-2"] == 6000  # Approved INTERNAL credited immediately!

        # seq 4: ANALYST_VERDICT LEGIT on seq 2 -> credits A-2 (+4000 -> 10000); repeating verdict does nothing
        v4 = {
            "session_id": "S-LED", "seq": 4, "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:20:00+06:00", "received_at": "2026-12-10T22:20:00+06:00",
            "ref_seq": 2, "verdict": "LEGIT",
        }
        assert (await client.post("/decide", json=v4)).json()["decision"] == "ACK"
        assert NIGHTS["S-LED"].accounts["A-2"] == 10000

        # seq 5: Insufficient funds on A-1 (has 5000, asks 7000) -> Step 3 DECLINE INSUFFICIENT_FUNDS, no facts!
        tx5 = {
            "session_id": "S-LED", "seq": 5, "type": "BILL_PAY",
            "ts": "2026-12-10T22:25:00+06:00", "received_at": "2026-12-10T22:25:00+06:00",
            "customer": _cust("C-1"), "account_id": "A-1", "amount": 7000, "biller_category": "ELEC",
        }
        r5 = (await client.post("/decide", json=tx5)).json()
        assert r5["decision"] == "DECLINE"
        assert r5["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert "facts" not in r5

        # seq 6: Freeze A-1, then seq 7 declines at Step 2, then seq 8 SALARY_CREDIT still credits A-1!
        tx6 = {
            "session_id": "S-LED", "seq": 6, "type": "MFS_CASHOUT",
            "ts": "2026-12-10T22:30:00+06:00", "received_at": "2026-12-10T22:30:00+06:00",
            "customer": _cust("C-1"), "account_id": "A-1", "amount": 1000, "agent_id": "AG-1", "geo": "Dhaka",
            "memo": "freezeme",
        }
        r6 = (await client.post("/decide", json=tx6)).json()
        assert r6["decision"] == "DECLINE"
        assert r6["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]

        tx7 = {
            "session_id": "S-LED", "seq": 7, "type": "BILL_PAY",
            "ts": "2026-12-10T22:31:00+06:00", "received_at": "2026-12-10T22:31:00+06:00",
            "customer": _cust("C-1"), "account_id": "A-1", "amount": 100, "biller_category": "ELEC",
        }
        r7 = (await client.post("/decide", json=tx7)).json()
        assert r7["reason_codes"] == ["ACCOUNT_FROZEN"]

        sal8 = {
            "session_id": "S-LED", "seq": 8, "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:32:00+06:00", "received_at": "2026-12-10T22:32:00+06:00",
            "customer": _cust("C-1"), "account_id": "A-1", "amount": 2500, "source": "ACME",
        }
        r8 = (await client.post("/decide", json=sal8)).json()
        assert r8["decision"] == "APPROVE"
        assert r8["balance_after"] == 7500

        # seq 9: TRANSFER from A-2 to X-BAD -> APPROVE; seq 10 FRAUD verdict on seq 9 sets confirmed_fraud=True
        tx9 = {
            "session_id": "S-LED", "seq": 9, "type": "TRANSFER",
            "ts": "2026-12-10T23:01:00+06:00", "received_at": "2026-12-10T23:01:00+06:00",
            "customer": _cust("C-2"), "account_id": "A-2", "amount": 500, "rail": "NPSB",
            "device_id": "D-2", "geo": "Dhaka",
            "counterparty": {"account_id": "X-BAD", "bank": "B", "name": "Bad", "first_seen": None},
        }
        assert (await client.post("/decide", json=tx9)).json()["decision"] == "APPROVE"

        v10 = {
            "session_id": "S-LED", "seq": 10, "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T23:02:00+06:00", "received_at": "2026-12-10T23:02:00+06:00",
            "ref_seq": 9, "verdict": "FRAUD",
        }
        assert (await client.post("/decide", json=v10)).json()["decision"] == "ACK"
        assert NIGHTS["S-LED"].accounts["A-2"] == 9500  # Was APPROVE not HOLD, so no money returned

        # seq 11: Next transfer to X-BAD triggers counterparty.confirmed_fraud == True!
        tx11 = {
            "session_id": "S-LED", "seq": 11, "type": "TRANSFER",
            "ts": "2026-12-10T23:05:00+06:00", "received_at": "2026-12-10T23:05:00+06:00",
            "customer": _cust("C-2"), "account_id": "A-2", "amount": 500, "rail": "NPSB",
            "device_id": "D-2", "geo": "Dhaka",
            "counterparty": {"account_id": "X-BAD", "bank": "B", "name": "Bad", "first_seen": None},
        }
        r11 = (await client.post("/decide", json=tx11)).json()
        assert r11["decision"] == "DECLINE"
        assert r11["facts"]["counterparty.confirmed_fraud"] is True


async def test_unlisted_extra_fields_ignored_on_events():
    """Unlisted fields on an event type (e.g. geo/device_id on BILL_PAY) must be ignored cleanly."""
    async def test_compiler(ruleset: dict):
        return [{
            "id": "R-GEO-DEV",
            "priority": 10,
            "enabled": True,
            "when": {
                "any": [
                    {"fact": "txn.geo_is_home", "op": "eq", "value": True},
                    {"fact": "f.dev_big_60m", "op": "gte", "value": 0},
                ]
            },
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": True,
        }]

    engine.set_compile_fn(test_compiler)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        start = {
            "session_id": "S-EXT", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "extra_top_level": "ignore-me",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [{"id": "R-GEO-DEV", "priority": 10, "enabled": True, "text": "x"}],
                },
            },
        }
        assert (await client.post("/decide", json=start)).status_code == 200

        # BILL_PAY does NOT list geo or device_id; inject them as unlisted fields
        bp = {
            "session_id": "S-EXT", "seq": 2, "type": "BILL_PAY",
            "ts": "2026-12-10T22:05:00+06:00", "received_at": "2026-12-10T22:05:00+06:00",
            "customer": _cust(""), "account_id": "A-1", "amount": 1000, "biller_category": "",
            "geo": "Dhaka", "device_id": "D-INJECTED",
        }
        r = await client.post("/decide", json=bp)
        assert r.status_code == 200
        body = r.json()
        assert body["decision"] == "APPROVE"
        assert body["facts"]["txn.geo_is_home"] is None
        assert body["facts"]["f.dev_big_60m"] is None
