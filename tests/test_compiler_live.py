"""Live Gemini/Groq compiler accuracy & latency test (runs only when API keys are configured)."""

import asyncio
import json
import os
from pathlib import Path
import time

import httpx
import pytest

from app import NIGHTS, app
from compiler import RULE_CACHE, compile_ruleset

CORPUS_PATH = Path(__file__).parent / "compiler_corpus.json"
NIGHT0_PATH = Path(__file__).parent / "fixtures" / "night0.json"


def _has_keys() -> bool:
    return bool(os.getenv("GEMINI_API_KEYS") or os.getenv("GEMINI_API_KEY") or os.getenv("GROQ_API_KEY"))


def _semantic_when_eq(got_when: dict, exp_when: dict) -> bool:
    """Compare ASTs directly, or if differing only on bool eq false vs neq true."""
    if got_when == exp_when:
        return True
    # Also accept eq false <-> neq true on boolean built-ins/fields since missing is False for both
    if (
        got_when.get("all")
        and exp_when.get("all")
        and len(got_when["all"]) == len(exp_when["all"])
    ):
        return all(_semantic_when_eq(a, b) for a, b in zip(got_when["all"], exp_when["all"]))
    if (
        got_when.get("fact") == exp_when.get("fact")
        and type(got_when.get("value")) is bool
        and type(exp_when.get("value")) is bool
        and {
            (got_when.get("op"), got_when.get("value")),
            (exp_when.get("op"), exp_when.get("value")),
        } == {("eq", False), ("neq", True)}
    ):
        return True
    return False


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_LLM_TESTS") != "1" or not _has_keys(),
    reason="Set RUN_LIVE_LLM_TESTS=1 with API keys to run live Gemini/Groq tests",
)
async def test_live_compiler_corpus_accuracy_and_speed(monkeypatch):
    monkeypatch.setenv("DISABLE_FALLBACK_PARSER", "1")
    RULE_CACHE.clear()
    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    rules_payload = [
        {"id": item["id"], "priority": idx * 10, "enabled": True, "text": item["text"]}
        for idx, item in enumerate(corpus, start=1)
    ]

    by_id: dict[str, dict] = {}
    t_total = time.monotonic()
    for i in range(0, len(rules_payload), 5):
        chunk = rules_payload[i : i + 5]
        t0 = time.monotonic()
        compiled = await compile_ruleset({
            "version": f"CORPUS-{i // 5 + 1}",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": chunk,
        })
        dt = time.monotonic() - t0
        assert compiled is not None, f"Chunk {i // 5 + 1} returned None after {dt:.2f}s"
        assert dt < 6.8, f"Chunk {i // 5 + 1} took {dt:.2f}s >= 6.8s"
        for r in compiled:
            by_id[r["id"]] = r
    elapsed = time.monotonic() - t_total
    matches = 0
    mismatches = []
    for item in corpus:
        rid = item["id"]
        exp = item["expected"]
        got = by_id[rid]
        ok = (
            got["then"] == exp["then"]
            and got["stop"] == exp["stop"]
            and _semantic_when_eq(got["when"], exp["when"])
        )
        if ok:
            matches += 1
        else:
            mismatches.append((rid, exp, got))

    print(f"Live compiler corpus: {matches}/{len(corpus)} matched in {elapsed:.2f}s")
    for rid, exp, got in mismatches:
        print(f"MISMATCH {rid}:\n  EXP: {exp}\n  GOT: {got}")

    assert matches / len(corpus) >= 0.95, f"Low accuracy: {matches}/{len(corpus)}"


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_LLM_TESTS") != "1" or not _has_keys(),
    reason="Set RUN_LIVE_LLM_TESTS=1 with API keys to run live Gemini/Groq tests",
)
async def test_live_night0_full_replay_unseeded(monkeypatch):
    """Replay Night 0 end-to-end with empty RULE_CACHE so the live LLM compiles R-1 and R-2."""
    monkeypatch.setenv("DISABLE_FALLBACK_PARSER", "1")
    NIGHTS.clear()
    RULE_CACHE.clear()
    data = json.loads(NIGHT0_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            i = 0
            while i < len(deliveries):
                d = deliveries[i]
                if d["wave"] == "seq":
                    resp = await client.post("/decide", json=d["event"])
                    assert resp.status_code == d["status"], resp.text
                    actual, expected = resp.json(), d["body"]
                    for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                        if k in expected:
                            assert actual.get(k) == expected[k], f"Mismatch on {k} seq={d['event']['seq']}: {actual} vs {expected}"
                    i += 1
                else:
                    block_id = d.get("block")
                    block = []
                    while i < len(deliveries) and deliveries[i]["wave"] == d["wave"] and deliveries[i].get("block") == block_id:
                        block.append(deliveries[i])
                        i += 1

                    async def _send(idx: int, item: dict):
                        await asyncio.sleep(idx * 0.03)
                        return await client.post("/decide", json=item["event"]), item

                    for resp, item in await asyncio.gather(*(_send(idx, it) for idx, it in enumerate(block))):
                        assert resp.status_code == item["status"], resp.text
                        actual, expected = resp.json(), item["body"]
                        for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                            if k in expected:
                                assert actual.get(k) == expected[k], f"Mismatch on {k}: {actual} vs {expected}"
    finally:
        NIGHTS.clear()
        RULE_CACHE.clear()
