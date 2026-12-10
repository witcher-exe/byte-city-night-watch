"""7-step bank decision pipeline, ledger, holds, verdicts, freeze, and explanations."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from compiler import compile_ruleset
from features import compute_facts_dict, resolve_fact
from night import Night, parse_ts_epoch
from rules import evaluate_ruleset, extract_live_rule_facts, sort_compiled_rules
from validate import MONEY_IN_TYPES, MONEY_TYPES, sanitize_event

CompileFn = Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]] | None]]

_COMPILE_FN: CompileFn = compile_ruleset


def set_compile_fn(fn: CompileFn) -> None:
    """Bind the live English-to-AST ruleset compiler."""
    global _COMPILE_FN
    _COMPILE_FN = fn


def _ack_response() -> tuple[int, dict[str, Any]]:
    return 200, {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def _format_fact_val(v: Any) -> str:
    if v is None:
        return "null"
    if type(v) is bool:
        return "true" if v else "false"
    return str(v)


def _build_explanation(
    decision: str,
    matched_ids: list[str],
    reason_codes: list[str],
    facts: dict[str, Any] | None,
    source_tag: str | None = None,
) -> str:
    reasons_str = ", ".join(reason_codes)
    if source_tag:
        base = f"{decision} ({source_tag}: {reasons_str})"
    elif matched_ids:
        base = f"{decision} by {', '.join(matched_ids)} ({reasons_str})"
    else:
        base = f"{decision} by default ({reasons_str})"

    if facts:
        fact_parts = [f"{k}={_format_fact_val(v)}" for k, v in facts.items()]
        return f"{base}; facts: {', '.join(fact_parts)}."
    return f"{base}."


async def _handle_ruleset_compile(
    night: Night,
    rules_obj: dict[str, Any],
    is_start: bool,
    *,
    compile_deadline: float | None = None,
    meta_out: dict[str, Any] | None = None,
) -> bool:
    enabled_rules = [r for r in rules_obj.get("rules", []) if r.get("enabled", True)]
    if not enabled_rules:
        compiled: list[dict[str, Any]] = []
        if meta_out is not None:
            meta_out["path"] = "empty"
            meta_out["compile_ms"] = 0.0
    else:
        if _COMPILE_FN is compile_ruleset:
            compiled_res = await compile_ruleset(rules_obj, deadline_ts=compile_deadline, stats_out=meta_out)
        else:
            compiled_res = await _COMPILE_FN(rules_obj)
        if compiled_res is None:
            if is_start:
                night.ruleset_compiled = []
                night.live_rule_facts = []
            return False
        compiled = compiled_res

    sorted_rules = sort_compiled_rules(compiled)
    night.ruleset_compiled = sorted_rules
    default_obj = rules_obj.get("default") or {}
    night.ruleset_default = {
        "decision": default_obj.get("decision", "APPROVE"),
        "reason": default_obj.get("reason", "NONE"),
    }
    night.live_rule_facts = extract_live_rule_facts(sorted_rules)
    return True


def _apply_verdict(night: Night, event: dict[str, Any]) -> None:
    ref_seq: int = event["ref_seq"]
    verdict: str = event["verdict"]

    open_hold = night.holds.pop(ref_seq, None)
    if open_hold is not None:
        sender_acct, amount, internal_to = open_hold
        if verdict == "FRAUD":
            night.accounts[sender_acct] += amount
        elif verdict == "LEGIT":
            if internal_to is not None:
                night.accounts[internal_to] += amount

    if verdict == "FRAUD" and ref_seq in night.processed_transfers:
        night.fraud_payees.add(night.processed_transfers[ref_seq])


def _process_money_event(night: Night, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    ev_type: str = event["type"]
    acct: str = event["account_id"]
    amount: int = event["amount"]
    seq: int = event["seq"]

    # Step 1: Money coming in (credits even into frozen account)
    if ev_type in MONEY_IN_TYPES:
        night.accounts[acct] += amount
        bal_after = night.accounts[acct]
        return 200, {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": bal_after,
            "explanation": _build_explanation("APPROVE", [], ["NONE"], None, "money-in"),
        }

    # Step 2: Frozen account
    if acct in night.frozen:
        bal_after = night.accounts[acct]
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": bal_after,
            "explanation": _build_explanation("DECLINE", [], ["ACCOUNT_FROZEN"], None, "pipeline"),
        }

    # Step 3: Available funds
    if night.accounts[acct] < amount:
        bal_after = night.accounts[acct]
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": bal_after,
            "explanation": _build_explanation("DECLINE", [], ["INSUFFICIENT_FUNDS"], None, "pipeline"),
        }

    # Step 4: Rule engine
    facts = compute_facts_dict(night.live_rule_facts, event, night)
    resolver = lambda name: resolve_fact(name, event, night, facts)
    decision, reason_codes, matched_ids, freeze_flag = evaluate_ruleset(
        night.ruleset_compiled, night.ruleset_default, resolver
    )

    # Step 5: Hold capacity (Dhaka hour bucket of ts)
    if decision == "HOLD":
        hour_bucket = (event["ts"][:10], int(event["ts"][11:13]))
        used = night.hold_used.get(hour_bucket, 0)
        if used >= night.hold_capacity_per_hour:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
        else:
            night.hold_used[hour_bucket] = used + 1

    # Step 6: Freeze
    actions: list[dict[str, str]] = []
    if decision == "DECLINE" and freeze_flag:
        actions = [{"type": "FREEZE", "account_id": acct}]
        night.frozen.add(acct)

    # Step 7: Apply ledger effect
    cp_internal: str | None = None
    if ev_type == "TRANSFER" and event["rail"] == "INTERNAL":
        cp_internal = event["counterparty"]["account_id"]

    if decision == "APPROVE":
        night.accounts[acct] -= amount
        if cp_internal is not None:
            night.accounts[cp_internal] += amount
    elif decision == "HOLD":
        night.accounts[acct] -= amount
        night.holds[seq] = (acct, amount, cp_internal)

    bal_after = night.accounts[acct]
    return 200, {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_ids,
        "actions": actions,
        "balance_after": bal_after,
        "facts": facts,
        "explanation": _build_explanation(decision, matched_ids, reason_codes, facts),
    }


async def process_event(
    night: Night,
    event: dict[str, Any],
    *,
    compile_deadline: float | None = None,
    meta_out: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Process a single validated event strictly in seq order."""
    event = sanitize_event(event)
    event["_epoch"] = parse_ts_epoch(event["ts"])
    ev_type: str = event["type"]

    if ev_type == "SESSION_START":
        ok = await _handle_ruleset_compile(
            night, event["config"]["rules"], is_start=True, compile_deadline=compile_deadline, meta_out=meta_out
        )
        night.history.append(event)
        if not ok:
            return 422, {"error": "COMPILATION_FAILED"}
        return _ack_response()

    if ev_type == "RULES_UPDATE":
        ok = await _handle_ruleset_compile(
            night, event["rules"], is_start=False, compile_deadline=compile_deadline, meta_out=meta_out
        )
        night.history.append(event)
        if not ok:
            return 422, {"error": "COMPILATION_FAILED"}
        return _ack_response()

    if ev_type in MONEY_TYPES:
        status, body = _process_money_event(night, event)
        if ev_type == "TRANSFER":
            night.processed_transfers[event["seq"]] = event["counterparty"]["account_id"]
        night.history.append(event)
        return status, body

    if ev_type == "BENEFICIARY_ADD":
        night.bene_adds[(event["customer"]["id"], event["beneficiary"]["account_id"])] = event["_epoch"]
        night.history.append(event)
        return _ack_response()

    if ev_type == "ANALYST_VERDICT":
        _apply_verdict(night, event)
        night.history.append(event)
        return _ack_response()

    # LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, SESSION_END
    night.history.append(event)
    return _ack_response()


process_event.__accepts_meta__ = True  # type: ignore[attr-defined]
