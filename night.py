"""Per-session Night state, ordering, out-of-order buffer, gap timeout, and idempotency."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
import json
import time
from typing import Any

from validate import sanitize_event

ProcessFn = Callable[["Night", dict[str, Any]], Awaitable[tuple[int, dict[str, Any]]]]


def canon_event(event: dict[str, Any]) -> str:
    """Canonical JSON string of schema-listed fields excluding received_at."""
    cleaned = sanitize_event(event)
    payload = {k: v for k, v in cleaned.items() if k != "received_at"}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def parse_ts_epoch(ts: str) -> int:
    """Parse YYYY-MM-DDTHH:MM:SS+06:00 into whole integer epoch seconds."""
    return int(datetime.fromisoformat(ts).timestamp())


class Night:
    """Isolated runtime state and sequential event pump for one simulated night."""

    def __init__(self, session_id: str, config: dict[str, Any]) -> None:
        self.session_id = session_id
        self.config = config
        self.hold_capacity_per_hour: int = config["hold_capacity_per_hour"]
        self.gap_timeout_ms: int = config["gap_timeout_ms"]

        # Account balances: available balance = opening + credits - approved debits - open holds
        self.accounts: dict[str, int] = {
            acc["account_id"]: acc["balance"] for acc in config["accounts"]
        }
        self.frozen: set[str] = set()
        # open holds: seq -> (account_id, amount, internal_to_account_id | None)
        self.holds: dict[int, tuple[str, int, str | None]] = {}
        # (dhaka_date_str, hour_int) -> final HOLDs count
        self.hold_used: dict[tuple[str, int], int] = {}
        self.fraud_payees: set[str] = set()

        # Processed history (valid, non-duplicate events processed in seq order)
        self.history: list[dict[str, Any]] = []
        # Fast tracking for counterparty.mins_since_beneficiary_add: (customer_id, bene_acct) -> latest epoch_s
        self.bene_adds: dict[tuple[str, str], int] = {}
        # Track processed TRANSFER payloads by seq for ANALYST_VERDICT confirmed_fraud marking
        self.processed_transfers: dict[int, str] = {}

        # Live ruleset state
        rules_obj = config.get("rules", {})
        default_obj = rules_obj.get("default") or {}
        self.ruleset_default: dict[str, str] = {
            "decision": default_obj.get("decision", "APPROVE"),
            "reason": default_obj.get("reason", "NONE"),
        }
        self.ruleset_compiled: list[dict[str, Any]] = []
        self.live_rule_facts: list[str] = []

        # Ordering & idempotency state
        self.next_seq: int = 1
        self.results: dict[int, tuple[str, int, dict[str, Any]]] = {}
        self.pending: dict[int, tuple[str, dict[str, Any], asyncio.Future[tuple[int, dict[str, Any]]], float, float]] = {}
        self.inflight: tuple[int, str, asyncio.Future[tuple[int, dict[str, Any]]]] | None = None
        self.skipped: set[int] = set()
        self.arrival: asyncio.Event = asyncio.Event()
        self._pump_task: asyncio.Task[None] | None = None

    async def handle(
        self,
        event: dict[str, Any],
        process_fn: ProcessFn,
        *,
        arrival_ts: float | None = None,
        timing_out: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Handle a validated event with idempotency, OOO buffering, gap skips, and shared deadline."""
        t0 = arrival_ts if arrival_ts is not None else time.monotonic()
        req_deadline = t0 + 6.0
        seq: int = event["seq"]
        canon = canon_event(event)

        if seq in self.results:
            stored_canon, status, body = self.results[seq]
            if canon == stored_canon:
                if timing_out is not None:
                    timing_out["path"] = "duplicate"
                    timing_out["queue_ms"] = 0.0
                    timing_out["compile_ms"] = 0.0
                return status, body
            return 409, {"error": "PAYLOAD_MISMATCH"}

        if self.inflight is not None and self.inflight[0] == seq:
            _, inf_canon, inf_fut = self.inflight
            if canon == inf_canon:
                res = await asyncio.shield(inf_fut)
                if timing_out is not None:
                    timing_out["path"] = "dup_inflight"
                    timing_out["queue_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
                return res
            return 409, {"error": "PAYLOAD_MISMATCH"}

        if seq in self.pending:
            pend_canon, _, pend_fut, _, _ = self.pending[seq]
            if canon == pend_canon:
                res = await asyncio.shield(pend_fut)
                if timing_out is not None:
                    timing_out["path"] = "dup_pending"
                    timing_out["queue_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
                return res
            return 409, {"error": "PAYLOAD_MISMATCH"}

        if seq in self.skipped or seq < self.next_seq:
            return 409, {"error": "STALE_SEQ"}

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[int, dict[str, Any]]] = loop.create_future()
        self.pending[seq] = (canon, event, fut, t0, req_deadline)
        self.arrival.set()
        self._ensure_pump(process_fn)
        status, body = await asyncio.shield(fut)
        if timing_out is not None and hasattr(fut, "_nw_meta"):
            timing_out.update(fut._nw_meta)  # type: ignore[attr-defined]
        return status, body

    def _ensure_pump(self, process_fn: ProcessFn) -> None:
        if self._pump_task is None or self._pump_task.done():
            self._pump_task = asyncio.create_task(self._run_pump(process_fn))

    async def _run_pump(self, process_fn: ProcessFn) -> None:
        gap_since: float | None = None
        timeout_sec = self.gap_timeout_ms / 1000.0
        try:
            while True:
                if self.next_seq in self.pending:
                    canon, event, fut, req_arrival, req_deadline = self.pending.pop(self.next_seq)
                    seq = self.next_seq
                    self.inflight = (seq, canon, fut)
                    gap_since = None
                    exec_start = time.monotonic()
                    queue_ms = round((exec_start - req_arrival) * 1000.0, 1)
                    compile_deadline = min(req_deadline, exec_start + 4.0)
                    meta: dict[str, Any] = {"queue_ms": queue_ms, "compile_ms": 0.0, "process_ms": 0.0, "path": "none"}
                    try:
                        if getattr(process_fn, "__accepts_meta__", False):
                            status, body = await process_fn(
                                self, event, compile_deadline=compile_deadline, meta_out=meta
                            )  # type: ignore[call-arg]
                        else:
                            status, body = await process_fn(self, event)
                        meta["process_ms"] = round((time.monotonic() - exec_start) * 1000.0, 1)
                        self.results[seq] = (canon, status, body)
                        fut._nw_meta = meta  # type: ignore[attr-defined]
                        if not fut.done():
                            fut.set_result((status, body))
                    except Exception:
                        if not fut.done():
                            fut.set_result((500, {"error": "INTERNAL"}))
                    finally:
                        self.inflight = None
                        self.next_seq += 1
                    continue

                if self.pending:
                    if gap_since is None:
                        gap_since = time.monotonic()
                    remaining = gap_since + timeout_sec - time.monotonic()
                    if remaining <= 0:
                        min_wait = min(self.pending)
                        self.skipped.update(range(self.next_seq, min_wait))
                        self.next_seq = min_wait
                        gap_since = None
                        continue
                    self.arrival.clear()
                    # Re-check after clear to avoid lost wakeup
                    if self.next_seq in self.pending:
                        continue
                    try:
                        await asyncio.wait_for(self.arrival.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
                    continue

                break
        finally:
            self._pump_task = None
            if self.pending:
                self._ensure_pump(process_fn)
