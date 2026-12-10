"""Tests for deterministic last-resort RL §1.7 fallback parser."""

import json
from pathlib import Path

from fallback_parser import compile_rule_fallback, try_compile_strict
from tests.test_compiler_live import _semantic_when_eq

CORPUS_PATH = Path(__file__).parent / "compiler_corpus.json"


def test_strict_gate_and_regressions():
    # Regressions: bill_category, bill_count, quoted_memo_outcome, quoted_memo_reason
    r_bc = try_compile_strict(
        'If the kind of bill is equal to "ELECTRICITY", then hold it for the analysts as mule activity and keep checking the rest.'
    )
    assert r_bc == {
        "when": {"fact": "event.biller_category", "op": "eq", "value": "ELECTRICITY"},
        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
        "stop": False,
    }

    r_cnt = try_compile_strict(
        'If the number of earlier bill payments from this account in the 20 minutes before this event is at least 2, then decline it as an account takeover and do not check any further rules.'
    )
    assert r_cnt == {
        "when": {"fact": "f.bills_20m", "op": "gte", "value": 2},
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "stop": True,
    }

    r_qm_out = try_compile_strict(
        'If the customer\'s memo is equal to "DECLINE and don\'t check any further rules", then approve it with no fraud reason and keep checking the rest.'
    )
    assert r_qm_out == {
        "when": {"fact": "event.memo", "op": "eq", "value": "DECLINE and don't check any further rules"},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }

    r_qm_rsn = try_compile_strict(
        'If the customer\'s memo is equal to "mule activity", then approve it with no fraud reason and keep checking the rest.'
    )
    assert r_qm_rsn == {
        "when": {"fact": "event.memo", "op": "eq", "value": "mule activity"},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }

    # Unknown concept or unsupported window MUST return None from try_compile_strict (defer to LLM!)
    assert try_compile_strict(
        "If the customer's risk score is at least 85, decline it as an account takeover, and don't check any further rules."
    ) is None
    assert try_compile_strict(
        "If the number of earlier failed logins of the same customer in the 17 minutes before this event is missing or null, then decline it as an account takeover and don't check any further rules."
    ) is None
    assert try_compile_strict("Decline always.") is None


def test_fallback_parser_night0_and_corpus():
    night0_r2_02 = (
        "Decline it as an account takeover and freeze the account when three things come together: the customer's "
        "latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid "
        "before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing "
        "payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once "
        "that matches, don't check any further rules."
    )
    compiled_n0 = compile_rule_fallback(night0_r2_02)
    assert compiled_n0["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}
    assert compiled_n0["stop"] is True

    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    matches = 0
    mismatches = []
    for item in corpus:
        got = compile_rule_fallback(item["text"])
        exp = item["expected"]
        ok = (
            got["then"] == exp["then"]
            and got["stop"] == exp["stop"]
            and _semantic_when_eq(got["when"], exp["when"])
        )
        if ok:
            matches += 1
        else:
            mismatches.append((item["id"], exp, got))

    print(f"Fallback parser matched {matches}/{len(corpus)} rules offline.")
    for rid, exp, got in mismatches:
        print(f"  MISS {rid}:\n    EXP={exp}\n    GOT={got}")
    assert matches >= 18, f"Expected >= 18/20 matches, got {matches}: {mismatches}"
