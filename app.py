"""Night Watch HTTP API entrypoint."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import sys
import time
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import httpx

from compiler import set_http_client
from engine import process_event
from night import Night, ProcessFn
from validate import ValidationError, parse_json_body, validate_event

load_dotenv()

NIGHTS: dict[str, Night] = {}

_PROCESS_FN: ProcessFn = process_event


def set_process_fn(fn: ProcessFn) -> None:
    """Allow tests or engine module to bind the event processor."""
    global _PROCESS_FN
    _PROCESS_FN = fn


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Manage shared HTTP client lifecycle."""
    client = httpx.AsyncClient(timeout=httpx.Timeout(connect=2.5, read=4.2, write=2.5, pool=2.5))
    set_http_client(client)
    try:
        yield
    finally:
        set_http_client(None)
        await client.aclose()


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
    t_recv = time.monotonic()
    arrival_utc = datetime.now(timezone.utc).isoformat()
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

        timing: dict[str, Any] = {}
        status, body = await night.handle(event, _PROCESS_FN, arrival_ts=t_recv, timing_out=timing)
        total_ms = round((time.monotonic() - t_recv) * 1000.0, 1)
        path = str(timing.get("path", "none"))
        queue_ms = timing.get("queue_ms", 0.0)
        compile_ms = timing.get("compile_ms", 0.0)
        process_ms = timing.get("process_ms", 0.0)
        if event["type"] in ("SESSION_START", "RULES_UPDATE") or total_ms >= 200.0:
            print(
                f"[night] sid={session_id} seq={event['seq']} type={event['type']} "
                f"status={status} path={path} arrival={arrival_utc} "
                f"queue_ms={queue_ms} compile_ms={compile_ms} process_ms={process_ms} total_ms={total_ms}",
                file=sys.stderr,
            )
        headers = {
            "X-NW-Arrival-Utc": arrival_utc,
            "X-NW-Path": path,
            "X-NW-Queue-Ms": str(queue_ms),
            "X-NW-Compile-Ms": str(compile_ms),
            "X-NW-Process-Ms": str(process_ms),
            "X-NW-Server-Ms": str(total_ms),
        }
        return JSONResponse(status_code=status, content=body, headers=headers)
    except ValidationError as exc:
        return JSONResponse(status_code=exc.status, content={"error": exc.code})
    except Exception:
        return JSONResponse(status_code=500, content={"error": "INTERNAL"})
