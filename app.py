"""Night Watch HTTP API entrypoint."""

from contextlib import asynccontextmanager
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from night import Night, ProcessFn
from validate import ValidationError, parse_json_body, validate_event

load_dotenv()

NIGHTS: dict[str, Night] = {}


async def _default_process_event(_night: Night, _event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


_PROCESS_FN: ProcessFn = _default_process_event


def set_process_fn(fn: ProcessFn) -> None:
    """Allow tests or engine module to bind the event processor."""
    global _PROCESS_FN
    _PROCESS_FN = fn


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
        validate_event(event, NIGHTS)

        session_id = event["session_id"]
        if event["type"] == "SESSION_START":
            night = NIGHTS.get(session_id)
            if night is None:
                night = Night(session_id=session_id, config=event["config"])
                NIGHTS[session_id] = night
        else:
            night = NIGHTS[session_id]

        status, body = await night.handle(event, _PROCESS_FN)
        return JSONResponse(status_code=status, content=body)
    except ValidationError as exc:
        return JSONResponse(status_code=exc.status, content={"error": exc.code})
    except Exception:
        return JSONResponse(status_code=500, content={"error": "INTERNAL"})
