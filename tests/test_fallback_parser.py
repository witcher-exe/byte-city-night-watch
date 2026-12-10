"""Tests for deterministic last-resort RL §1.7 fallback parser."""

import json
from pathlib import Path

from fallback_parser import compile_rule_fallback
from tests.test_compiler_live import _semantic_when_eq

CORPUS_PATH = Path(__file__).parent / "compiler_corpus.json"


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
