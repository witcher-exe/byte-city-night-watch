# Night Watch — Real-Time Bank Fraud & Ledger Engine

Submission for **Byte City — AI Hackathon (Mission 01: Online Preliminary)**, organized by the **Department of CSE, RUET** (RUET CSE Fest 2K27).

Night Watch enforces live spoken-English fraud rules over messy, out-of-order, duplicated, and concurrent banking event streams while maintaining exact per-session account balances, holds, freezes, and historical window features.

---

## Architecture

Each simulated night (`session_id`) is completely isolated in memory and serialized through a single-worker asynchronous FastAPI service:

- **`app.py`** — FastAPI entrypoint exposing `GET|HEAD /health` and `POST /decide`, managing the shared `httpx.AsyncClient` lifespan, CORS headers, and global exception safety.
- **`validate.py`** — Strict JSON parsing (`utf-8-sig` BOM stripping, non-finite `NaN`/`Infinity` rejection, arbitrary-precision ints) and complete schema validation (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) plus unlisted-field sanitization (`sanitize_event`). Invalid `400` requests never mutate session state or occupy `seq`.
- **`night.py`** — Per-session `Night` state and asynchronous sequence pump handling:
  - Out-of-order event reordering and bounded `config.gap_timeout_ms` (1500 ms) wait loops (excluding actively compiling `inflight` sequences from gap timeouts).
  - Canonical idempotency (`received_at`-agnostic type-strict JSON matching), returning exact cached responses on duplicates or `409 PAYLOAD_MISMATCH` / `409 STALE_SEQ`.
  - Burst serialization for concurrent requests hitting the same account/session.
- **`features.py`** — Whitelisted 36 `event.*` fields, 8 built-in facts (`account.balance`, `txn.hour`, `txn.geo_is_home`, `txn.amount_pct_of_monthly_avg`, `counterparty.*`), and all 49 rolling-window `f.*` features with exact inclusive `[t - W*60, t]` bounds and Rule Language §1.6 null-on-missing-key semantics.
- **`rules.py`** — Strict type-safe AST evaluator (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any` with Unicode NFC normalization, `is_missing`), enabled-rule sorting by `(priority, id)`, live gradable `facts` extraction, and outcome combination.
- **`engine.py`** — 7-step bank decision pipeline: money-in credits, account freeze check, available funds check, live ruleset evaluation, Dhaka-clock hourly hold capacity capping (`HOLD_CAPACITY_EXCEEDED`), permanent account freezes, ledger updates (`INTERNAL` instant vs hold-deferred credits), and `ANALYST_VERDICT` hold resolution / `confirmed_fraud` marking.
- **`compiler.py`** & **`fallback_parser.py`** — Batched natural-English-to-AST compiler mapped strictly to the Night Watch Keyword Table with SHA-256 rule caching, in-flight request deduplication, per-(provider, key, model) HTTP cooldown circuit breaker, hedged multi-provider cascade (Gemini → Groq → OpenRouter), and a deterministic Rule Language §1.7 fallback parser.

---

## Tech Stack

- **Language:** Python 3.12
- **Web Framework:** FastAPI + Starlette
- **ASGI Server:** Uvicorn (`--workers 1` single-process async loop)
- **HTTP Client:** `httpx`
- **Configuration & Testing:** `python-dotenv`, `pytest`, `pytest-asyncio`
- **Deployment:** Render Web Service (Python native runtime / Docker supported via `Dockerfile` & `render.yaml`)

---

## Local Setup & Running

### 1. Install Dependencies
```bash
uv venv --python 3.12
uv pip install -r requirements.txt
# Include dev test dependencies if running tests locally:
uv pip install pytest pytest-asyncio
```

### 2. Configure Environment Variables
Create a local `.env` file (never commit secrets):
```env
# Primary LLM compiler keys (comma-separated keys supported for rotation)
GEMINI_API_KEYS=your_gemini_key_1,your_gemini_key_2
GEMINI_MODELS=gemini-3.5-flash-lite,gemini-3-flash-preview,gemini-3.6-flash,gemma-4-26b-a4b-it,gemini-3.5-flash,gemini-3.8-flash,gemini-4-hydrogen,gemini-3.1-flash-lite

# Optional backup providers
GROQ_API_KEYS=your_groq_key
GROQ_MODELS=openai/gpt-oss-120b,openai/gpt-oss-20b
OPENROUTER_API_KEY=your_openrouter_key
OPENROUTER_MODEL=openai/gpt-oss-120b:free
```

### 3. Run the API Server
```bash
uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1
```
Verify locally:
```bash
curl http://127.0.0.1:8000/health
# {"status":"ok"}
```

### 4. Run Tests & Live Replay
```bash
# Offline unit, validation, ordering, feature, ledger, fallback, and Night 0 tests
uv run pytest -v

# Optional: run live LLM corpus + unseeded Night 0 compilation checks (requires API keys)
RUN_LIVE_LLM_TESTS=1 uv run pytest tests/test_compiler_live.py -v -s

# Replay Night 0 concurrently across K sessions against any deployed URL
uv run python scripts/replay_live.py https://your-service.onrender.com 10
```

---

## AI Tools, Assistants & Models Disclosure

In accordance with the **Byte City Official Rulebook v1.0** (Rules 3.2 & 4.2):

- **AI Coding & Planning Assistants:**
  - **Google Antigravity IDE** — used during development, debugging, and test verification with **Gemini 4 Neon**, **Gemini 4 Carbon**, and **Claude Opus 5.5**.
  - **Anthropic Claude Pro** — used for specification cross-checking and adversarial edge-case review.
- **Runtime AI APIs & Models (Natural-Language Rule Compilation):**
  - **Google Gemini API** — `gemini-3.5-flash-lite`, `gemini-3-flash-preview`, `gemini-3.6-flash`, `gemma-4-26b-a4b-it`, `gemini-3.5-flash`, `gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-3.1-flash-lite`.
  - **Groq API (optional fallback)** — `openai/gpt-oss-120b`, `openai/gpt-oss-20b`.
  - **OpenRouter API (optional fallback)** — `openai/gpt-oss-120b:free`.

---

## Credits & Acknowledgements

- **Problem Specification & Companion Dataset:** Night Watch Problem Statement, Rule Language Specification, and Night 0 fixture provided by **Department of CSE, RUET** (Byte City AI Hackathon, RUET CSE Fest 2K27).
- **Open-Source Libraries:** [FastAPI](https://fastapi.tiangolo.com/), [Starlette](https://www.starlette.io/), [Uvicorn](https://www.uvicorn.org/), [Pydantic](https://docs.pydantic.dev/), [HTTPX](https://www.python-httpx.org/), [python-dotenv](https://github.com/theskumar/python-dotenv), [pytest](https://docs.pytest.org/), and [pytest-asyncio](https://github.com/pytest-dev/pytest-asyncio).
