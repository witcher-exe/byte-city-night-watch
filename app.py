"""Night Watch HTTP API entrypoint."""

from contextlib import asynccontextmanager
import os

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

load_dotenv()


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
    _ = await request.body()
    return JSONResponse(
        status_code=200,
        content={"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []},
    )
