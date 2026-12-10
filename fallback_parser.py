"""Deterministic last-resort parser for Night Watch Rule Language (§1.7 conventions)."""

from __future__ import annotations

import re
from typing import Any

_REASON_PHRASES: list[tuple[str, str]] = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]

_ENUM_WORD_MAP: dict[str, tuple[str, str]] = {
    "npsb": ("event.rail", "NPSB"),
    "beftn": ("event.rail", "BEFTN"),
    "rtgs": ("event.rail", "RTGS"),
    "internal": ("event.rail", "INTERNAL"),
    "elderly": ("event.customer.segment", "ELDERLY"),
    "student": ("event.customer.segment", "STUDENT"),
    "salaried": ("event.customer.segment", "SALARIED"),
    "business": ("event.customer.segment", "BUSINESS"),
    "expat family": ("event.customer.segment", "EXPAT_FAMILY"),
    "expat_family": ("event.customer.segment", "EXPAT_FAMILY"),
    "general": ("event.customer.segment", "GENERAL"),
    "online": ("event.entry_mode", "ONLINE"),
    "point of sale": ("event.entry_mode", "POS"),
    "pos": ("event.entry_mode", "POS"),
    "fraud": ("event.verdict", "FRAUD"),
    "legit": ("event.verdict", "LEGIT"),
}

_AGE_BAND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\baged?\s+60\s+or\s+more\b|\b60\+\b", re.I), "60+"),
    (re.compile(r"\b46\s*[-–to]+\s*59\b", re.I), "46-59"),
    (re.compile(r"\b36\s*[-–to]+\s*45\b", re.I), "36-45"),
    (re.compile(r"\b26\s*[-–to]+\s*35\b", re.I), "26-35"),
    (re.compile(r"\b18\s*[-–to]+\s*25\b", re.I), "18-25"),
]


def parse_outcome_checked(text: str) -> tuple[dict[str, Any], bool, bool]:
    """Extract {decision, reason, freeze}, stop flag, and confidence from §1.7 text.

    Masks double-quoted string literals before inspecting outcome words so data
    inside quotes (e.g. memo="DECLINE and don't check any further rules") is ignored.
    """
    unquoted = re.sub(r'"[^"]*"', '""', text)
    low = unquoted.lower()

    decision = "HOLD"
    dec_found = False
    best_pos = 10**9
    for word, code in (("decline it", "DECLINE"), ("hold it", "HOLD"), ("approve it", "APPROVE")):
        idx = low.find(word)
        if idx != -1 and idx < best_pos:
            best_pos = idx
            decision = code
            dec_found = True
    if not dec_found:
        for pat, code in ((r"\bdecline\b", "DECLINE"), (r"\bhold\b", "HOLD"), (r"\bapprove\b", "APPROVE")):
            m = re.search(pat, low)
            if m and m.start() < best_pos:
                best_pos = m.start()
                decision = code
                dec_found = True

    reason = "NONE"
    for phrase, code in _REASON_PHRASES:
        if phrase in low:
            reason = code
            break

    freeze = decision == "DECLINE" and ("freeze the account" in low)
    stop_true = ("don't check any further rules" in low) or ("don’t check any further rules" in low) or ("do not check any further rules" in low)
    stop_false = "keep checking the rest" in low
    stop = bool(stop_true and not stop_false)
    confident = dec_found and (stop_true or stop_false)
    return {"decision": decision, "reason": reason, "freeze": freeze}, stop, confident


def parse_outcome(text: str) -> tuple[dict[str, Any], bool]:
    """Extract {decision, reason, freeze} and stop flag from §1.7 English rule text."""
    then, stop, _ = parse_outcome_checked(text)
    return then, stop


def _extract_condition_text(text: str) -> str:
    """Isolate the condition portion of an outcome-first or outcome-last rule."""
    # Protect double quotes before splitting
    quoted: list[str] = []

    def _hide(m: re.Match[str]) -> str:
        idx = len(quoted)
        quoted.append(m.group(0))
        return f"__Q{idx}__"

    masked = re.sub(r'"[^"]*"', _hide, text)

    # Pattern 1: "If/When <cond>, then <outcome>." or "When <cond>, <decision> it ..."
    m_then = re.search(
        r",\s*(?:then\s+)?(?:decline|hold|approve)\s+it\b", masked, flags=re.I
    )
    if m_then:
        cond_part = masked[: m_then.start()].strip()
        cond_part = re.sub(r"^(?:if|when)\s+", "", cond_part, flags=re.I).strip()
    else:
        # Pattern 2: "<outcome> when/if <cond>. Once that matches..."
        m_when = re.search(
            r"\b(?:when|if)\s+(?:(?:\w+\s+)?things\s+come\s+together:\s*)?(.+?)(?:(?:[.,]\s*(?:and\s+)?(?:once\s+that|don't\s+check|do\s+not\s+check|keep\s+checking))|$)",
            masked,
            flags=re.I,
        )
        if m_when:
            cond_part = m_when.group(1).strip()
        else:
            cond_part = masked
    cond_part = re.sub(
        r"(?:,\s*and\s+|\.\s*)(?:once\s+that\s+matches,\s*)?(?:keep\s+checking\s+the\s+rest|don't\s+check\s+any\s+further\s+rules|do\s+not\s+check\s+any\s+further\s+rules)\.?$",
        "",
        cond_part,
        flags=re.I,
    ).strip()

    # Clean leading wrapper like "three things come together:"
    cond_part = re.sub(
        r"^(?:two|three|four|five|all)\s+(?:things|conditions)\s+(?:come\s+together|are\s+met)\s*:\s*",
        "",
        cond_part,
        flags=re.I,
    )
    # Restore quotes
    for idx, q in enumerate(quoted):
        cond_part = cond_part.replace(f"__Q{idx}__", q)
    return cond_part.strip().rstrip(".")


def _mask_quotes(s: str) -> tuple[str, list[str]]:
    quoted: list[str] = []

    def _hide(m: re.Match[str]) -> str:
        idx = len(quoted)
        quoted.append(m.group(1))
        return f"__Q{idx}__"

    masked = re.sub(r'"([^"]*)"', _hide, s)
    return masked, quoted


def _unmask_quotes(s: str, quoted: list[str]) -> str:
    for idx, q in enumerate(quoted):
        s = s.replace(f"__Q{idx}__", f'"{q}"')
    return s


def _split_top_level_and_or(s: str, quoted: list[str]) -> tuple[str, list[str]]:
    """Split a masked string on top-level conjunctions, respecting either/both/lists."""
    low = s.lower().strip()

    # Handle explicit "either X or Y" when "either" opens the segment
    if low.startswith("either "):
        inner = s[len("either ") :].strip()
        parts = _split_balanced_sep(inner, " or ")
        if len(parts) >= 2:
            return "any", [_unmask_quotes(p, quoted) for p in parts]

    # Handle explicit "both X and Y" when "both" opens the segment
    if low.startswith("both "):
        inner = s[len("both ") :].strip()
        parts = _split_balanced_sep(inner, " and ")
        if len(parts) >= 2:
            return "all", [_unmask_quotes(p, quoted) for p in parts]

    # Split top-level "and" separators
    # Note: do not split inside "both ... and ..." or "either ... or ..." or "transfers, MFS cash-outs, card payments or bill payments"
    parts = _split_balanced_sep(s, ", and on top of both of those ")
    if len(parts) == 1:
        parts = _split_balanced_sep(s, " and on top of both of those ")
    if len(parts) > 1:
        out = []
        for p in parts:
            out.extend(_split_balanced_sep(p, ", and "))
        return "all", [_unmask_quotes(x, quoted) for x in out]

    parts = _split_balanced_sep(s, ", and ")
    if len(parts) == 1:
        parts = _split_balanced_sep(s, " and ")
    if len(parts) > 1:
        return "all", [_unmask_quotes(x, quoted) for x in parts]

    # Also check comma-separated clauses like "A, B, and C"
    if ", " in s and "contains any of these" not in low and "is one of" not in low and "is none of" not in low:
        parts = _split_balanced_sep(s, ", ")
        # Filter accidental parenthetical lists
        if len(parts) > 1 and all(len(p.split()) >= 3 for p in parts):
            return "all", [_unmask_quotes(x, quoted) for x in parts]

    return "leaf", [_unmask_quotes(s, quoted)]


def _split_balanced_sep(s: str, sep: str) -> list[str]:
    """Split s by sep only when depth of parens, 'both', 'either' and list phrases is 0."""
    out: list[str] = []
    cur: list[str] = []
    paren = 0
    both_depth = 0
    either_depth = 0
    low = s.lower()
    i = 0
    n = len(s)
    sep_low = sep.lower()
    sep_len = len(sep)

    while i < n:
        ch = s[i]
        if ch == "(":
            paren += 1
            cur.append(ch)
            i += 1
            continue
        if ch == ")":
            paren = max(0, paren - 1)
            cur.append(ch)
            i += 1
            continue

        if paren == 0:
            if low.startswith("both ", i) and (i == 0 or not low[i - 1].isalnum()):
                both_depth += 1
            elif low.startswith("either ", i) and (i == 0 or not low[i - 1].isalnum()):
                either_depth += 1

            # Balance "either ... or" or "both ... and"
            if both_depth > 0 and sep_low.strip() != "and" and low.startswith(" and ", i):
                both_depth -= 1
            if either_depth > 0 and sep_low.strip() != "or" and low.startswith(" or ", i):
                either_depth -= 1

            # Check separator match only at depth 0 (except matching inner "both ... and" / "either ... or" when split on them)
            if both_depth == 0 and either_depth == 0 and low.startswith(sep_low, i):
                # Do not split inside "contains any of these...: X, Y" or "is none of these: X, Y" or "X or more" / "X or less"
                tail_low = low[i : i + 16]
                if sep_low == " or " and (tail_low.startswith(" or more") or tail_low.startswith(" or less") or tail_low.startswith(" or null")):
                    cur.append(ch)
                    i += 1
                    continue
                if sep_low == " or " and ("bill payments" in low[max(0, i - 20) : i]):
                    cur.append(ch)
                    i += 1
                    continue
                out.append("".join(cur).strip())
                cur = []
                i += sep_len
                continue

        cur.append(ch)
        i += 1

    tail = "".join(cur).strip()
    if tail:
        out.append(tail)
    return out


def _resolve_fact_name(clause_low: str) -> str:
    """Resolve English clause phrase cleanly to exact Night Watch keyword or __unknown__."""
    if "risk score" in clause_low or "fraud score" in clause_low:
        return "__unknown__"

    # Check outgoing payments windows
    if "outgoing payment" in clause_low or "outgoing payments" in clause_low:
        m_min = re.search(r"in the (\d+) minutes? before", clause_low)
        is_sum = ("sum" in clause_low or "total amount" in clause_low)
        is_inc = ("including this" in clause_low or "counts too" in clause_low)
        if m_min:
            w = int(m_min.group(1))
            if is_sum:
                if w == 30 and is_inc:
                    return "f.out_sum_30m_inc"
                if not is_inc and w in (15, 30, 60, 90):
                    return f"f.out_sum_{w}m"
                return "__unknown__"
            if w in (10, 15, 20, 25, 30):
                return f"f.out_count_{w}m"
            if w == 60:
                return "f.out_cnt_60m"
            return "__unknown__"
        if "latest" in clause_low or "minutes since" in clause_low:
            return "f.mins_since_out"

    if "sim" in clause_low and "swap" in clause_low:
        return "f.mins_since_sim_swap"

    if "failed" in clause_low and ("log in" in clause_low or "login" in clause_low):
        m_min = re.search(r"in the (\d+) minutes? before", clause_low)
        if "device" in clause_low:
            return "f.dev_fail_30m" if (m_min and int(m_min.group(1)) == 30) else "__unknown__"
        if m_min:
            w = int(m_min.group(1))
            if w == 25:
                return "f.failed_25m"
            if w in (20, 30, 45, 60):
                return f"f.failed_logins_{w}m"
            return "__unknown__"
        return "f.mins_since_fail"

    if ("payee" in clause_low or "counterparty" in clause_low):
        if "never paid before" in clause_low or "is new" in clause_low:
            return "counterparty.is_new"
        if "confirmed" in clause_low and "fraud" in clause_low:
            return "counterparty.confirmed_fraud"
        if "beneficiar" in clause_low:
            return "counterparty.mins_since_beneficiary_add"
        if "first paid" in clause_low or "first_seen" in clause_low:
            return "event.counterparty.first_seen" if "missing or null" in clause_low else "counterparty.first_seen_days"
        m_min = re.search(r"in the (\d+) minutes? before", clause_low)
        if "distinct" in clause_low or "different" in clause_low:
            inc = "including this" in clause_low or "current event counts" in clause_low or "also counts" in clause_low
            if m_min:
                w = int(m_min.group(1))
                if w == 15 and inc:
                    return "f.senders_15m"
                if w == 30 and inc:
                    return "f.cp_senders_30m"
                if w == 60:
                    return "f.senders_to_cp_60m" if inc else "f.payers_60m"
                return "__unknown__"

    if "card payment" in clause_low or "card payments" in clause_low or "same card" in clause_low:
        m_min = re.search(r"in the (\d+) minutes? before", clause_low)
        if m_min:
            w = int(m_min.group(1))
            if "largest" in clause_low or "max" in clause_low:
                if w == 120:
                    return "f.card_max_120m"
                if w == 30:
                    return "f.card_max_30m"
                return "__unknown__"
            if "100" in clause_low and w == 10:
                return "f.small_card_10m"
            if w == 5:
                return "f.card_cnt_5m"
            if w == 10:
                return "f.card_count_10m"
            if w == 15:
                return "f.card_txn_15m"
            if w == 30:
                return "f.card_30m"
            return "__unknown__"

    if "mfs" in clause_low or "cash-out" in clause_low:
        if "agent" in clause_low and ("distinct" in clause_low or "different" in clause_low):
            return "f.agents_90m"
        m_min = re.search(r"in the (\d+) minutes? before", clause_low)
        if m_min:
            w = int(m_min.group(1))
            if ("largest" in clause_low or "max" in clause_low) and w == 45:
                return "f.cash_max_45m"
            if w == 10 and "account" in clause_low:
                return "f.cashouts_10m"
            if w == 60 and "customer" in clause_low:
                return "f.cash_count_60m"
            return "__unknown__"

    if "bill payment" in clause_low or "bill payments" in clause_low:
        m_min = re.search(r"in the (\d+) minutes? before", clause_low)
        if m_min:
            return "f.bills_20m" if int(m_min.group(1)) == 20 else "__unknown__"
    if "kind of bill" in clause_low or "biller category" in clause_low or "biller_category" in clause_low:
        return "event.biller_category"

    if "home city" in clause_low or "home_geo" in clause_low or "usual city" in clause_low:
        if "event geo" in clause_low or "same place" in clause_low or "from home" in clause_low or "made in" in clause_low:
            return "txn.geo_is_home"
        return "event.customer.home_geo"
    if "place where this event was made" in clause_low or "event.geo" in clause_low:
        return "event.geo"
    if "merchant" in clause_low and "country" in clause_low:
        return "event.merchant.country"
    if "merchant" in clause_low and ("category" in clause_low or "sells" in clause_low):
        return "event.merchant.category"
    if "merchant" in clause_low:
        return "event.merchant.id"
    if "mfs agent" in clause_low:
        return "event.agent_id"
    if "card used" in clause_low:
        return "event.card_id"
    if "memo" in clause_low:
        if "latest" in clause_low:
            return "f.last_out_memo" if ("mfs" in clause_low or "cash-out" in clause_low) else "f.last_memo"
        return "event.memo"
    if "balance" in clause_low:
        return "account.balance"
    if "percentage" in clause_low or "monthly outgoing" in clause_low:
        if "average monthly outgoing" in clause_low and "percentage" not in clause_low:
            return "event.customer.avg_monthly_out"
        return "txn.amount_pct_of_monthly_avg"
    if "last active" in clause_low:
        return "event.customer.last_active_days"
    if "account age" in clause_low or "account was opened" in clause_low:
        return "event.customer.account_age_days"
    if "aged" in clause_low or "age band" in clause_low:
        return "event.customer.age_band"
    if "segment" in clause_low or "elderly customer" in clause_low:
        return "event.customer.segment"
    if "rtgs" in clause_low or "npsb" in clause_low or "beftn" in clause_low or "rail" in clause_low:
        return "event.rail"
    if "own account" in clause_low or "event.account_id" in clause_low:
        return "event.account_id"
    if "amount" in clause_low:
        return "event.amount"
    if "hour" in clause_low or "clock in dhaka" in clause_low:
        return "txn.hour"

    return "__unknown__"


def _parse_typed_literal(raw: str, quoted: list[str]) -> Any:
    s = raw.strip().rstrip(".")
    m_num = re.match(r"^the number (-?\d+)$", s, re.I)
    if m_num:
        return int(m_num.group(1))
    m_str = re.match(r"^the string __Q(\d+)__$", s, re.I)
    if m_str:
        return quoted[int(m_str.group(1))]
    m_q = re.match(r"^__Q(\d+)__$", s)
    if m_q:
        return quoted[int(m_q.group(1))]
    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    if s.lower() == "null":
        return None
    m_int = re.match(r"^(-?\d+)(?:\s*(?:taka|minutes?\s+ago|minutes?|days?\s+ago|days?))?$", s, re.I)
    if m_int:
        return int(m_int.group(1))
    return s


def _parse_leaf(clause: str) -> tuple[dict[str, Any], bool]:
    """Parse one leaf clause into (ast_node, matched_cleanly)."""
    masked, quoted = _mask_quotes(clause.strip())
    low = masked.lower()

    # Empty list phrases
    if "contains any of an empty list" in low:
        return {"fact": _resolve_fact_name(low), "op": "contains_any", "value": []}, True
    if "none of an empty list of values" in low:
        return {"fact": _resolve_fact_name(low), "op": "not_in", "value": []}, True
    if "one of an empty list of values" in low:
        return {"fact": _resolve_fact_name(low), "op": "in", "value": []}, True
    if "all of an empty list of conditions" in low:
        return {"all": []}, True
    if "any of an empty list of conditions" in low:
        return {"any": []}, True

    # contains_any
    m_ca = re.search(r"contains any of these,\s*ignoring case\s*:\s*(.+)$", masked, re.I)
    if m_ca:
        fact = _resolve_fact_name(low[: m_ca.start()])
        vals = [quoted[int(x)] for x in re.findall(r"__Q(\d+)__", m_ca.group(1))]
        return {"fact": fact, "op": "contains_any", "value": vals}, True

    # is missing or null
    m_miss = re.search(r"\bis missing or null\b", low)
    if m_miss:
        fact = _resolve_fact_name(low[: m_miss.start()])
        return {"fact": fact, "op": "is_missing", "value": None}, True

    # age_band special phrasing: "aged 60 or more"
    for pat, band in _AGE_BAND_PATTERNS:
        if pat.search(masked):
            return {"fact": "event.customer.age_band", "op": "eq", "value": band}, True

    # plain-word enum phrase without explicit op (e.g., "the customer is an elderly customer", "sent by RTGS")
    if not re.search(
        r"\b(is equal to|is one of|is none of|is not equal to|is something other than|more than|less than|or more|or less|at least|no more than|equals)\b",
        low,
    ):
        for word, (efact, eval_s) in _ENUM_WORD_MAP.items():
            if re.search(rf"\b{re.escape(word)}\b", low):
                return {"fact": efact, "op": "eq", "value": eval_s}, True

    # in / not_in
    m_list = re.search(r"\b(is one of these:?|is one of|is none of these:?|is none of)\s*(.+)$", masked, re.I)
    if m_list:
        op = "not_in" if "none" in m_list.group(1).lower() else "in"
        fact = _resolve_fact_name(low[: m_list.start()])
        raw_items = [x.strip() for x in m_list.group(2).split(",") if x.strip()]
        vals = [_parse_typed_literal(x, quoted) for x in raw_items]
        return {"fact": fact, "op": op, "value": vals}, True

    # neq ("is not equal to", "is something other than")
    m_neq = re.search(r"\b(is not equal to|is something other than)\s+(.+)$", masked, re.I)
    if m_neq:
        rhs = m_neq.group(2).strip()
        rhs_low = rhs.lower()
        lhs_low = low[: m_neq.start()]
        if ("home city" in rhs_low or "home_geo" in rhs_low) and ("geo" in lhs_low or "place" in lhs_low):
            return {"fact": "txn.geo_is_home", "op": "eq", "value": False}, True
        fact = _resolve_fact_name(lhs_low)
        return {"fact": fact, "op": "neq", "value": _parse_typed_literal(rhs, quoted)}, True

    # eq ("is equal to" | "equals")
    m_eq = re.search(r"\b(?:is equal to|equals)\s+(.+)$", masked, re.I)
    if m_eq:
        fact = _resolve_fact_name(low[: m_eq.start()])
        return {"fact": fact, "op": "eq", "value": _parse_typed_literal(m_eq.group(1), quoted)}, True

    # Numeric boundary operators
    _unit = r"(?:\s*(?:taka|minutes?\s+ago|minutes?|days?\s+ago|days?))?"
    m_gte_post = re.search(
        rf"((?:the string __Q\d+__|the number -?\d+|-?\d+){_unit})\s+or more\b", masked, re.I
    )
    if m_gte_post:
        fact = _resolve_fact_name(low[: m_gte_post.start()] + " " + low[m_gte_post.end() :])
        return {"fact": fact, "op": "gte", "value": _parse_typed_literal(m_gte_post.group(1), quoted)}, True

    m_lte_post = re.search(
        rf"((?:the string __Q\d+__|the number -?\d+|-?\d+){_unit})\s+or less\b", masked, re.I
    )
    if m_lte_post:
        fact = _resolve_fact_name(low[: m_lte_post.start()] + " " + low[m_lte_post.end() :])
        return {"fact": fact, "op": "lte", "value": _parse_typed_literal(m_lte_post.group(1), quoted)}, True

    for pat, op in (
        (r"\bat least\s+((?:the string __Q\d+__|the number -?\d+|-?\d+))", "gte"),
        (r"\bno more than\s+((?:the string __Q\d+__|the number -?\d+|-?\d+))", "lte"),
        (r"\bmore than\s+((?:the string __Q\d+__|the number -?\d+|-?\d+))", "gt"),
        (r"\bless than\s+((?:the string __Q\d+__|the number -?\d+|-?\d+))", "lt"),
        (r"\b(exactly|is)\s+(the string __Q\d+__|the number -?\d+)", "eq"),
    ):
        m_op = re.search(pat, masked, re.I)
        if m_op:
            val_tok = m_op.group(m_op.lastindex or 1)
            fact = _resolve_fact_name(low[: m_op.start()] + " " + low[m_op.end() :])
            return {"fact": fact, "op": op, "value": _parse_typed_literal(val_tok, quoted)}, True

    m_bool = re.search(r"\bis\s+(true|false)\s*$", low)
    if m_bool:
        fact = _resolve_fact_name(low[: m_bool.start()])
        return {"fact": fact, "op": "eq", "value": (m_bool.group(1) == "true")}, True

    # Default boolean check (only unambiguous when counterparty.is_new or confirmed_fraud)
    fact = _resolve_fact_name(low)
    confident = fact in {"counterparty.is_new", "counterparty.confirmed_fraud"}
    return {"fact": fact, "op": "eq", "value": True}, confident


def _parse_condition(text: str) -> tuple[dict[str, Any], bool]:
    masked, quoted = _mask_quotes(text.strip())
    low = masked.lower()

    if low.startswith("it is not the case that "):
        inner = _unmask_quotes(masked[len("it is not the case that ") :], quoted)
        child, ok = _parse_condition(inner)
        return {"not": child}, ok

    if "all of an empty list of conditions" in low:
        return {"all": []}, True
    if "any of an empty list of conditions" in low:
        return {"any": []}, True

    kind, parts = _split_top_level_and_or(masked, quoted)
    if kind == "all":
        res = [_parse_condition(p) for p in parts]
        return {"all": [c for c, _ in res]}, all(ok for _, ok in res)
    if kind == "any":
        res = [_parse_condition(p) for p in parts]
        return {"any": [c for c, _ in res]}, all(ok for _, ok in res)
    return _parse_leaf(_unmask_quotes(masked, quoted))


def _has_unknown_fact(cond: Any) -> bool:
    if type(cond) is not dict:
        return True
    if "all" in cond:
        return any(_has_unknown_fact(c) for c in cond["all"])
    if "any" in cond:
        return any(_has_unknown_fact(c) for c in cond["any"])
    if "not" in cond:
        return _has_unknown_fact(cond["not"])
    return cond.get("fact") == "__unknown__"


def try_compile_strict(text: str) -> dict[str, Any] | None:
    """Compile locally ONLY when outcome & all leaves resolve strictly with zero __unknown__ facts."""
    then, stop, out_ok = parse_outcome_checked(text)
    if not out_ok:
        return None
    cond_text = _extract_condition_text(text)
    when, cond_ok = _parse_condition(cond_text)
    if not cond_ok or _has_unknown_fact(when):
        return None
    return {"when": when, "then": then, "stop": stop}


def compile_rule_fallback(text: str) -> dict[str, Any]:
    """Deterministically compile an English §1.7 rule string into {when, then, stop}."""
    then, stop = parse_outcome(text)
    cond_text = _extract_condition_text(text)
    when, _ = _parse_condition(cond_text)
    return {"when": when, "then": then, "stop": stop}
