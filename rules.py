"""Rule AST evaluator, strict operator semantics, live facts extraction, and rule combiner."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
import unicodedata

from features import BUILTIN_FACTS, FEATURE_SPECS

DECISION_SEVERITY: dict[str, int] = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
GRADABLE_FACT_NAMES: frozenset[str] = BUILTIN_FACTS | frozenset(FEATURE_SPECS.keys())


def _strict_eq(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact_val: Any, op: str, target: Any) -> bool:
    """Evaluate one leaf condition with strict JSON type semantics."""
    if op == "is_missing":
        return fact_val is None

    if fact_val is None:
        return False

    if op == "eq":
        return _strict_eq(fact_val, target)
    if op == "neq":
        if type(fact_val) is not type(target):
            return False
        return fact_val != target

    if op in ("gt", "gte", "lt", "lte"):
        if type(fact_val) is not int or type(target) is not int:
            return False
        if op == "gt":
            return fact_val > target
        if op == "gte":
            return fact_val >= target
        if op == "lt":
            return fact_val < target
        return fact_val <= target

    if op == "in":
        if type(target) is not list:
            return False
        return any(_strict_eq(fact_val, item) for item in target)

    if op == "not_in":
        if type(target) is not list:
            return False
        return not any(_strict_eq(fact_val, item) for item in target)

    if op == "contains_any":
        if type(fact_val) is not str or type(target) is not list:
            return False
        hay = _nfc_lower(fact_val)
        for item in target:
            if type(item) is str and _nfc_lower(item) in hay:
                return True
        return False

    return False


def eval_condition(cond: dict[str, Any], resolver: Callable[[str], Any]) -> bool:
    """Recursively evaluate condition AST (every condition is strictly bool)."""
    if "all" in cond:
        return all(eval_condition(c, resolver) for c in cond["all"])
    if "any" in cond:
        return any(eval_condition(c, resolver) for c in cond["any"])
    if "not" in cond:
        return not eval_condition(cond["not"], resolver)
    fact_name = cond["fact"]
    return eval_leaf(resolver(fact_name), cond["op"], cond.get("value"))


def _collect_facts(cond: dict[str, Any], seen: set[str], ordered: list[str]) -> None:
    if "all" in cond:
        for child in cond["all"]:
            _collect_facts(child, seen, ordered)
    elif "any" in cond:
        for child in cond["any"]:
            _collect_facts(child, seen, ordered)
    elif "not" in cond:
        _collect_facts(cond["not"], seen, ordered)
    else:
        fact = cond.get("fact")
        if type(fact) is str and fact in GRADABLE_FACT_NAMES and fact not in seen:
            seen.add(fact)
            ordered.append(fact)


def extract_live_rule_facts(compiled_rules: list[dict[str, Any]]) -> list[str]:
    """Return ordered list of gradable built-in & feature names used by enabled rules."""
    seen: set[str] = set()
    ordered: list[str] = []
    for rule in compiled_rules:
        if rule.get("enabled", True):
            _collect_facts(rule["when"], seen, ordered)
    return ordered


def sort_compiled_rules(compiled_rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter enabled rules and sort by (priority ASC, id ASC code-point order)."""
    enabled = [r for r in compiled_rules if r.get("enabled", True)]
    enabled.sort(key=lambda r: (r["priority"], r["id"]))
    return enabled


def combine_matched_outcomes(
    matched: list[dict[str, Any]], default_outcome: dict[str, str]
) -> tuple[str, list[str], bool]:
    """Combine outcomes from matched rules in evaluation order.

    Returns (decision, reason_codes, freeze_on_decline).
    """
    if not matched:
        return default_outcome["decision"], [default_outcome["reason"]], False

    best_decision = "APPROVE"
    best_sev = -1
    for rule in matched:
        dec = rule["then"]["decision"]
        sev = DECISION_SEVERITY[dec]
        if sev > best_sev:
            best_sev = sev
            best_decision = dec

    reasons: list[str] = []
    seen_reasons: set[str] = set()
    freeze_on_decline = False

    for rule in matched:
        then = rule["then"]
        if then["decision"] != best_decision:
            continue
        reason = then["reason"]
        if reason != "NONE" and reason not in seen_reasons:
            seen_reasons.add(reason)
            reasons.append(reason)
        if best_decision == "DECLINE" and then.get("freeze", False):
            freeze_on_decline = True

    if not reasons:
        reasons = ["NONE"]

    return best_decision, reasons, (best_decision == "DECLINE" and freeze_on_decline)


def evaluate_ruleset(
    sorted_rules: list[dict[str, Any]],
    default_outcome: dict[str, str],
    resolver: Callable[[str], Any],
) -> tuple[str, list[str], list[str], bool]:
    """Evaluate sorted enabled rules and return (decision, reason_codes, matched_ids, freeze)."""
    matched_rules: list[dict[str, Any]] = []
    for rule in sorted_rules:
        if eval_condition(rule["when"], resolver):
            matched_rules.append(rule)
            if rule.get("stop", False):
                break

    decision, reason_codes, freeze = combine_matched_outcomes(matched_rules, default_outcome)
    return decision, reason_codes, [r["id"] for r in matched_rules], freeze
