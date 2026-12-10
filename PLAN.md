# Night Watch — Implementation Plan (Opus, 18:50 BST)

Sources of truth, in priority order: `Night_Watch_Problem_Statement.pdf` (PS), `Night_Watch_Rule_Language.pdf` (RL), `Night_Watch_Night_0.json` (N0). `CONTRACT.md` is our summary of them. **Where CONTRACT.md and this plan disagree, this plan wins** (see §0 errata). Byte City Rulebook v1.0 is the only conduct rulebook.

Hard deadline: submit by **21:45**, form closes **22:00**. After submit: no commits, no redeploys, no env-var edits until **14 Dec 22:00**.

---

## 0. Audit: what CONTRACT.md got wrong or left out (verified against the PDFs)

| # | Problem | Fix |
|---|---|---|
| E1 | It says "43 features". There are **49** `f.*` keywords (agents_90m … tr_max_60m, with `failed_logins_{20,30,45,60}m`, `out_count_{10,15,20,25,30}m`, `out_sum_{15,30,60,90}m` expanded). | `features.py` has all 49 (§5). |
| E2 | It plans to use `orjson`. orjson **cannot parse integers wider than 64 bits**, and RL §1.4 says numbers "may exceed 32 bits" (with no upper bound). | Use stdlib `json` for parsing **and** for responses. Reject `NaN`/`Infinity` (stdlib accepts them by default) with `parse_constant` → `MALFORMED_JSON`. |
| E3 | Gap timer: a RULES_UPDATE that is still compiling (LLM takes 1–5 s) would look like a "missing" seq. Later seqs would time out and skip it. | The gap timer runs **only when `next_seq` has not arrived at all**. A seq that is being processed is `inflight`, not missing (§4). |
| E4 | Payload equality for duplicates. A re-sent duplicate might carry a fresh `received_at` ("no rule and no pipeline step uses it"). | Compare `canon(event minus received_at)` = `json.dumps(obj, sort_keys=True, separators=(",",":"))`. This also keeps types strict (`true`≠`1`≠`1.0`). |
| E5 | Validation the spec guarantees for valid events, and that only an invalid test event could break: `received_at` earlier than `ts` (PS §7.2 "never earlier than ts"), and a money event's `account_id` that doesn't belong to `customer.id` per `config.accounts` (PS §7.4). | Return `400 INVALID_FIELD` for both. This costs nothing: a valid event never triggers it. |
| E6 | Alias trap: the table has **two names that mean the same thing as a natural guess**: `f.failed_25m` (not `failed_logins_25m`), `f.out_cnt_60m` (not `out_count_60m`), `f.card_cnt_5m` / `f.card_count_10m` / `f.card_txn_15m` / `f.card_30m`. An LLM will produce the wrong one. | Post-compile alias map (§6.4). |
| E7 | `event.*` facts: only the 36 event-field keywords **listed in the RL table** are defined. Anything else (`event.seq`, `event.ts`, `event.session_id`, `event.customer` as an object) counts as missing. | `EVENT_FIELDS` whitelist (§5.1). |
| E8 | It doesn't say how matched rules combine. **The PS never defines this explicitly** (see §3.4 for our reading and why). | One function `combine()`, documented and unit-tested, so we can flip it in one place if the teammate's audit disagrees. |
| E9 | Key rule (RL §1.6.3): if the current event has **no value at the feature's key**, the feature is **`null`, not 0**. Example: `f.dev_*` on an `MFS_CASHOUT`, `CARD_TXN` or `BILL_PAY` (they have no `device_id`), or `f.card_*` on a TRANSFER. | Implemented once in the generic feature function (§5.3). |
| E10 | Explanation video (PS §13) is used for tie-break #3. | 2-minute screen recording at 21:35 (§9). |

---

## 1. Hosting decision (final)

- **Render Free Web Service, 1 process, 1 worker**: Singapore region, Python native runtime (no Docker needed). The user's dashboard shows 0/750 free hours used.
- **Why not serverless:** all night state lives in RAM (balances, holds, history, out-of-order buffers, and requests held open for up to 1.5 s). That needs **one long-lived process**. With `--workers 1` a single asyncio loop serializes each night with no locks and no DB.
- **UptimeRobot** pings `GET /health` every 5 min, so the service never spins down (4 days ≈ 96 of 750 hours).
- Supabase and Vercel are **not used**.
- Render settings: Build `pip install -r requirements.txt` · Start `uvicorn app:app --host 0.0.0.0 --port $PORT --workers 1` · Health Check Path `/health` · Env: `PYTHON_VERSION=3.12.8`, `GEMINI_API_KEYS=k1,k2`, `GEMINI_MODELS=<verified ids>`, `GROQ_API_KEY=...` (optional).
- **At freeze:** Render → Settings → Build & Deploy → **Auto-Deploy: Off**, so a stray push can't redeploy.

Known risk we accept: if Render restarts the instance mid-night, that night's in-memory state is lost. Each night is scored on its own (PS §11), so this costs at most one night.

---

## 2. Repo layout (flat; every teammate must be able to explain it)

```
night-watch/                 ← git root (brand-new private repo, created after 18:00)
├── app.py                   FastAPI: GET|HEAD /health, POST /decide, body parsing, error → HTTP
├── validate.py              event schema validation → error code or None
├── night.py                 Night state + ordering/idempotency/gap-timer "pump"
├── engine.py                7-step pipeline, ledger, holds, verdicts, freeze, explanation
├── features.py              8 built-in facts + 49 features (table-driven) + EVENT_FIELDS
├── rules.py                 condition evaluator (strict types) + combine() + facts selection
├── compiler.py              English → compiled rules: prompt, providers, cache, AST validation, aliases
├── requirements.txt         fastapi, uvicorn[standard], httpx  (pytest only in dev)
├── README.md
├── CONTRACT.md / PLAN.md
├── .gitignore               .env, .venv, __pycache__
└── tests/
    ├── fixtures/night0.json         (copy of N0; it's a public release file)
    ├── test_night0.py               offline N0 replay, compiler cache pre-seeded with RL §1.7 ASTs
    ├── test_eval.py                 operator semantics
    ├── test_features.py             windows, keys, include-current, null-vs-0
    ├── test_ledger.py               pipeline steps 1–7, verdicts, freeze, capacity, INTERNAL
    ├── test_ordering.py             OOO, gap skip, STALE, duplicates, mismatch, 400-no-slot, burst, isolation
    ├── test_validation.py           each 400 code
    ├── compiler_corpus.json         English rule → expected AST (written by us/teammate)
    └── test_compiler_live.py        runs corpus against the real LLM (manual, needs keys)
scripts/replay_live.py               replays N0 ×K sessions concurrently against BASE_URL; checks bodies + latency
```

Local dev: `uv venv --python 3.12 && uv pip install fastapi "uvicorn[standard]" httpx pytest pytest-asyncio` · run `uvicorn app:app --reload`.

---

## 3. Request handling (app.py + validate.py)

### 3.1 Parse
1. `raw = await request.body()`. Strip a leading UTF-8 BOM. Ignore `Content-Type`.
2. `json.loads(raw, parse_constant=reject)`. On failure, or if the result is not a `dict` → `400 MALFORMED_JSON`.
3. Wrap everything in try/except. An unexpected exception returns `500 {"error":"INTERNAL"}`, and the night's state must not be half-mutated: compute first, mutate last.

### 3.2 Validation order (each invalid test event has exactly one problem, so order only matters for robustness)
1. Envelope: `session_id` (non-empty str), `seq` (int, not bool, ≥1), `type`, `ts`, `received_at`. Absent or null → `MISSING_FIELD`; wrong type or value → `INVALID_FIELD`.
2. `type` is a str but not one of the 15 types → `UNKNOWN_TYPE` (a non-str type → `INVALID_FIELD`).
3. Timestamps: regex `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$` **and** `datetime.fromisoformat` succeeds → else `INVALID_FIELD`. Then `received_at < ts` → `INVALID_FIELD` (E5).
4. Type fields per PS §7.3/7.4/7.5/7.6 (table in CONTRACT §3). Helpers: `req_str`, `req_int(min)`, `req_bool`, `req_enum`, `req_obj`. `memo` is optional (absent, null or str; anything else → `INVALID_FIELD`). The `counterparty.first_seen` **key must exist**; its value is null or `YYYY-MM-DD` (a valid date). `amount` is an int >0 and not a bool. Customer ints are ≥0. `SESSION_START.config`: timestamps, ints ≥0, `accounts` as a list of `{account_id:str, customer_id:str, balance:int≥0}`, `rules` as an object (the ruleset itself is never validated, RL §1.1).
5. Session: a non-`SESSION_START` event whose `session_id` is unknown → `UNKNOWN_SESSION`.
6. Accounts (money events): `account_id` is not in config → `UNKNOWN_ACCOUNT`. An `INTERNAL` transfer whose `counterparty.account_id` is not in config → `UNKNOWN_ACCOUNT`. `account_id` is in config but its `customer_id != customer.id` → `INVALID_FIELD` (E5).
7. Only now go to the ordering layer (§4), which can return 409s.

A 400 **never touches state** and never takes a seq.

### 3.3 Responses
- Non-money event: `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`
- Money event: decision, reason_codes, matched_rules, actions, `balance_after`, `explanation`, plus `facts` **only if it reached step 4**.
- Errors: `{"error":"CODE"}` with status 400 / 409 / 422.

### 3.4 Combining matched rules (E8, our reading)
- The PS says "matched_rules: rule ids in evaluation order", "reason_codes: from the matched rules … order matters", and step 6 says "any matched DECLINE rule has freeze". The last one implies several matched rules with different decisions can coexist and a final decision is derived from them.
- **decision** = the most severe matched decision, `DECLINE > HOLD > APPROVE`.
- **reason_codes** = the distinct reasons of all matched rules, in evaluation order, with `NONE` dropped. If nothing is left → `["NONE"]`.
- No rule matched → `decision = default.decision`, `reason_codes = [default.reason]`.
- `stop`: a **matching** stop rule ends evaluation (it is included in matched_rules). A non-matching stop rule has no effect.
- Evaluation order: enabled rules sorted by `(priority, id)`. Python `str` comparison is code-point order ✔.

---

## 4. Ordering, idempotency, out-of-order (night.py) — the core of 39 marks (Concurrency 12 + OOO 12 + Idempotency 9 + Isolation 6)

```python
class Night:
    config, accounts(balances), frozen:set, holds:{seq:(acct,amount,internal_to|None)}
    hold_used:{(date,hour):int}, fraud_payees:set, bene_adds, history:list[Event]
    ruleset_compiled, ruleset_default, live_rule_facts:set
    next_seq = 1
    results  = {}   # seq -> (canon, status, body)       processed (200 or 422)
    pending  = {}   # seq -> (canon, event, future)      arrived, waiting for its turn
    inflight = None # (seq, canon, future) being processed right now (may await the LLM)
    skipped  = set()
    arrival  = asyncio.Event()
    pumping  = False
```

**Handler (after validation passes):**
```
canon = canon(event without received_at)
if seq in results:   same canon → return stored (status, body); else 409 PAYLOAD_MISMATCH
if seq is inflight or in pending: same canon → await that same future; else 409 PAYLOAD_MISMATCH
if seq in skipped or seq < next_seq: 409 STALE_SEQ
fut = new future; pending[seq] = (canon, event, fut); arrival.set(); ensure_pump(night)
return await fut
```

**Pump (one per night, never two at once):**
```
gap_since = None
loop:
  if next_seq in pending:
      move it to inflight; result = await process(event)     # only SESSION_START/RULES_UPDATE really await
      results[seq] = (canon, *result); fut.set_result(result)
      inflight = None; next_seq += 1; gap_since = None; continue
  if pending:                                    # something later is waiting and next_seq hasn't arrived
      gap_since = gap_since or monotonic()
      remaining = gap_since + gap_timeout_ms/1000 - monotonic()
      if remaining <= 0:
          m = min(pending); skipped |= set(range(next_seq, m)); next_seq = m; gap_since = None; continue
      arrival.clear(); try: await wait_for(arrival.wait(), remaining) except Timeout: pass
      continue
  break   # nothing pending → pump exits (pumping=False in finally)
```
- When it gives up, it skips **every** missing seq up to the lowest waiting one at once. That keeps the worst-case wait at about 1.5 s, which is far under 8 s.
- `SESSION_START`: a new session creates the `Night` from `config` **at arrival** (so duplicates find it), then goes through the same handler with seq 1.
- Its `process` compiles the rules. If that fails it returns 422, the night keeps config and accounts, and every step-4 event gets the default.
- Isolation: `nights: dict[session_id, Night]`. The compiled-rule cache is global and keyed by rule text, which is safe because compiling is a pure function of the text.
- Burst of 30 on one account: the requests are buffered and drained strictly by seq. Each `process()` for a money event is synchronous with no `await`, so it is atomic.

---

## 5. Facts & features (features.py) — 18 marks

### 5.1 Event fields (only these 36; others are missing)
`type, amount, account_id, customer.{id,segment,age_band,account_age_days,last_active_days,avg_monthly_out,home_geo}, geo, device_id, rail, memo, counterparty.{account_id,bank,name,first_seen}, agent_id, card_id, merchant.{id,category,country}, entry_mode, biller_category, source, source_country, success, old_device_id, new_device_id, method, beneficiary.{account_id,bank,name}, ref_seq, verdict` (each prefixed `event.`). Dotted lookup: missing or null → missing. `""` is present. **Never echoed in `facts`.**

### 5.2 Built-in facts (money-out only; step 4 only runs for money-out)
- `account.balance` = available balance just before this event.
- `txn.hour` = `int(ts[11:13])` (ts is always +06:00).
- `txn.geo_is_home` = `geo == customer.home_geo`, only if the event has `geo` (TRANSFER, MFS_CASHOUT); otherwise missing.
- `txn.amount_pct_of_monthly_avg` = `amount*100 // max(1, avg_monthly_out)`.
- TRANSFER only:
  - `counterparty.is_new` = `first_seen is None`.
  - `counterparty.first_seen_days` = `(date(ts[:10]) - date(first_seen)).days`, or missing if first_seen is null.
  - `counterparty.confirmed_fraud` = `cp.account_id in night.fraud_payees`.
  - `counterparty.mins_since_beneficiary_add` = `(t - latest BENEFICIARY_ADD of same customer.id with beneficiary.account_id == cp.account_id) // 60`, or missing.

### 5.3 Features: one generic function + a spec table
`SPEC[name] = (agg, field, types, filt, key, window_min|None, include_current, empty)`

```
cur = get(event, key);  if cur is None → return None            # E9
cands = [e for e in history                                       # history = processed events in seq order (all decisions, all types)
         if e.type in types and same(get(e,key), cur)             # same(): type(a) is type(b) and a == b
         and (window is None or t - window*60 <= e.t <= t) and filt(e)]
if include_current and event.type in types and filt(event): cands.append(event)
count → len(cands) | sum → Σ int amounts (skip absent) else 0 | max → max or None
distinct → len({(type(v).__name__, repr(v)) for v in values if v is not None})
latest → get(cands[-1], field) if cands else None | mins_since → (t - cands[-1].t)//60 if cands else None
```
`OUT = {TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY}`, `FAIL = success is False`, `OK = success is True`.

| name | agg(field) | types | filt | key | W | cur |
|---|---|---|---|---|---|---|
| agents_90m | distinct(agent_id) | MFS_CASHOUT | – | account_id | 90 | ✔ |
| bills_20m | count | BILL_PAY | – | account_id | 20 | |
| card_30m / card_cnt_5m / card_count_10m / card_txn_15m | count | CARD_TXN | – | card_id | 30/5/10/15 | |
| card_max_120m | max(amount) | CARD_TXN | – | card_id | 120 | ✔ |
| card_max_30m | max(amount) | CARD_TXN | – | card_id | 30 | |
| cash_count_60m | count | MFS_CASHOUT | – | customer.id | 60 | |
| cash_max_45m | max(amount) | MFS_CASHOUT | – | account_id | 45 | |
| cashouts_10m | count | MFS_CASHOUT | – | account_id | 10 | |
| cp_senders_30m | distinct(account_id) | TRANSFER | – | counterparty.account_id | 30 | ✔ |
| cust_amt_60m | sum(amount) | TRANSFER, LOGIN | – | customer.id | 60 | |
| dev_big_60m | count | TRANSFER, MFS_CASHOUT | amount ≥ 10000 | device_id | 60 | |
| dev_fail_30m | count | LOGIN | FAIL | device_id | 30 | |
| dev_people_60m | distinct(customer.id) | LOGIN, TRANSFER | – | device_id | 60 | |
| devices_60m | distinct(device_id) | LOGIN | – | customer.id | 60 | |
| failed_25m, failed_logins_{20,30,45,60}m | count | LOGIN | FAIL | customer.id | N | |
| last_memo | latest(memo) | TRANSFER | – | account_id | all | |
| last_out_memo | latest(memo) | TRANSFER, MFS_CASHOUT | – | account_id | all | |
| last_reset_method | latest(method) | PASSWORD_RESET | – | customer.id | all | |
| mins_since_device_change | mins_since | DEVICE_CHANGE | – | customer.id | all | |
| mins_since_fail / mins_since_login | mins_since | LOGIN | FAIL / OK | customer.id | all | |
| mins_since_out | mins_since | OUT | – | account_id | all | |
| mins_since_reset | mins_since | PASSWORD_RESET | – | customer.id | all | |
| mins_since_sim_swap | mins_since | SIM_SWAP | – | customer.id | all | |
| new_device | latest(new_device_id) | DEVICE_CHANGE | – | customer.id | all | |
| out_cnt_60m, out_count_{10,15,20,25,30}m | count | OUT | – | account_id | N | |
| out_new_sum_90m | sum(amount) | TRANSFER | first_seen missing/null | account_id | 90 | |
| out_sum_30m_inc | sum(amount) | OUT | – | account_id | 30 | ✔ |
| out_sum_{15,30,60,90}m | sum(amount) | OUT | – | account_id | N | |
| payers_60m | distinct(account_id) | TRANSFER | – | counterparty.account_id | 60 | |
| senders_15m / senders_to_cp_60m | distinct(account_id) | TRANSFER | – | counterparty.account_id | 15/60 | ✔ |
| small_card_10m | count | CARD_TXN | amount ≤ 100 | card_id | 10 | |
| tr_max_60m | max(amount) | TRANSFER | – | account_id | 60 | |

Empty value: counts/sums/distinct → `0`; max/latest/mins_since → `null`. Event times are parsed once into epoch seconds.

### 5.4 `facts` in the response
`live_rule_facts` = every leaf `fact` of every **enabled** compiled rule that is a built-in or `f.*` keyword (not `event.*`, not unknown). This is computed once per ruleset. Facts are computed for every name in it, **even for rules not reached because of a stop**. `{}` if empty.

---

## 6. Rule compiler (compiler.py) — drives Rule engine 14 + Consequences 12 + most of Facts 18

### 6.1 Flow per SESSION_START / RULES_UPDATE
1. Take the **enabled** rules only (disabled ones are "skipped completely", so don't compile them).
2. Look up each text in `CACHE[sha256(text)]`. The uncached ones are sent in **one batched LLM call** as a list of `{id, text}`. Batches over 8 rules are split into 2 parallel calls.
3. Provider cascade with a hard deadline of **6.0 s** from request arrival:
   - Primary: Gemini model A (key 1).
   - If there's no valid answer after 2.5 s, or an error / 429 / invalid JSON, fire a **hedge** at Gemini model B (key 2 if present), then Groq.
   - The first valid answer wins.
4. Validate (§6.3) and alias (§6.4), then store in the cache and build the ruleset.
5. Anything still uncompiled at the deadline → **422 COMPILATION_FAILED**. The night continues per RL §1.8.

### 6.2 Prompt (system part is built once and cached; user part = JSON list of rules)
Contents, condensed from the RL. Copy **meanings verbatim** from the PDF table:
- The grammar (condition forms, operators, and the compiled rule shape).
- All of §1.7 conventions:
  - Boundaries: "X or more"/"at least" → `gte`; "X or less"/"no more than" → `lte`; "more than" → `gt`; "less than" → `lt`.
  - "is one of" → `in`; "is none of" → `not_in`, even for one element.
  - "is not equal to"/"something other than" → `neq`; "it is not the case that …" → `not` over the whole group.
  - "is missing or null" → `is_missing`; contains-any-ignoring-case → `contains_any`.
  - Empty lists and groups are said explicitly → `in []`, `{"all":[]}`.
  - Typed literals: "the number 1" → `1`, `the string "7000"` → `"7000"`.
  - Quoted values are copied byte-exact, Bangla included.
  - Plain-word enums: "elderly" → `ELDERLY`, "aged 60 or more" → `60+` on `event.customer.age_band`, "sent by RTGS" → `event.rail eq "RTGS"`.
- Outcome words → decision/reason/freeze/stop. Freeze is true only if "freeze the account" is said. Stop is always said.
- The **full keyword table**: 36 event fields, 8 built-ins, 49 features. Each feature has a one-line meaning stating its types, key, window, whether the current event counts, and its filter.
- **Hard rules for the LLM:**
  - Use only keywords from the table.
  - If a phrase names something the table does not define (e.g. "risk score", or a window the table lacks such as outgoing payments "in the 5 minutes before"), use `"fact":"__unknown__"`. **Never** substitute the nearest window.
  - "The payee is new / never paid before" → `counterparty.is_new eq true`. "The amount" → `event.amount`. "The balance" → `account.balance`.
  - Pick the include-current vs exclude-current feature by the wording.
  - Output JSON only: `{"rules":[{"id","when","then":{"decision","reason","freeze"},"stop"}]}`.
- Few-shot: the RL §1.7 P-03 example (both texts → the given ASTs), plus 2–3 short examples covering `not`, `is_missing`, `contains_any`, typed literals and an unknown fact.

Gemini REST: `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` with header `x-goog-api-key`. Body: `systemInstruction` and `contents`, plus `generationConfig: {temperature: 0, responseMimeType: "application/json"}` and low thinking. **The Orchestrator must verify the exact model ids and the thinking-config field via the `gemini-api` docs MCP / ListModels before coding.**

Candidates from the user's screenshot: `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-4-hydrogen`. Pick the most accurate one on the corpus (§8) that answers in under ~3 s. Ignore `thought` parts in the response.

Groq (backup): OpenAI-compatible `/openai/v1/chat/completions`, `openai/gpt-oss-120b`, `response_format: json_object`. Note the 8k TPM limit, so it's for fallback only.

Shared `httpx.AsyncClient` (HTTP/2 off is fine), created at startup.

### 6.3 AST validation (structure only, never semantics)
- `decision` ∈ {APPROVE, HOLD, DECLINE}; `reason` ∈ the 6 fraud families + NONE.
- `freeze`/`stop` are bools; force `freeze=False` unless the decision is DECLINE.
- `when` is recursively `{fact,op,value}` | `{all:[…]}` | `{any:[…]}` | `{not:c}`, depth ≤ 8.
- `op` must be one of the 10 operators.
- Every id returned matches an id sent.
- Floats with an integral value (e.g. `50000.0`) → int.
- **Do not** reject a `gt` with a string value: a rule may say "the string \"7000\"" on purpose.

### 6.4 Alias map (E6), applied to leaf facts after validation
`f.failed_logins_25m→f.failed_25m`, `f.out_count_60m→f.out_cnt_60m`, `f.out_cnt_{10,15,20,25,30}m→f.out_count_{N}m`, `f.card_count_5m|f.card_cnt_5m→f.card_cnt_5m`, `f.card_cnt_10m→f.card_count_10m`, `f.card_count_15m|f.card_cnt_15m→f.card_txn_15m`, `f.card_count_30m|f.card_cnt_30m→f.card_30m`.

Any other name not in the table stays as is. It evaluates as missing and is never echoed in facts.

---

## 7. Evaluator & pipeline (rules.py + engine.py)

### 7.1 `leaf(fact_value, op, v)` — must never raise
- `is_missing` → `fact is None`.
- Fact is None → `False`.
- `eq`/`neq`: `same_type(a,b)` is required, else `False` (`neq` included). `same_type` treats bool and int as different, and str only equals str.
- `gt..lte`: both are `int` and **not bool**.
- `in`/`not_in`: `v` must be a list. Membership uses strict typed equality. Empty list: `in` → False, `not_in` → True.
- `contains_any`: the fact must be a str and `v` a list. Elements that aren't str are ignored (if *all* are non-str → False). NFC + lower on both sides, substring test. `""` matches.

### 7.2 Pipeline (PS §10.2), money events only
1. **Money-in:** credit, then `APPROVE`/`["NONE"]`/`[]`/`[]`, balance_after, explanation. No facts. Credit even if the account is frozen.
2. **Frozen** → `DECLINE` `["ACCOUNT_FROZEN"]`.
3. **Funds:** `available < amount` → `DECLINE` `["INSUFFICIENT_FUNDS"]`. No facts for steps 2–3.
4. **Rules:** compute facts, evaluate, `combine()` (§3.4).
5. **Capacity:** if HOLD and `hold_used[(date,hour of ts)] >= hold_capacity_per_hour` → `APPROVE` `["HOLD_CAPACITY_EXCEEDED"]`, matched_rules unchanged, nothing consumed. Else `hold_used += 1` (it never comes back).
6. **Freeze:** if the final decision is DECLINE and any matched rule with decision DECLINE has freeze → `actions=[{"type":"FREEZE","account_id":acct}]`, add to `frozen`.
7. **Apply:**
   - APPROVE: `bal[acct] -= amt`; INTERNAL also `bal[cp] += amt`.
   - HOLD: `bal[acct] -= amt`, `holds[seq] = (acct, amt, cp if INTERNAL else None)`.
   - DECLINE: nothing.
   - `balance_after = bal[acct]`.

**ANALYST_VERDICT:** `h = holds.pop(ref_seq, None)` (an open hold only).
- FRAUD: `bal[h.acct] += amt`.
- LEGIT: if `h.internal_to`, `bal[to] += amt`.
- Separately, if the verdict is FRAUD and `ref_seq` is in `results` and that event was a TRANSFER → `fraud_payees.add(cp.account_id)`. This applies whatever the decision was. A repeat does nothing.
- Then ACK.

Every processed valid event (non-money, money, 422 included) is appended to `history` after its processing.

**explanation** = `"{DECISION} by {rule ids or 'default'/'pipeline'} ({reasons}); facts: k=v, ..."` (format of N0; not scored).

---

## 8. Tests & verification (what "done" means)

| Test | Must prove |
|---|---|
| test_night0 (offline) | Pre-seed `CACHE` with the 3 texts → RL §1.7 ASTs. Replay N0 via `httpx.ASGITransport`: `seq` waves sequential, the `ooo` block sent concurrently in file order with a 30 ms stagger. **Every status and body matches exactly, `explanation` ignored.** |
| test_eval | Every row of §7.1, including `eq 1` vs `true`, neq/not_in on missing → False, `not` of missing → True, empty all/any, NFC/case contains_any, `""` element, a big int (2**70). |
| test_features | Inclusive window edges (exactly W·60 s ago counts, W·60+1 doesn't), include-current features, key-missing → null (dev_* on CARD_TXN), distinct types, latest-has-no-memo → null, history spanning a RULES_UPDATE, a declined event still counted. |
| test_ledger | Steps 1–7. Capacity 0 → every HOLD becomes APPROVE+HOLD_CAPACITY_EXCEEDED and debits. Frozen account still credited. INTERNAL approve/hold/LEGIT/FRAUD. Verdict on non-hold, twice, or future seq → no money effect. FRAUD verdict on a declined transfer → confirmed_fraud true on the next transfer. |
| test_ordering | [4,3] wave. Dropped 3 → 4 processed after about 1.5 s, late 3 → `409 STALE_SEQ`. Duplicate after a rules change → same old body. Same seq, different amount → `409 PAYLOAD_MISMATCH`. Duplicate while pending → same answer. A 400 at seq k then a valid seq k → processed normally. 30 concurrent money events on one account → balances exact, all < 8 s. Two sessions interleaved → isolated. RULES_UPDATE compile delayed 3 s (mock) → later seqs wait, nothing is skipped (E3). |
| test_validation | One case per code, plus the BOM body, a missing Content-Type, `NaN`, `[]`, `true` as an amount, `"100"` as an amount, `0` as an amount, a bad date, a missing `first_seen` key, an unknown rail, an INTERNAL transfer to an X- account. |
| test_compiler_live + compiler_corpus.json | ≥20 hand-written English rules covering every §1.7 convention, alias traps and unknown facts → **≥95% exact AST match** before freezing the model choice. |
| scripts/replay_live.py | Against the **Render URL**: N0 ×10 concurrent sessions (renamed `S-014-k`) → all bodies correct, p95 < 1 s for non-compile events, compile < 6 s. |

---

## 9. Timeline (now 18:52) — build order = vertical slices, commit after each

| Time | Slice (Orchestrator / Carbon High) | Commit |
|---|---|---|
| 18:55–19:10 | `gh repo create <name> --private`. `app.py` with `/health` (GET+HEAD) and a `/decide` stub. requirements.txt, .gitignore, then push. **Create the Render service** and confirm the public `/health` returns 200. Set up UptimeRobot. | c1 "health + deploy" |
| 19:10–19:35 | validate.py + app.py error mapping + test_validation | c2 |
| 19:35–20:00 | night.py ordering/pump + engine.py non-money ACK path + test_ordering (rules stubbed) | c3 |
| 20:00–20:25 | features.py (spec table) + rules.py evaluator + engine pipeline/ledger/verdicts + test_eval/test_features/test_ledger | c4 |
| 20:25–20:50 | compiler.py (prompt, Gemini + hedge + Groq, cache, validation, aliases) + test_night0 offline **green**. Set env keys on Render, redeploy, replay N0 live. | c5 |
| 20:50–21:10 | Run the compiler corpus, pick the model, fix prompt misses. replay_live ×10. | c6 |
| 21:10–21:30 | **Opus audit**: diff the code against PS/RL line by line, fix, re-run all tests + replay_live. | c7 |
| 21:30–21:40 | README.md (setup, stack, architecture, AI tools disclosure, credits). Final push → wait for Render "Live" on that exact commit → replay_live once more → **Auto-Deploy OFF**. Record a 2-min explanation video. | c8 FINAL |
| 21:40–21:45 | Team leader submits: base URL, repo link, `git rev-parse HEAD`, video. **FREEZE.** | — |
| after 22:00 | Make the repo public (or share it with the organizer account). Nothing else. Walk the teammate through the code. | — |

**Cut list if behind** (drop in this order): Groq fallback → split batches → hedging (keep a sequential retry instead) → test_features edge rows. **Never cut:** ordering/idempotency, ledger, validation, Night 0 passing live.

---

## 10. Parallel work for the teammate (Claude Pro, browser), starting now
1. Read the PS + RL PDFs. Reply on §3.4 (`combine()`): do they read decision/reason_codes the same way?
2. Write `compiler_corpus.json`: about 20–25 English rules in the desk's style (RL §1.7) **with the expected compiled AST**. Cover:
   - every boundary word, `in`/`not_in` (one-element list), `neq`;
   - "it is not the case that…", "is missing or null", contains-any with Bangla;
   - "the number 1" on a boolean fact, the string "7000";
   - an empty list and an empty group;
   - the alias traps (`failed_25m`, `out_cnt_60m`, `card_txn_15m`, `senders_15m` vs `payers_60m`);
   - an undefined window ("in the 5 minutes before") → unknown;
   - "risk score" → unknown;
   - outcome first vs outcome last, and freeze/no-freeze.
3. Get a second free Gemini API key from their own Google account (double the RPM) and send it privately (never in git).

## 11. Non-negotiables (from the Byte City rulebook + PS)
- No code written before 18:00. No code copied from earlier repos.
- The repo is private during the round and public/shared after 22:00.
- Regular commits.
- README discloses **every** AI tool: Antigravity (Gemini 4 Neon, Claude Opus 5.5, Orchestrator / Gemini 4 Carbon), the teammate's Claude Pro, and the runtime Gemini API models + Groq model if used. Credit FastAPI, Uvicorn, httpx and pytest.
- API keys live only in Render env vars and a local `.env` (gitignored).
- **After submit: zero commits, zero redeploys, zero env-var edits until 14 Dec 22:00.** Keep UptimeRobot running.
