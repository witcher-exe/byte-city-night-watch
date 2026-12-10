"""Night Watch HTTP API entrypoint."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from validate import ValidationError, parse_json_body, validate_event

load_dotenv()


@dataclass
class _StubNight:
    accounts: dict[str, int] = field(default_factory=dict)


_NIGHTS: dict[str, _StubNight] = {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Manage shared HTTP client lifecycle."""
    yield


app = FastAPI(title="Byte City Night Watch", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.api_route("/health", methods=["GET", "HEAD"])
async def health() -> JSONResponse:
    """Health check endpoint returning HTTP 200 {"status": "ok"}."""
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """Handle one banking night event."""
    try:
        raw = await request.body()
        event = parse_json_body(raw)
        validate_event(event, _NIGHTS)
    except ValidationError as exc:
        return JSONResponse(status_code=exc.status, content={"error": exc.code})
    except Exception:
        return JSONResponse(status_code=500, content={"error": "INTERNAL"})

    if event["type"] == "SESSION_START":
        accounts = {a["account_id"]: a["balance"] for a in event["config"]["accounts"]}
        _NIGHTS.setdefault(event["session_id"], _StubNight(accounts=accounts))

    return JSONResponse(
        status_code=200,
        content={"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []},
    )
