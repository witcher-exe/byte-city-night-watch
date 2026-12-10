# Night Watch — Exact API & Engine Contract

> **Audited by Opus against the PDFs (18:50).** Corrections live in `PLAN.md §0` (E1–E10) and take precedence over this file. Key ones: 49 features (not 43); stdlib `json` not orjson (big ints); duplicate comparison ignores `received_at`; `received_at < ts` → 400 INVALID_FIELD; gap timer never skips an in-flight (compiling) seq; rule combination per PLAN §3.4.

Source of truth: `Night_Watch_Problem_Statement.pdf`, `Night_Watch_Rule_Language.pdf`, `Night_Watch_Night_0.json` (Byte City Mission 01 — RUET CSE Fest 2K27).
Round window: 10 Dec 2026, 6:00 PM – 10:00 PM BST.
Evaluation freeze: Keep deployed service **live & unchanged** for 48h evaluation (10 Dec 10 PM – 12 Dec 10 PM) and full 96h until finalists announced (14 Dec 10 PM).

---

## 1. Endpoints & HTTP Behaviour

| Method | Path | Requirement |
|---|---|---|
| `GET` (also allow `HEAD`) | `/health` | HTTP `200`, `{"status":"ok"}`. Grader waits up to **90 s** before first night. |
| `POST` | `/decide` | Receives 1 event JSON, returns 1 response JSON within **8 s** (including OOO wait + rule compilation). |

- Read raw request body, strip UTF-8 BOM (`\xef\xbb\xbf`), parse JSON regardless of `Content-Type`.
- Non-valid JSON or non-object JSON (`[]`, `"x"`, `123`, `null`) → `400 {"error":"MALFORMED_JSON"}`.
- Unknown/unhandled errors must never leak stack traces.
- Fields not listed in the request schema may appear on any event: **ignore them**.
- Enable CORS (`*`).

---

## 2. Session Isolation, Ordering, Out-of-Order & Idempotency

- State is **100% isolated per `session_id`**. Several sessions run concurrently.
- Within a session, events are numbered `seq = 1..N`:
  - `seq = 1` is always `SESSION_START` (sent alone; grader waits for ACK before sending anything else).
  - `seq = N` is always `SESSION_END`.
  - `ts` is strictly increasing with `seq`. `received_at` has NO order and is NEVER used by any rule or pipeline step.
- **Validation (`400`) happens BEFORE taking a `seq` slot:**
  - A `400` error changes NO state, is NOT stored, and does NOT occupy `seq`. The grader may later send a valid event with that `seq` (or never).
- **Idempotency & Conflicts (for valid events on an existing session, or `seq=1` re-sent):**
  - If `seq` was already processed (status `200` or `422`):
    - Exact same payload (type-strict JSON equality: `true != 1`!) → return the **exact stored `(status, body)`** even if rules changed later.
    - Different payload → `409 {"error":"PAYLOAD_MISMATCH"}`.
  - If `seq` is currently waiting in the OOO buffer:
    - Exact same payload → await and return the same result.
    - Different payload → `409 {"error":"PAYLOAD_MISMATCH"}`.
  - If `seq < next_seq` and `seq` was previously given up (skipped) → `409 {"error":"STALE_SEQ"}`.
- **Out-of-Order & Gap Timeout (`config.gap_timeout_ms` = 1500 ms):**
  - If `seq == next_seq`: process immediately, advance `next_seq`, wake any waiting `seq`s.
  - If `seq > next_seq`: buffer `(seq, payload, future)` and wait on session `asyncio.Condition` with gap timer = `config.gap_timeout_ms / 1000.0` (1.5 s).
  - Stagger inside an OOO wave is ≤ 100 ms; a late copy of a dropped event arrives ≥ 4 s after its slot was given up.
  - When `next_seq` does not arrive within `gap_timeout_ms` of the gap opening, mark every missing seq in `[next_seq, min_waiting_seq - 1]` as skipped/dropped, advance `next_seq = min_waiting_seq`, and immediately process the ready sequence(s).
  - Concurrency: rush hour bursts up to ~30 requests simultaneously on the same account/session must serialize strictly in `seq` order so balances, holds, freezes, and history are exact.

---

## 3. Request Schema & Validation Rules (Strict Error Precedence)

Each invalid test event has **exactly one** problem. All JSON types are strict (`type(v) is int`, NEVER `isinstance(v, int)` since `bool` subclasses `int`). No `NaN`/`Infinity`.

### Error Responses
| Status | `error` code | Trigger |
|---|---|---|
| `400` | `MALFORMED_JSON` | Invalid JSON or root is not a JSON object (`dict`). |
| `400` | `MISSING_FIELD` | A required field (or nested required field) is absent or `null` (exception: `counterparty.first_seen` key is required, value may be `null`; `memo` is optional and may be absent or `null`). |
| `400` | `INVALID_FIELD` | Wrong type or impossible value: non-int/non-positive `amount`, `seq < 1`, unknown enum (`rail`, `entry_mode`, `verdict`, `segment`, `age_band`), malformed timestamp/date, `avg_monthly_out < 0`, `account_age_days < 0`, `last_active_days < 0`, etc. |
| `400` | `UNKNOWN_TYPE` | `type` is a string not in the 15 valid event types. |
| `400` | `UNKNOWN_SESSION` | `type != "SESSION_START"` and `session_id` has had no `SESSION_START`. |
| `400` | `UNKNOWN_ACCOUNT` | Money event's `account_id` is not in `config.accounts`, OR an `INTERNAL` transfer's `counterparty.account_id` is not in `config.accounts`. |
| `409` | `PAYLOAD_MISMATCH` | `seq` already seen (processed or waiting) with a different payload. |
| `409` | `STALE_SEQ` | `seq` arrives after the night already moved past its `seq` without it. |
| `422` | `COMPILATION_FAILED` | Valid `SESSION_START` or `RULES_UPDATE` whose English rules could not be compiled. **Takes `seq`'s turn** and is cached for duplicates. Never the expected answer! |

### Envelope (Required on EVERY event)
- `session_id`: non-empty `str`
- `seq`: `int >= 1`
- `type`: `str` in the 15 types below
- `ts`: strict timestamp `YYYY-MM-DDTHH:MM:SS+06:00` (whole seconds, Bangladesh time `+06:00`, valid calendar date/time)
- `received_at`: strict timestamp `YYYY-MM-DDTHH:MM:SS+06:00`

### 15 Event Types & Required Fields (beyond envelope)
1. `SESSION_START`: `config` (`night_start`, `night_end`, `hold_capacity_per_hour` int >= 0, `gap_timeout_ms` int >= 0, `accounts` list of `{account_id: str, customer_id: str, balance: int >= 0}`, `rules` object).
2. `SESSION_END`: (none)
3. `RULES_UPDATE`: `rules` (`version: str`, `default: {decision, reason}`, `rules: list`)
4. `ANALYST_VERDICT`: `ref_seq` (int >= 1), `verdict` (`FRAUD` | `LEGIT`)
5. `BENEFICIARY_ADD`: `customer`, `beneficiary` (`account_id`, `bank`, `name` — all `str`)
6. `BILL_PAY` *(money-out)*: `customer`, `account_id`, `amount` (int > 0), `biller_category` (`str`)
7. `CARD_TXN` *(money-out)*: `customer`, `account_id`, `amount` (int > 0), `card_id` (`str`), `merchant` (`id`, `category`, `country` — all `str`), `entry_mode` (`ONLINE` | `POS`)
8. `DEVICE_CHANGE`: `customer`, `old_device_id` (`str`), `new_device_id` (`str`)
9. `LOGIN`: `customer`, `device_id` (`str`), `geo` (`str`), `success` (`bool`)
10. `MFS_CASHOUT` *(money-out)*: `customer`, `account_id`, `amount` (int > 0), `agent_id` (`str`), `geo` (`str`), `memo` (optional `str | null`)
11. `PASSWORD_RESET`: `customer`, `device_id` (`str`), `method` (`str`)
12. `REMITTANCE_IN` *(money-in)*: `customer`, `account_id`, `amount` (int > 0), `source_country` (`str`)
13. `SALARY_CREDIT` *(money-in)*: `customer`, `account_id`, `amount` (int > 0), `source` (`str`)
14. `SIM_SWAP`: `customer`
15. `TRANSFER` *(money-out)*: `customer`, `account_id`, `amount` (int > 0), `rail` (`NPSB` | `BEFTN` | `RTGS` | `INTERNAL`), `device_id` (`str`), `geo` (`str`), `counterparty` (`account_id: str`, `bank: str`, `name: str`, `first_seen: YYYY-MM-DD str | null` — **key required**), `memo` (optional `str | null`)

### Customer Block (Required Fields)
- `id`: `str`
- `segment`: `STUDENT` | `SALARIED` | `BUSINESS` | `ELDERLY` | `EXPAT_FAMILY` | `GENERAL`
- `age_band`: `18-25` | `26-35` | `36-45` | `46-59` | `60+`
- `account_age_days`: `int >= 0`
- `last_active_days`: `int >= 0`
- `avg_monthly_out`: `int >= 0` (can be 0)
- `home_geo`: `str`

---

## 4. Response Schema

### Non-money events (`SESSION_START`, `SESSION_END`, `RULES_UPDATE`, `LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `ANALYST_VERDICT`)
```json
{"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
```
(Omit `balance_after`, `facts`, `explanation`.)

### Money events
```json
{
  "decision": "APPROVE" | "HOLD" | "DECLINE",
  "reason_codes": ["..."],
  "matched_rules": ["..."],
  "actions": [],
  "balance_after": 65000,
  "facts": { ... },
  "explanation": "..."
}
```
- `balance_after`: available balance of `account_id` AFTER this event (required on all money events).
- `explanation`: human-readable string faithful to rules & facts (required on all money events; not scored).
- `facts`: **ONLY on events that reached Step 4 (Rule Engine)**. Contains **every built-in fact and every feature** referenced by ANY `enabled: true` rule in the live ruleset, computed for this event (`null` if missing).
  - Do **NOT** echo `event.*` fields.
  - Do **NOT** echo disabled rules' facts or features no enabled rule reads.
  - Do **NOT** echo unknown/undefined names (not in keyword table).
  - Omit `facts` on events that did not reach Step 4 (money-in, frozen account, insufficient funds, non-money).

### Valid Reason Codes
- Fraud families (from rules): `ACCOUNT_TAKEOVER`, `MULE_ACTIVITY`, `SOCIAL_ENGINEERING_SCAM`, `CARD_TESTING`, `DORMANT_REACTIVATION`, `NONE`.
- System codes (pipeline only): `ACCOUNT_FROZEN`, `INSUFFICIENT_FUNDS`, `HOLD_CAPACITY_EXCEEDED`.

---

## 5. Bank Mechanics & Decision Pipeline

### Money-in vs Money-out
- **Money-in:** `SALARY_CREDIT`, `REMITTANCE_IN`.
- **Money-out:** `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`.
- Available balance = `opening_balance + credits - approved_debits - open_holds`.
- Money-in is ALWAYS credited, even into a frozen account.
- `INTERNAL` transfer:
  - `APPROVE` → debit sender AND credit `counterparty.account_id` immediately.
  - `HOLD` → reserve from sender; credit `counterparty.account_id` ONLY if a later `ANALYST_VERDICT` says `LEGIT`.
  - `DECLINE` → no balance change.

### 7-Step Pipeline for Money Events
1. **Money coming in:** Credit `amount` to `account_id`; respond `APPROVE`, `reason_codes: ["NONE"]`, `matched_rules: []`, `actions: []`, `balance_after`, `explanation`. Stop pipeline.
2. **Frozen account:** If `account_id` is frozen → `DECLINE`, `reason_codes: ["ACCOUNT_FROZEN"]`, `matched_rules: []`, `actions: []`, `balance_after`, `explanation`. Stop pipeline.
3. **Funds:** If `available_balance < amount` → `DECLINE`, `reason_codes: ["INSUFFICIENT_FUNDS"]`, `matched_rules: []`, `actions: []`, `balance_after`, `explanation`. Stop pipeline.
4. **Rule engine:** Compute `facts` (all built-in facts + features referenced by enabled rules). Evaluate enabled rules sorted by `(priority ASC, id ASC code-point)`:
   - For each matching rule: append `rule.id` to `matched_rules`, record its outcome `(decision, reason, freeze)`. If `stop == true`, stop evaluating further rules.
   - If NO rule matched: `decision = ruleset.default.decision`, `reason_codes = [ruleset.default.reason]`.
   - If ≥ 1 rule matched:
     - Decision severity: `DECLINE > HOLD > APPROVE` (strictest matched decision wins).
     - `reason_codes`: distinct non-`"NONE"` reasons from matched rules in evaluation order; if none (all `"NONE"`), `["NONE"]`.
5. **Hold capacity:** If `decision == "HOLD"`:
   - Check Dhaka hour bucket `(ts.date(), ts.hour)` count `< hold_capacity_per_hour`.
   - If capacity is used up: `decision = "APPROVE"`, `reason_codes = ["HOLD_CAPACITY_EXCEEDED"]`, **`matched_rules` does NOT change**, and do NOT consume capacity.
   - Otherwise: increment hour bucket count (never decremented even when analyst resolves hold!).
6. **Freeze:** If final `decision == "DECLINE"` AND **any matched DECLINE rule** has `freeze == true`:
   - `actions = [{"type": "FREEZE", "account_id": account_id}]`, freeze `account_id` permanently for the rest of the night.
   - Otherwise `actions = []`.
7. **Apply and store:**
   - Apply balance effect (`APPROVE` debits + credits internal receiver; `HOLD` reserves & records open hold for `seq`; `DECLINE` no change).
   - Set `balance_after = available_balance(account_id)`.
   - Append event to night's history, store `(200, response)` under `seq`.

### `ANALYST_VERDICT` Mechanics
- Looks up earlier event by `ref_seq`:
  - If stored decision for `ref_seq` was `HOLD` and hold is still open:
    - `FRAUD` → release reserved amount back to sender (`available_balance += amount`), close hold.
    - `LEGIT` → capture (remains deducted from sender), close hold; if `TRANSFER` with `rail == "INTERNAL"`, credit `counterparty.account_id` (`+= amount`).
  - Otherwise: **no money effect** (not HOLD, already resolved, never processed, skipped, future, or non-money).
- **Fraudster marking:** If `verdict == "FRAUD"` and the earlier processed event at `ref_seq` was a `TRANSFER` (**regardless of what decision that transfer got!**), add `counterparty.account_id` to `confirmed_fraud_payees`. From then on, `counterparty.confirmed_fraud` is `true` for every transfer to that payee.
- Append `ANALYST_VERDICT` to history, return plain ACK.

### `SESSION_START` / `RULES_UPDATE` Compilation Failure (`422`)
- On failure: return `422 {"error":"COMPILATION_FAILED"}`, **occupy `seq`**, cache `422` for duplicates.
  - Failed `SESSION_START`: night still exists with `config` & `accounts`, empty rules (uses `config.rules.default`).
  - Failed `RULES_UPDATE`: previous ruleset remains in force.

---

## 6. Rule Engine Operators & Strict Type Semantics

Condition forms:
- `{"fact": f, "op": o, "value": v}`
- `{"all": [c1, ...]}` (empty `all` → `true`)
- `{"any": [c1, ...]}` (empty `any` → `false`)
- `{"not": c}`

Operators (strict JSON types: `bool` is NOT `int`; arbitrary-precision integers):
- `is_missing`: `true` iff fact is missing or `None` (`value` ignored).
- **For ALL other operators:** if fact is missing or `None`, return **`false`** (including `neq` and `not_in`!). Unknown keywords not in the table are always missing.
- `eq` / `neq`: fact and `value` must have the exact same JSON type (`str`/`int`/`bool`), else **`false`**. Strings: exact case-sensitive, no trimming.
- `gt` / `gte` / `lt` / `lte`: both fact and `value` must be `int` (not `bool`), else **`false`**.
- `in` / `not_in`: `value` must be `list`. Type-strict element equality (`1 != True`). Empty list: `in` → `false`, `not_in` → `true` (as long as fact is present/non-null!).
- `contains_any`: fact must be `str` and `value` must be `list[str]`, else **`false`**. Apply `unicodedata.normalize("NFC", s).lower()` to both sides; `true` if any element is a substring of fact. Empty list → `false`; `""` matches any present string.

---

## 7. Complete Keyword Table

### 7.1 Built-in Facts (8) — Money-out only (except TRANSFER-only subset)
| Keyword | Type | Definition |
|---|---|---|
| `account.balance` | `int` | Available balance of `account_id` **just before** this event. Money-out only. |
| `txn.hour` | `int` | Dhaka clock hour (0–23) of `ts`. Money-out only. |
| `txn.geo_is_home` | `bool` | `geo == customer.home_geo`. Money-out events with `geo` (`TRANSFER`, `MFS_CASHOUT`); missing on `CARD_TXN`, `BILL_PAY`. |
| `txn.amount_pct_of_monthly_avg` | `int` | `(amount * 100) // max(1, customer.avg_monthly_out)`. Money-out only. |
| `counterparty.is_new` | `bool` | `counterparty.first_seen is None`. `TRANSFER` only; missing otherwise. |
| `counterparty.first_seen_days` | `int` | `(ts_dhaka.date() - date.fromisoformat(first_seen)).days`. `TRANSFER` only; missing if `first_seen` is `null`. |
| `counterparty.confirmed_fraud` | `bool` | `counterparty.account_id in confirmed_fraud_payees`. `TRANSFER` only; missing otherwise. |
| `counterparty.mins_since_beneficiary_add` | `int` | Whole minutes rounded down (`int((t - t_add).total_seconds()) // 60`) since this `customer.id` last had a `BENEFICIARY_ADD` with `beneficiary.account_id == counterparty.account_id`. Missing if never. `TRANSFER` only. |

### 7.2 Features (49 concrete keywords — see PLAN.md §5.3 for the authoritative spec table)
**History rules:**
- History = every valid, non-duplicate event already processed in this night (in `seq` order), **regardless of decision** (`APPROVE`/`HOLD`/`DECLINE`/`ACK`), including events before any `RULES_UPDATE`. Skipped/invalid/duplicate events are NOT in history.
- Window `W` minutes: `ts` in `[t - W*60, t]` (both ends inclusive, using whole seconds).
- Key match: if current event does not have a non-null value for the feature's key → feature is **missing (`null`)**. Past events without a value at the key never count.
- `mins_since_*`: whole minutes rounded down `(t - latest_ts) // 60`; missing if no matching earlier event.
- `distinct` counts: values of different JSON types differ (compare `(type_tag, val)`).

| Keyword | Agg | Types | Filter | Key | Window | Inc Curr? | Empty |
|---|---|---|---|---|---|---|---|
| `f.agents_90m` | distinct `event.agent_id` | `MFS_CASHOUT` | — | `account_id` | 90m | **YES** | `0` |
| `f.bills_20m` | count | `BILL_PAY` | — | `account_id` | 20m | no | `0` |
| `f.card_30m` | count | `CARD_TXN` | — | `card_id` | 30m | no | `0` |
| `f.card_cnt_5m` | count | `CARD_TXN` | — | `card_id` | 5m | no | `0` |
| `f.card_count_10m` | count | `CARD_TXN` | — | `card_id` | 10m | no | `0` |
| `f.card_max_120m` | max `event.amount` | `CARD_TXN` | — | `card_id` | 120m | **YES** | `null` |
| `f.card_max_30m` | max `event.amount` | `CARD_TXN` | — | `card_id` | 30m | no | `null` |
| `f.card_txn_15m` | count | `CARD_TXN` | — | `card_id` | 15m | no | `0` |
| `f.cash_count_60m` | count | `MFS_CASHOUT` | — | `customer.id` | 60m | no | `0` |
| `f.cash_max_45m` | max `event.amount` | `MFS_CASHOUT` | — | `account_id` | 45m | no | `null` |
| `f.cashouts_10m` | count | `MFS_CASHOUT` | — | `account_id` | 10m | no | `0` |
| `f.cp_senders_30m` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 30m | **YES** | `0` |
| `f.cust_amt_60m` | sum `event.amount` (skip absent) | `TRANSFER, LOGIN` | — | `customer.id` | 60m | no | `0` |
| `f.dev_big_60m` | count | `TRANSFER, MFS_CASHOUT` | `event.amount >= 10000` | `device_id` | 60m | no | `0` |
| `f.dev_fail_30m` | count | `LOGIN` | `event.success is False` | `device_id` | 30m | no | `0` |
| `f.dev_people_60m` | distinct `event.customer.id` | `LOGIN, TRANSFER` | — | `device_id` | 60m | no | `0` |
| `f.devices_60m` | distinct `event.device_id` | `LOGIN` | — | `customer.id` | 60m | no | `0` |
| `f.failed_25m` | count | `LOGIN` | `event.success is False` | `customer.id` | 25m | no | `0` |
| `f.failed_logins_{20,30,45,60}m` | count | `LOGIN` | `event.success is False` | `customer.id` | N m | no | `0` |
| `f.last_memo` | latest `event.memo` (null if latest lacks it) | `TRANSFER` | — | `account_id` | all | no | `null` |
| `f.last_out_memo` | latest `event.memo` (null if latest lacks it) | `TRANSFER, MFS_CASHOUT` | — | `account_id` | all | no | `null` |
| `f.last_reset_method` | latest `event.method` (null if latest lacks it) | `PASSWORD_RESET` | — | `customer.id` | all | no | `null` |
| `f.mins_since_device_change` | mins since latest | `DEVICE_CHANGE` | — | `customer.id` | all | no | `null` |
| `f.mins_since_fail` | mins since latest | `LOGIN` | `event.success is False` | `customer.id` | all | no | `null` |
| `f.mins_since_login` | mins since latest | `LOGIN` | `event.success is True` | `customer.id` | all | no | `null` |
| `f.mins_since_out` | mins since latest | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | all | no | `null` |
| `f.mins_since_reset` | mins since latest | `PASSWORD_RESET` | — | `customer.id` | all | no | `null` |
| `f.mins_since_sim_swap` | mins since latest | `SIM_SWAP` | — | `customer.id` | all | no | `null` |
| `f.new_device` | latest `event.new_device_id` | `DEVICE_CHANGE` | — | `customer.id` | all | no | `null` |
| `f.out_cnt_60m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 60m | no | `0` |
| `f.out_count_{10,15,20,25,30}m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | N m | no | `0` |
| `f.out_new_sum_90m` | sum `event.amount` | `TRANSFER` | `counterparty.first_seen is None` | `account_id` | 90m | no | `0` |
| `f.out_sum_30m_inc` | sum `event.amount` | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 30m | **YES** | `0` |
| `f.out_sum_{15,30,60,90}m` | sum `event.amount` | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | N m | no | `0` |
| `f.payers_60m` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 60m | no | `0` |
| `f.senders_15m` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 15m | **YES** | `0` |
| `f.senders_to_cp_60m` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 60m | **YES** | `0` |
| `f.small_card_10m` | count | `CARD_TXN` | `event.amount <= 100` | `card_id` | 10m | no | `0` |
| `f.tr_max_60m` | max `event.amount` | `TRANSFER` | — | `account_id` | 60m | no | `null` |

---

## 8. Natural-Language Rule Compiler Requirements

- Input: `ruleset` JSON in `SESSION_START` (`config.rules`) or `RULES_UPDATE` (`rules`).
- Output: compiled rules `{id, priority, enabled, when, then: {decision, reason, freeze}, stop}`.
- **Unknown/undefined facts:** If a rule mentions a concept or window NOT in the keyword table (e.g., "risk score", "outgoing payments in the last 5 minutes"), compile its fact name to `"__unknown__.<slug>"` — **NEVER** return `422` and **NEVER** invent/compute a custom feature! At evaluation time, any fact not in the keyword table evaluates as missing (`null`) and is NOT emitted in `facts`.
- **Conventions (§1.7):**
  - Numbers are exact digits (no 50k, no spelling out).
  - Open text values in double quotes, exact case/spacing/Bangla.
  - Boundaries are exact: `>=` ("X or more", "at least X"), `<=` ("X or less", "no more than X"), `>` ("more than X"), `<` ("less than X").
  - Explicit type mismatch wording ("the number 1", "the string \"7000\"") MUST preserve the literal type (`1` as `int`, `"7000"` as `str`)!
  - Lists: `in` ("is one of"), `not_in` ("is none of", even for 1 item), `neq` ("is not equal to" / "is something other than"), `contains_any` ("contains any of these, ignoring case"). Empty list/group explicitly handled.
  - Outcomes: `APPROVE` / `HOLD` / `DECLINE`, reason (`ACCOUNT_TAKEOVER`, `MULE_ACTIVITY`, `SOCIAL_ENGINEERING_SCAM`, `CARD_TESTING`, `DORMANT_REACTIVATION`, `NONE`), `freeze` (true iff "freeze the account" on DECLINE), `stop` (true iff "don't check any further rules", false iff "keep checking the rest").
- **Speed & Reliability:**
  - Cache compiled rules in memory by `sha256(rule.text)`.
  - Compile all enabled uncached rules in parallel / batched with strict JSON schema validation + automatic fallback provider (e.g. Gemini Flash ↔ Groq / OpenRouter) well within the 8s timeout.
