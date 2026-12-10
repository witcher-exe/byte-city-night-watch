"""English-to-Rule-AST compiler using Gemini API (with key/model rotation, hedging, and Groq fallback)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import time
from typing import Any

import httpx

from fallback_parser import compile_rule_fallback, try_compile_strict

VALID_DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
VALID_REASONS = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})
VALID_OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"})

ALIAS_MAP: dict[str, str] = {
    "f.failed_logins_25m": "f.failed_25m",
    "f.out_count_60m": "f.out_cnt_60m",
    "f.out_cnt_10m": "f.out_count_10m",
    "f.out_cnt_15m": "f.out_count_15m",
    "f.out_cnt_20m": "f.out_count_20m",
    "f.out_cnt_25m": "f.out_count_25m",
    "f.out_cnt_30m": "f.out_count_30m",
    "f.card_count_5m": "f.card_cnt_5m",
    "f.card_cnt_10m": "f.card_count_10m",
    "f.card_count_15m": "f.card_txn_15m",
    "f.card_cnt_15m": "f.card_txn_15m",
    "f.card_count_30m": "f.card_30m",
    "f.card_cnt_30m": "f.card_30m",
    "f.mins_since_password_reset": "f.mins_since_reset",
    "f.mins_since_failed_login": "f.mins_since_fail",
    "f.last_transfer_memo": "f.last_memo",
    "f.transfer_max_60m": "f.tr_max_60m",
    "f.small_cards_10m": "f.small_card_10m",
    "f.bills_count_20m": "f.bills_20m",
}

# Cache keyed by sha256(rule.text) -> {"when": ..., "then": ..., "stop": ...}
RULE_CACHE: dict[str, dict[str, Any]] = {}
_INFLIGHT: dict[str, asyncio.Future[dict[str, Any] | None]] = {}
_COOLDOWN_UNTIL: dict[tuple[str, str, str], float] = {}
_HTTP_CLIENT: httpx.AsyncClient | None = None


def set_http_client(client: httpx.AsyncClient | None) -> None:
    """Bind or clear shared async HTTP client."""
    global _HTTP_CLIENT
    _HTTP_CLIENT = client


def _text_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def seed_rule_cache(text: str, when: dict[str, Any], then: dict[str, Any], stop: bool) -> None:
    """Pre-seed compiler cache for deterministic offline testing."""
    RULE_CACHE[_text_key(text)] = {
        "when": when,
        "then": {
            "decision": then["decision"],
            "reason": then["reason"],
            "freeze": bool(then.get("freeze", False)) if then["decision"] == "DECLINE" else False,
        },
        "stop": bool(stop),
    }


SYSTEM_PROMPT = """You are the Night Watch Rule Compiler. Convert each natural-English banking fraud rule into an exact JSON AST matching the Night Watch Rule Language specification.

Output JSON object ONLY with top-level key "rules":
{
  "rules": [
    {
      "id": "<exact rule id>",
      "when": <condition>,
      "then": {
        "decision": "APPROVE" | "HOLD" | "DECLINE",
        "reason": "ACCOUNT_TAKEOVER" | "MULE_ACTIVITY" | "SOCIAL_ENGINEERING_SCAM" | "CARD_TESTING" | "DORMANT_REACTIVATION" | "NONE",
        "freeze": true | false
      },
      "stop": true | false
    }
  ]
}

CONDITION FORMS:
- {"fact": "<keyword>", "op": "<op>", "value": <json_value>}
- {"all": [<cond>, ...]}  ("all of an empty list of conditions are met, which is always true" -> {"all": []})
- {"any": [<cond>, ...]}  ("any of an empty list..." -> {"any": []})
- {"not": <cond>}         ("it is not the case that <group>" -> {"not": <group>})

OPERATORS:
- eq, neq ("is not equal to", "is something other than")
- gt ("more than"), gte ("X or more", "at least X"), lt ("less than"), lte ("X or less", "no more than X")
- in ("is one of"), not_in ("is none of", EVEN FOR A SINGLE ELEMENT like "is none of these: \\"BD\\"" -> not_in ["BD"])
- contains_any ("contains any of these, ignoring case: ...")
- is_missing ("is missing or null", set "value": null)
- Empty list: "one of an empty list of values" -> {"fact": ..., "op": "in", "value": []}; "none of an empty list of values" -> {"fact": ..., "op": "not_in", "value": []}; "contains any of an empty list of strings" -> {"fact": ..., "op": "contains_any", "value": []}

STRICT CONVENTIONS (§1.7):
1. Preserve exact JSON types when explicitly stated: "the number 1" -> 1, "the string \\"7000\\"" -> "7000", booleans -> true/false.
2. Copy double-quoted text byte-exact (case, spaces, Bangla scripts preserved).
3. Enum plain-word mappings:
   - rails (event.rail): NPSB, BEFTN, RTGS, INTERNAL
   - segments (event.customer.segment): STUDENT, SALARIED, BUSINESS, ELDERLY ("elderly"), EXPAT_FAMILY, GENERAL
   - age_band (event.customer.age_band): 18-25, 26-35, 36-45, 46-59, 60+ ("aged 60 or more")
   - entry_mode (event.entry_mode): ONLINE, POS
   - event.type values: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT
4. Outcome words:
   - "approve" -> APPROVE, "hold" -> HOLD, "decline" -> DECLINE
   - Reasons: "account takeover"->ACCOUNT_TAKEOVER, "mule activity"->MULE_ACTIVITY, "social engineering scam"->SOCIAL_ENGINEERING_SCAM, "card testing"->CARD_TESTING, "dormant reactivation"->DORMANT_REACTIVATION, "with no fraud reason"->NONE
   - freeze: true ONLY if "freeze the account" appears on a DECLINE rule, else false.
   - stop: true for "don't check any further rules", false for "keep checking the rest".
5. UNKNOWN FACTS RULE (CRITICAL):
   - Use ONLY keywords listed below.
   - If a rule mentions a concept or rolling window NOT in the table (e.g. "risk score", or "outgoing payments in the 5 minutes before", or "failed logins in the 10 minutes before"), use "fact": "__unknown__". NEVER substitute the nearest window!

ALLOWED KEYWORDS:
Event fields (only when referencing the current event field directly):
- event.type, event.amount, event.account_id, event.customer.id, event.customer.segment, event.customer.age_band, event.customer.account_age_days, event.customer.last_active_days, event.customer.avg_monthly_out, event.customer.home_geo, event.geo, event.device_id, event.rail, event.memo, event.counterparty.account_id, event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen, event.agent_id, event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode, event.biller_category, event.source, event.source_country, event.success, event.old_device_id, event.new_device_id, event.method, event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict

Built-in facts:
- account.balance: customer's spendable balance from account_id just before this event
- txn.hour: Dhaka hour (0-23) when event happened
- txn.geo_is_home: whether event geo equals customer.home_geo
- txn.amount_pct_of_monthly_avg: floor(amount * 100 / max(1, avg_monthly_out)) ("amount as a percentage of average monthly outgoing")
- counterparty.is_new: transfer to a payee customer has never paid before ("first_seen is null")
- counterparty.first_seen_days: calendar days in Dhaka since customer first paid this payee
- counterparty.confirmed_fraud: analysts confirmed payee as a fraudster (FRAUD verdict on earlier transfer)
- counterparty.mins_since_beneficiary_add: full minutes since customer last added this payee as a beneficiary

Features (exact window + entity key + include-current):
- f.agents_90m: distinct event.agent_id among MFS cash-outs of same account_id in last 90m (CURRENT EVENT COUNTS)
- f.bills_20m: count of earlier bill payments of same account_id in last 20m (excludes current)
- f.card_cnt_5m: count of earlier card payments of same card_id in last 5m (excludes current)
- f.card_count_10m: count of earlier card payments of same card_id in last 10m (excludes current)
- f.card_txn_15m: count of earlier card payments of same card_id in last 15m (excludes current)
- f.card_30m: count of earlier card payments of same card_id in last 30m (excludes current)
- f.card_max_30m: max event.amount of earlier card payments of same card_id in last 30m (excludes current)
- f.card_max_120m: max event.amount of card payments of same card_id in last 120m (CURRENT EVENT COUNTS)
- f.cashouts_10m: count of earlier MFS cash-outs of same account_id in last 10m (excludes current)
- f.cash_max_45m: max event.amount of earlier MFS cash-outs of same account_id in last 45m (excludes current)
- f.cash_count_60m: count of earlier MFS cash-outs of same customer.id in last 60m (excludes current)
- f.senders_15m: distinct event.account_id among transfers to same counterparty.account_id in last 15m (CURRENT EVENT COUNTS)
- f.cp_senders_30m: distinct event.account_id among transfers to same counterparty.account_id in last 30m (CURRENT EVENT COUNTS)
- f.payers_60m: distinct event.account_id among earlier transfers to same counterparty.account_id in last 60m (EXCLUDES current)
- f.senders_to_cp_60m: distinct event.account_id among transfers to same counterparty.account_id in last 60m (CURRENT EVENT COUNTS)
- f.cust_amt_60m: sum of event.amount over earlier transfers or logins of same customer.id in last 60m (excludes current)
- f.dev_big_60m: count of earlier transfers or MFS cash-outs >= 10000 of same device_id in last 60m (excludes current)
- f.dev_fail_30m: count of earlier failed logins of same device_id in last 30m (excludes current)
- f.dev_people_60m: distinct event.customer.id among earlier logins or transfers of same device_id in last 60m (excludes current)
- f.devices_60m: distinct event.device_id among earlier logins of same customer.id in last 60m (excludes current)
- f.failed_logins_20m: count of earlier failed logins of same customer.id in last 20m (excludes current)
- f.failed_25m: count of earlier failed logins of same customer.id in last 25m (excludes current)
- f.failed_logins_30m: count of earlier failed logins of same customer.id in last 30m (excludes current)
- f.failed_logins_45m: count of earlier failed logins of same customer.id in last 45m (excludes current)
- f.failed_logins_60m: count of earlier failed logins of same customer.id in last 60m (excludes current)
- f.last_memo: event.memo of latest earlier transfer of same account_id
- f.last_out_memo: event.memo of latest earlier transfer or MFS cash-out of same account_id
- f.last_reset_method: event.method of latest earlier password reset of same customer.id
- f.mins_since_device_change: whole mins since latest earlier device change of same customer.id
- f.mins_since_fail: whole mins since latest earlier failed login of same customer.id
- f.mins_since_login: whole mins since latest earlier successful login of same customer.id
- f.mins_since_out: whole mins since latest earlier outgoing payment (transfer, MFS cash-out, card payment or bill payment) of same account_id
- f.mins_since_reset: whole mins since latest earlier password reset of same customer.id
- f.mins_since_sim_swap: whole mins since latest earlier SIM swap of same customer.id
- f.new_device: event.new_device_id of latest earlier device change of same customer.id
- f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m, f.out_cnt_60m: count of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of same account_id in last {10,15,20,25,30,60}m (excludes current)
- f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m: sum of event.amount over earlier outgoing payments of same account_id in last {15,30,60,90}m (excludes current)
- f.out_sum_30m_inc: sum of event.amount over outgoing payments of same account_id in last 30m (CURRENT EVENT COUNTS)
- f.out_new_sum_90m: sum of event.amount over earlier transfers to new payees (first_seen missing/null) of same account_id in last 90m (excludes current)
- f.small_card_10m: count of earlier card payments <= 100 of same card_id in last 10m (excludes current)
- f.tr_max_60m: max event.amount of earlier transfers of same account_id in last 60m (excludes current)

Note:
- Notice subtle pairs: "it's a transfer to a payee they have never paid before" maps directly to {"fact": "counterparty.is_new", "op": "eq", "value": true}.
- "value" in a condition leaf is ALWAYS a literal JSON constant, NEVER another fact name. Comparing event place/geo to customer's usual/home city uses txn.geo_is_home (eq true or eq false); comparing amount as percentage of monthly average uses txn.amount_pct_of_monthly_avg; minutes since customer added this payee as beneficiary uses counterparty.mins_since_beneficiary_add.
- When a rule checks the event's kind directly (e.g., "it is a card payment", "this event is an MFS cash-out"), use {"fact": "event.type", "op": "eq", "value": "CARD_TXN"} (while "it's a transfer to a payee they have never paid before" is {"fact": "counterparty.is_new", "op": "eq", "value": true}).

EXAMPLES:
1) "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
-> {"when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"then":{"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true},"stop":true}

2) "If the customer's risk score is more than 80, and it is not the case that both the memo is missing or null and the merchant country is none of these: \\"BD\\", then hold it for the analysts as card testing, and keep checking the rest."
-> {"when":{"all":[{"fact":"__unknown__","op":"gt","value":80},{"not":{"all":[{"fact":"event.memo","op":"is_missing","value":null},{"fact":"event.merchant.country","op":"not_in","value":["BD"]}]}}]},"then":{"decision":"HOLD","reason":"CARD_TESTING","freeze":false},"stop":false}

3) "If whether the payee is new equals the number 1, and the memo contains any of these, ignoring case: \\"urgent\\", \\"জমি\\", then decline it as social engineering scam, and don't check any further rules."
-> {"when":{"all":[{"fact":"counterparty.is_new","op":"eq","value":1},{"fact":"event.memo","op":"contains_any","value":["urgent","জমি"]}]},"then":{"decision":"DECLINE","reason":"SOCIAL_ENGINEERING_SCAM","freeze":false},"stop":true}
"""


def _normalize_value(val: Any) -> Any:
    if type(val) is float and val.is_integer():
        return int(val)
    if type(val) is list:
        return [_normalize_value(x) for x in val]
    return val


def _validate_and_normalize_cond(cond: Any, depth: int = 0) -> dict[str, Any]:
    if depth > 10 or type(cond) is not dict:
        raise ValueError("Invalid condition node")

    keys = set(cond.keys())
    if "all" in cond and keys == {"all"}:
        children = cond["all"]
        if type(children) is not list:
            raise ValueError("all must be list")
        norm = [_validate_and_normalize_cond(c, depth + 1) for c in children]
        return norm[0] if len(norm) == 1 else {"all": norm}

    if "any" in cond and keys == {"any"}:
        children = cond["any"]
        if type(children) is not list:
            raise ValueError("any must be list")
        norm = [_validate_and_normalize_cond(c, depth + 1) for c in children]
        return norm[0] if len(norm) == 1 else {"any": norm}

    if "not" in cond and keys == {"not"}:
        return {"not": _validate_and_normalize_cond(cond["not"], depth + 1)}

    fact = cond.get("fact")
    op = cond.get("op")
    if type(fact) is not str or not fact:
        raise ValueError("leaf fact must be str")
    if type(op) is not str or op not in VALID_OPS:
        raise ValueError(f"Invalid op: {op}")

    fact = ALIAS_MAP.get(fact, fact)
    val = _normalize_value(cond.get("value"))
    return {"fact": fact, "op": op, "value": val}


def validate_compiled_rules_response(
    parsed_json: dict[str, Any], requested_rules: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Validate LLM output JSON against requested rule ids & AST structure.

    Returns mapping id -> {"when": ..., "then": ..., "stop": ...}.
    """
    if type(parsed_json) is not dict or type(parsed_json.get("rules")) is not list:
        raise ValueError("Response missing rules list")

    req_ids = {r["id"] for r in requested_rules}
    by_id: dict[str, dict[str, Any]] = {}
    for item in parsed_json["rules"]:
        if type(item) is not dict:
            raise ValueError("Rule entry not dict")
        rid = item.get("id")
        if type(rid) is not str or rid not in req_ids:
            raise ValueError(f"Unexpected rule id: {rid}")
        when = _validate_and_normalize_cond(item.get("when"))
        then = item.get("then")
        if type(then) is not dict:
            raise ValueError("Missing then dict")
        dec = then.get("decision")
        reason = then.get("reason")
        if dec not in VALID_DECISIONS or reason not in VALID_REASONS:
            raise ValueError(f"Invalid decision/reason: {dec}/{reason}")
        freeze = bool(then.get("freeze", False)) if dec == "DECLINE" else False
        stop = item.get("stop")
        if type(stop) is not bool:
            raise ValueError("stop must be bool")
        by_id[rid] = {
            "when": when,
            "then": {"decision": dec, "reason": reason, "freeze": freeze},
            "stop": stop,
        }

    if set(by_id.keys()) != req_ids:
        raise ValueError(f"Missing rule ids in response: {req_ids - set(by_id.keys())}")
    return by_id


def _strip_json_fences(raw: str) -> str:
    s = raw.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if len(lines) >= 2 and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    return s


def _key_fp(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:8]


def _get_gemini_keys() -> list[str]:
    raw = os.getenv("GEMINI_API_KEYS", "") or os.getenv("GEMINI_API_KEY", "")
    return [k.strip() for k in raw.split(",") if k.strip()]


def _get_gemini_models() -> list[str]:
    raw = os.getenv(
        "GEMINI_MODELS",
        "gemini-3.5-flash-lite,gemini-3-flash-preview,gemini-3.6-flash,gemma-4-26b-a4b-it,gemini-3.5-flash,gemini-3.8-flash,gemini-4-hydrogen,gemini-3.1-flash-lite",
    )
    return [m.strip() for m in raw.split(",") if m.strip()]


def _get_groq_keys() -> list[str]:
    raw = os.getenv("GROQ_API_KEYS", "") or os.getenv("GROQ_API_KEY", "")
    return [k.strip() for k in raw.split(",") if k.strip()]


def _get_groq_models() -> list[str]:
    raw = os.getenv("GROQ_MODELS", "") or os.getenv("GROQ_MODEL", "openai/gpt-oss-120b,openai/gpt-oss-20b")
    return [m.strip() for m in raw.split(",") if m.strip()]


def _record_http_cooldown(provider: str, key_fp: str, key_label: str, model: str, resp: httpx.Response) -> None:
    status = resp.status_code
    text_low = resp.text.lower()
    if status == 429:
        cd = 3600.0 if ("per day" in text_low or "perday" in text_low) else 20.0
    elif status in (502, 503, 504):
        cd = 15.0
    elif status == 404:
        cd = 86400.0
    elif status in (401, 403):
        cd = 3600.0
    else:
        cd = 10.0
    _COOLDOWN_UNTIL[(provider, key_fp, model)] = time.monotonic() + cd
    print(f"[compiler] {provider}/{model} {key_label} -> HTTP {status} (cooldown {int(cd)}s)", file=sys.stderr)


async def _call_gemini(
    client: httpx.AsyncClient,
    api_key: str,
    key_label: str,
    model: str,
    rules_batch: list[dict[str, Any]],
    *,
    use_thinking: bool = True,
) -> dict[str, dict[str, Any]]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    rules_json = json.dumps(
        [{"id": r["id"], "text": r["text"]} for r in rules_batch],
        ensure_ascii=False,
    )
    is_gemma = "gemma" in model.lower()
    if is_gemma:
        body: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": f"{SYSTEM_PROMPT}\n\nCompile these rules to JSON:\n{rules_json}"}],
                }
            ],
            "generationConfig": {"temperature": 0},
        }
    else:
        gen_cfg: dict[str, Any] = {
            "temperature": 0,
            "responseMimeType": "application/json",
        }
        if use_thinking and "flash-lite" not in model.lower():
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "minimal"}
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": rules_json}]}],
            "generationConfig": gen_cfg,
        }

    resp = await client.post(
        url,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json=body,
    )
    if resp.status_code == 400 and use_thinking and not is_gemma:
        return await _call_gemini(client, api_key, key_label, model, rules_batch, use_thinking=False)
    if resp.status_code >= 400:
        _record_http_cooldown("gemini", _key_fp(api_key), key_label, model, resp)
    resp.raise_for_status()
    data = resp.json()
    parts = data["candidates"][0]["content"]["parts"]
    text_parts = [p.get("text", "") for p in parts if not p.get("thought", False) and p.get("text")]
    raw_text = _strip_json_fences("".join(text_parts))
    return validate_compiled_rules_response(json.loads(raw_text), rules_batch)


async def _call_openai_compat(
    client: httpx.AsyncClient,
    provider: str,
    url: str,
    api_key: str,
    key_label: str,
    model: str,
    rules_batch: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    body = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    [{"id": r["id"], "text": r["text"]} for r in rules_batch],
                    ensure_ascii=False,
                ),
            },
        ],
    }
    resp = await client.post(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=body,
    )
    if resp.status_code >= 400:
        _record_http_cooldown(provider, _key_fp(api_key), key_label, model, resp)
    resp.raise_for_status()
    data = resp.json()
    raw_text = _strip_json_fences(data["choices"][0]["message"]["content"])
    return validate_compiled_rules_response(json.loads(raw_text), rules_batch)


async def _compile_batch_with_cascade(
    client: httpx.AsyncClient,
    rules_batch: list[dict[str, Any]],
    deadline_s: float = 4.0,
    stats: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]] | None:
    keys = _get_gemini_keys()
    models = _get_gemini_models()
    groq_keys = _get_groq_keys()
    groq_models = _get_groq_models()
    openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    openrouter_model = os.getenv("OPENROUTER_MODEL", "openai/gpt-oss-120b:free").strip()

    has_any_key = bool(keys or groq_keys or openrouter_key)
    if not has_any_key:
        return None

    now = time.monotonic()
    attempts: list[Any] = []

    if keys and models:
        for m_idx, model in enumerate(models):
            for k_idx, _key in enumerate(keys):
                rot_idx = (k_idx + m_idx) % len(keys)
                cur_key = keys[rot_idx]
                fp = _key_fp(cur_key)
                if now < _COOLDOWN_UNTIL.get(("gemini", fp, model), 0.0):
                    continue
                label = f"key#{rot_idx}"
                attempts.append(lambda ck=cur_key, kl=label, cm=model: _call_gemini(client, ck, kl, cm, rules_batch))

    if groq_keys and groq_models:
        for gm in groq_models:
            for g_idx, gk in enumerate(groq_keys):
                fp = _key_fp(gk)
                if now < _COOLDOWN_UNTIL.get(("groq", fp, gm), 0.0):
                    continue
                label = f"key#{g_idx}"
                attempts.append(
                    lambda k=gk, kl=label, m=gm: _call_openai_compat(
                        client, "groq", "https://api.groq.com/openai/v1/chat/completions", k, kl, m, rules_batch
                    )
                )

    if openrouter_key and now >= _COOLDOWN_UNTIL.get(("openrouter", _key_fp(openrouter_key), openrouter_model), 0.0):
        attempts.append(
            lambda k=openrouter_key, m=openrouter_model: _call_openai_compat(
                client, "openrouter", "https://openrouter.ai/api/v1/chat/completions", k, "key#0", m, rules_batch
            )
        )

    if attempts and deadline_s > 0.15:
        end_time = time.monotonic() + deadline_s
        t1 = asyncio.create_task(attempts[0]())
        tasks: list[asyncio.Task[dict[str, dict[str, Any]]]] = [t1]
        next_idx = 1

        first_wait = min(2.4, max(0.05, end_time - time.monotonic()))
        done, _ = await asyncio.wait(tasks, timeout=first_wait, return_when=asyncio.FIRST_COMPLETED)
        for d in done:
            if not d.cancelled() and d.exception() is None:
                for t in tasks:
                    if t is not d and not t.done():
                        t.cancel()
                if stats is not None:
                    stats["llm_calls"] = stats.get("llm_calls", 0) + 1
                return d.result()

        while time.monotonic() < end_time:
            for t in tasks:
                if t.done() and not t.cancelled() and t.exception() is None:
                    res = t.result()
                    for o in tasks:
                        if o is not t and not o.done():
                            o.cancel()
                    if stats is not None:
                        stats["llm_calls"] = stats.get("llm_calls", 0) + 1
                    return res

            pending = [t for t in tasks if not t.done()]
            if len(pending) < 2 and next_idx < len(attempts):
                tasks.append(asyncio.create_task(attempts[next_idx]()))
                next_idx += 1
                pending = [t for t in tasks if not t.done()]

            if not pending and next_idx >= len(attempts):
                break
            if not pending:
                continue

            rem = end_time - time.monotonic()
            if rem <= 0:
                break
            done, _ = await asyncio.wait(pending, timeout=min(1.5, max(0.05, rem)), return_when=asyncio.FIRST_COMPLETED)
            for d in done:
                if not d.cancelled() and d.exception() is None:
                    res = d.result()
                    for t in tasks:
                        if t is not d and not t.done():
                            t.cancel()
                    if stats is not None:
                        stats["llm_calls"] = stats.get("llm_calls", 0) + 1
                    return res

        for t in tasks:
            if not t.done():
                t.cancel()

    if os.getenv("DISABLE_FALLBACK_PARSER") == "1":
        return None
    if stats is not None:
        stats["fallback_hits"] = stats.get("fallback_hits", 0) + len(rules_batch)
    print("[compiler] falling back to deterministic parser", file=sys.stderr)
    return {r["id"]: compile_rule_fallback(r["text"]) for r in rules_batch}


async def compile_ruleset(
    ruleset: dict[str, Any],
    *,
    deadline_ts: float | None = None,
    stats_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]] | None:
    """Compile enabled rules: text cache -> strict local parser -> batched LLM under shared deadline."""
    t_start = time.monotonic()
    stats = stats_out if stats_out is not None else {}
    stats.setdefault("cache_hits", 0)
    stats.setdefault("local_hits", 0)
    stats.setdefault("inflight_hits", 0)
    stats.setdefault("llm_calls", 0)
    stats.setdefault("fallback_hits", 0)

    enabled_rules = [r for r in ruleset.get("rules", []) if r.get("enabled", True)]
    if not enabled_rules:
        stats["path"] = "empty"
        stats["compile_ms"] = 0.0
        return []

    loop = asyncio.get_running_loop()
    cached_results: dict[str, dict[str, Any]] = {}
    await_inflight: list[tuple[dict[str, Any], asyncio.Future[dict[str, Any] | None]]] = []
    need_compile: list[dict[str, Any]] = []
    my_futures: dict[str, asyncio.Future[dict[str, Any] | None]] = {}

    for r in enabled_rules:
        tk = _text_key(r["text"])
        if tk in RULE_CACHE:
            cached_results[r["id"]] = RULE_CACHE[tk]
            stats["cache_hits"] += 1
        else:
            local_compiled = None
            if os.getenv("DISABLE_LOCAL_PARSER") != "1":
                local_compiled = try_compile_strict(r["text"])
            if local_compiled is not None:
                RULE_CACHE[tk] = local_compiled
                cached_results[r["id"]] = local_compiled
                stats["local_hits"] += 1
            elif tk in _INFLIGHT:
                await_inflight.append((r, _INFLIGHT[tk]))
                stats["inflight_hits"] += 1
            else:
                fut: asyncio.Future[dict[str, Any] | None] = loop.create_future()
                _INFLIGHT[tk] = fut
                my_futures[tk] = fut
                need_compile.append(r)

    if need_compile:
        try:
            batches = [need_compile[i : i + 6] for i in range(0, len(need_compile), 6)]
            own_client = _HTTP_CLIENT is None
            client = (
                _HTTP_CLIENT
                if _HTTP_CLIENT is not None
                else httpx.AsyncClient(timeout=httpx.Timeout(connect=2.5, read=4.2, write=2.5, pool=2.5))
            )
            now = time.monotonic()
            budget = min(4.0, max(0.0, deadline_ts - now)) if deadline_ts is not None else 4.0
            try:
                batch_outputs = await asyncio.gather(
                    *(_compile_batch_with_cascade(client, b, deadline_s=budget, stats=stats) for b in batches)
                )
            finally:
                if own_client:
                    await client.aclose()

            for b, out in zip(batches, batch_outputs):
                if out is None:
                    for tk, fut in my_futures.items():
                        _INFLIGHT.pop(tk, None)
                        if not fut.done():
                            fut.set_result(None)
                    stats["path"] = "failed"
                    stats["compile_ms"] = round((time.monotonic() - t_start) * 1000.0, 1)
                    return None
                for r in b:
                    tk = _text_key(r["text"])
                    compiled_entry = out[r["id"]]
                    RULE_CACHE[tk] = compiled_entry
                    cached_results[r["id"]] = compiled_entry
                    fut = my_futures.pop(tk, None)
                    _INFLIGHT.pop(tk, None)
                    if fut is not None and not fut.done():
                        fut.set_result(compiled_entry)
        finally:
            for tk, fut in my_futures.items():
                _INFLIGHT.pop(tk, None)
                if not fut.done():
                    fut.set_result(None)

    for r, fut in await_inflight:
        if deadline_ts is not None:
            rem = deadline_ts - time.monotonic()
            try:
                res = await asyncio.wait_for(asyncio.shield(fut), timeout=max(0.05, rem))
            except asyncio.TimeoutError:
                res = None
        else:
            res = await asyncio.shield(fut)
        if res is None:
            stats["path"] = "failed"
            stats["compile_ms"] = round((time.monotonic() - t_start) * 1000.0, 1)
            return None
        cached_results[r["id"]] = res

    if stats["fallback_hits"] > 0:
        stats["path"] = "fallback"
    elif stats["llm_calls"] > 0:
        stats["path"] = "llm"
    elif stats["inflight_hits"] > 0:
        stats["path"] = "inflight"
    elif stats["local_hits"] > 0:
        stats["path"] = "local"
    else:
        stats["path"] = "cache"
    stats["compile_ms"] = round((time.monotonic() - t_start) * 1000.0, 1)

    compiled_list: list[dict[str, Any]] = []
    for r in enabled_rules:
        entry = cached_results[r["id"]]
        compiled_list.append({
            "id": r["id"],
            "priority": r["priority"],
            "enabled": True,
            "when": entry["when"],
            "then": entry["then"],
            "stop": entry["stop"],
        })
    return compiled_list
