"""Tests for all 49 features, 8 built-in facts, and RL §1.6 window/key rules."""

from features import BUILTIN_FACTS, FEATURE_SPECS, compute_builtin_fact, compute_feature
from night import Night, parse_ts_epoch


def _make_night() -> Night:
    return Night(
        session_id="S-FEAT",
        config={
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 50000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
            ],
            "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    )


def _cust(cid: str = "C-1", home: str = "Dhaka", avg: int = 20000) -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": avg,
        "home_geo": home,
    }


def test_registry_completeness():
    assert len(FEATURE_SPECS) == 49
    assert len(BUILTIN_FACTS) == 8


def test_inclusive_window_and_rounding_down_and_null_keys():
    night = _make_night()

    # Exact 10m = 600s boundary test + declined event still counts in history
    e1 = {
        "type": "TRANSFER",
        "ts": "2026-12-10T22:00:00+06:00",
        "_epoch": parse_ts_epoch("2026-12-10T22:00:00+06:00"),
        "account_id": "A-1",
        "amount": 5000,
        "device_id": "D-1",
        "customer": _cust(),
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
    }
    e2 = {
        "type": "MFS_CASHOUT",
        "ts": "2026-12-10T22:00:01+06:00",
        "_epoch": parse_ts_epoch("2026-12-10T22:00:01+06:00"),
        "account_id": "A-1",
        "amount": 3000,
        "agent_id": "AG-1",
        "geo": "Dhaka",
        "customer": _cust(),
        "memo": "cashout memo",
    }
    e_sim = {
        "type": "SIM_SWAP",
        "ts": "2026-12-10T22:08:01+06:00",
        "_epoch": parse_ts_epoch("2026-12-10T22:08:01+06:00"),
        "customer": _cust(),
    }
    night.history.extend([e1, e2, e_sim])

    # Current event at 22:10:01 -> 22:00:00 is 601s ago (outside 10m), 22:00:01 is 600s ago (inside 10m!)
    curr_mfs = {
        "type": "MFS_CASHOUT",
        "ts": "2026-12-10T22:10:01+06:00",
        "_epoch": parse_ts_epoch("2026-12-10T22:10:01+06:00"),
        "account_id": "A-1",
        "amount": 2000,
        "agent_id": "AG-2",
        "geo": "Chattogram",
        "customer": _cust(),
    }
    assert compute_feature("f.out_count_10m", curr_mfs, night) == 1
    assert compute_feature("f.agents_90m", curr_mfs, night) == 2  # includes current AG-2 + past AG-1!
    assert compute_feature("f.mins_since_sim_swap", curr_mfs, night) == 2  # exactly 120s -> 2 min
    # MFS_CASHOUT has NO device_id -> dev_* features MUST be None, NOT 0! (RL §1.6.3)
    assert compute_feature("f.dev_big_60m", curr_mfs, night) is None
    assert compute_feature("f.card_30m", curr_mfs, night) is None

    # Built-ins on curr_mfs
    assert compute_builtin_fact("txn.hour", curr_mfs, night) == 22
    assert compute_builtin_fact("txn.geo_is_home", curr_mfs, night) is False
    assert compute_builtin_fact("txn.amount_pct_of_monthly_avg", curr_mfs, night) == 10
    assert compute_builtin_fact("counterparty.is_new", curr_mfs, night) is None

    # Latest memo without falling back: append transfer with NO memo, then check f.last_memo
    e_nomemo = {
        "type": "TRANSFER",
        "ts": "2026-12-10T22:09:00+06:00",
        "_epoch": parse_ts_epoch("2026-12-10T22:09:00+06:00"),
        "account_id": "A-1",
        "amount": 100,
        "customer": _cust(),
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
    }
    night.history.append(e_nomemo)
    # f.last_out_memo: latest in {TRANSFER, MFS_CASHOUT} was e_nomemo (22:09:00) which has NO memo -> None!
    assert compute_feature("f.last_out_memo", curr_mfs, night) is None


def test_include_current_features_and_first_seen_days():
    night = _make_night()
    night.bene_adds[("C-1", "X-771")] = parse_ts_epoch("2026-12-10T22:00:30+06:00")
    night.fraud_payees.add("X-771")

    tx1 = {
        "type": "TRANSFER",
        "ts": "2026-12-10T22:02:00+06:00",
        "_epoch": parse_ts_epoch("2026-12-10T22:02:00+06:00"),
        "account_id": "A-1",
        "amount": 1000,
        "customer": _cust(),
        "counterparty": {"account_id": "X-771", "bank": "B", "name": "N", "first_seen": "2026-12-01"},
    }
    night.history.append(tx1)

    tx2 = {
        "type": "TRANSFER",
        "ts": "2026-12-10T22:05:10+06:00",
        "_epoch": parse_ts_epoch("2026-12-10T22:05:10+06:00"),
        "account_id": "A-2",
        "amount": 2000,
        "customer": _cust(cid="C-1"),
        "counterparty": {"account_id": "X-771", "bank": "B", "name": "N", "first_seen": "2026-12-01"},
    }
    # payers_60m excludes current -> 1 (A-1); senders_to_cp_60m includes current -> 2 (A-1, A-2)
    assert compute_feature("f.payers_60m", tx2, night) == 1
    assert compute_feature("f.senders_to_cp_60m", tx2, night) == 2
    assert compute_feature("f.cp_senders_30m", tx2, night) == 2
    assert compute_feature("f.senders_15m", tx2, night) == 2
    assert compute_builtin_fact("counterparty.first_seen_days", tx2, night) == 9
    assert compute_builtin_fact("counterparty.confirmed_fraud", tx2, night) is True
    assert compute_builtin_fact("counterparty.mins_since_beneficiary_add", tx2, night) == 4  # 280s // 60 == 4

    # out_sum_30m_inc vs out_sum_30m for A-2 (no earlier out for A-2)
    assert compute_feature("f.out_sum_30m", tx2, night) == 0
    assert compute_feature("f.out_sum_30m_inc", tx2, night) == 2000
