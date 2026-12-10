"""Offline unit tests for compiler AST normalization, alias fixups, and missing-key fallback."""

import time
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
    monkeypatch.setenv("DISABLE_LOCAL_PARSER", "1")
    # Force cooldown on gemini-3.6-flash so no external call runs -> triggers deterministic fallback
    fp = compiler._key_fp("dummy-key")
    compiler._COOLDOWN_UNTIL[("gemini", fp, "gemini-3.6-flash")] = 10**12
    stats: dict = {}
    out = await compiler.compile_ruleset(
        {
            "version": "R-FB",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{
                "id": "R-FB-1",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 50000 Taka or more, decline it as an account takeover, and don't check any further rules.",
            }],
        },
        stats_out=stats,
    )
    compiler._COOLDOWN_UNTIL.clear()
    assert out is not None and len(out) == 1
    assert stats["path"] == "fallback"
    assert out[0]["when"] == {"fact": "event.amount", "op": "gte", "value": 50000}
    assert out[0]["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False}
    assert out[0]["stop"] is True


async def test_local_first_path_and_shared_deadline(monkeypatch):
    compiler.RULE_CACHE.clear()
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    # 1. Clean rule resolves via strict local parser even with zero API keys
    stats_local: dict = {}
    out_local = await compiler.compile_ruleset(
        {
            "version": "R-LOC",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{
                "id": "R-LOC-1",
                "priority": 10,
                "enabled": True,
                "text": 'If the kind of bill is equal to "ELECTRICITY", then hold it for the analysts as mule activity and keep checking the rest.',
            }],
        },
        stats_out=stats_local,
    )
    assert out_local is not None and stats_local["path"] == "local"
    assert out_local[0]["when"] == {"fact": "event.biller_category", "op": "eq", "value": "ELECTRICITY"}

    # 2. Repeat compiles hit cache
    stats_cache: dict = {}
    await compiler.compile_ruleset(
        {
            "version": "R-LOC",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{
                "id": "R-LOC-1",
                "priority": 10,
                "enabled": True,
                "text": 'If the kind of bill is equal to "ELECTRICITY", then hold it for the analysts as mule activity and keep checking the rest.',
            }],
        },
        stats_out=stats_cache,
    )
    assert stats_cache["path"] == "cache"

    # 3. Unknown rule cannot resolve strictly locally, and respects tight shared deadline immediately
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    monkeypatch.setenv("DISABLE_FALLBACK_PARSER", "1")
    t0 = time.monotonic()
    out_tight = await compiler.compile_ruleset(
        {
            "version": "R-TIGHT",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{
                "id": "R-T-1",
                "priority": 10,
                "enabled": True,
                "text": "If the customer's risk score is more than 80, decline it as an account takeover and don't check any further rules.",
            }],
        },
        deadline_ts=time.monotonic() + 0.05,
    )
    assert out_tight is None
    assert (time.monotonic() - t0) < 0.5
