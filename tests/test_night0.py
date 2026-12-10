"""End-to-end Night 0 (P-03) replay test against the FastAPI app."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app import NIGHTS, app
from compiler import RULE_CACHE, seed_rule_cache

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "night0.json"


@pytest.fixture(autouse=True)
def _reset():
    NIGHTS.clear()
    RULE_CACHE.clear()
    yield
    NIGHTS.clear()
    RULE_CACHE.clear()


def _seed_night0_asts() -> None:
    r_ato_02_when = {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    }
    r_ato_02_then = {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}

    r_ato_03_when = {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    }
    r_ato_03_then = {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}

    # Exact texts from Night_Watch_Night_0.json (seq 1 R-1 and seq 5 R-2)
    text_r1 = (
        "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have "
        "never paid before, and on top of both of those either the amount is 50000 Taka or more or the account "
        "has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and "
        "don't check any further rules."
    )
    text_r2_02 = (
        "Decline it as an account takeover and freeze the account when three things come together: the customer's "
        "latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid "
        "before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing "
        "payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once "
        "that matches, don't check any further rules."
    )
    text_r2_03 = (
        "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM "
        "was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the "
        "rest."
    )
    seed_rule_cache(text_r1, r_ato_02_when, r_ato_02_then, stop=True)
    seed_rule_cache(text_r2_02, r_ato_02_when, r_ato_02_then, stop=True)
    seed_rule_cache(text_r2_03, r_ato_03_when, r_ato_03_then, stop=False)


def _assert_matches(actual: dict, expected: dict) -> None:
    for key in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
        if key in expected:
            assert actual.get(key) == expected[key], f"Mismatch on {key}: {actual} vs {expected}"
        else:
            if key == "balance_after":
                assert actual.get("balance_after") is None
            elif key == "facts":
                assert "facts" not in actual or actual["facts"] == {}
    if "explanation" in expected:
        assert isinstance(actual.get("explanation"), str) and len(actual["explanation"]) > 0


async def test_night0_replay_offline():
    _seed_night0_asts()
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            if d["wave"] == "seq":
                resp = await client.post("/decide", json=d["event"])
                assert resp.status_code == d["status"]
                _assert_matches(resp.json(), d["body"])
                i += 1
            else:
                block_id = d.get("block")
                block = []
                while i < len(deliveries) and deliveries[i]["wave"] == d["wave"] and deliveries[i].get("block") == block_id:
                    block.append(deliveries[i])
                    i += 1

                async def send_staggered(idx: int, item: dict):
                    await asyncio.sleep(idx * 0.03)
                    r = await client.post("/decide", json=item["event"])
                    return r, item

                pairs = await asyncio.gather(*(send_staggered(idx, item) for idx, item in enumerate(block)))
                for r, item in pairs:
                    assert r.status_code == item["status"]
                    _assert_matches(r.json(), item["body"])
