"""Offline unit tests for compiler AST normalization, alias fixups, and missing-key fallback."""

import compiler
from compiler import RULE_CACHE, validate_compiled_rules_response


def test_alias_fixups_and_normalization():
    raw_llm = {
        "rules": [
            {
                "id": "R-1",
                "when": {
                    "all": [
                        {"fact": "f.failed_logins_25m", "op": "gte", "value": 2.0},
                        {"fact": "f.out_count_60m", "op": "gt", "value": 3},
                        {"fact": "f.card_count_15m", "op": "eq", "value": 1},
                        {"fact": "f.card_cnt_10m", "op": "lt", "value": 5},
                    ]
                },
                "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": False,
            }
        ]
    }
    res = validate_compiled_rules_response(raw_llm, [{"id": "R-1"}])
    r = res["R-1"]
    assert r["then"]["freeze"] is False  # forced False for HOLD
    facts = [c["fact"] for c in r["when"]["all"]]
    assert facts == ["f.failed_25m", "f.out_cnt_60m", "f.card_txn_15m", "f.card_count_10m"]
    assert type(r["when"]["all"][0]["value"]) is int  # 2.0 normalized to 2


async def test_no_api_key_returns_none_gracefully(monkeypatch):
    RULE_CACHE.clear()
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    out = await compiler.compile_ruleset({
        "version": "R-X",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": "Decline always."}],
    })
    assert out is None


async def test_cooldown_circuit_breaker_and_deterministic_fallback(monkeypatch):
    compiler.RULE_CACHE.clear()
    compiler._COOLDOWN_UNTIL.clear()
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.6-flash")
    # Force cooldown on gemini-3.6-flash so no external call runs -> triggers deterministic fallback
    fp = compiler._key_fp("dummy-key")
    compiler._COOLDOWN_UNTIL[("gemini", fp, "gemini-3.6-flash")] = 10**12
    out = await compiler.compile_ruleset({
        "version": "R-FB",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{
            "id": "R-FB-1",
            "priority": 10,
            "enabled": True,
            "text": "If the amount is 50000 Taka or more, decline it as an account takeover, and don't check any further rules.",
        }],
    })
    compiler._COOLDOWN_UNTIL.clear()
    assert out is not None and len(out) == 1
    assert out[0]["when"] == {"fact": "event.amount", "op": "gte", "value": 50000}
    assert out[0]["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False}
    assert out[0]["stop"] is True
