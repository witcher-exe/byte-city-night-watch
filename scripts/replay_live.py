"""Concurrent live replay of Night 0 across K isolated sessions against any deployed BASE_URL.

Usage:
  uv run python scripts/replay_live.py https://your-service.onrender.com [num_sessions]
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import time

import httpx

FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "night0.json"


def _rewrite_session(obj: dict, new_sid: str) -> dict:
    copied = deepcopy(obj)
    copied["session_id"] = new_sid
    return copied


async def _run_session(client: httpx.AsyncClient, base_url: str, deliveries: list[dict], sid: str) -> tuple[list[float], list[str]]:
    latencies: list[float] = []
    errors: list[str] = []

    i = 0
    while i < len(deliveries):
        d = deliveries[i]
        if d["wave"] == "seq":
            ev = _rewrite_session(d["event"], sid)
            t0 = time.monotonic()
            resp = await client.post(f"{base_url}/decide", json=ev)
            latencies.append(time.monotonic() - t0)
            if resp.status_code != d["status"]:
                errors.append(f"{sid} seq={ev['seq']} status={resp.status_code} expected={d['status']} body={resp.text}")
            else:
                got = resp.json()
                exp = d["body"]
                for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                    if k in exp and got.get(k) != exp[k]:
                        errors.append(f"{sid} seq={ev['seq']} {k}: got={got.get(k)} exp={exp[k]}")
            i += 1
        else:
            block_id = d.get("block")
            block = []
            while i < len(deliveries) and deliveries[i]["wave"] == d["wave"] and deliveries[i].get("block") == block_id:
                block.append(deliveries[i])
                i += 1

            async def _send(idx: int, item: dict):
                await asyncio.sleep(idx * 0.03)
                ev = _rewrite_session(item["event"], sid)
                t0 = time.monotonic()
                resp = await client.post(f"{base_url}/decide", json=ev)
                return time.monotonic() - t0, resp, item, ev["seq"]

            results = await asyncio.gather(*(_send(idx, item) for idx, item in enumerate(block)))
            for dt, resp, item, seq in results:
                latencies.append(dt)
                if resp.status_code != item["status"]:
                    errors.append(f"{sid} seq={seq} status={resp.status_code} expected={item['status']} body={resp.text}")
                else:
                    got = resp.json()
                    exp = item["body"]
                    for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                        if k in exp and got.get(k) != exp[k]:
                            errors.append(f"{sid} seq={seq} {k}: got={got.get(k)} exp={exp[k]}")
    return latencies, errors


async def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python scripts/replay_live.py <BASE_URL> [num_sessions=5]")
        return 2
    base_url = sys.argv[1].rstrip("/")
    num_sessions = int(sys.argv[2]) if len(sys.argv) >= 3 else 5

    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    async with httpx.AsyncClient(timeout=30.0) as client:
        t_h = time.monotonic()
        hr = await client.get(f"{base_url}/health")
        print(f"/health -> {hr.status_code} {hr.text} ({time.monotonic() - t_h:.2f}s)")
        if hr.status_code != 200:
            return 1

        run_tag = int(time.time())
        t0 = time.monotonic()
        results = await asyncio.gather(*(
            _run_session(client, base_url, deliveries, f"S-LIVE-{run_tag}-{k}")
            for k in range(num_sessions)
        ))
        total_dt = time.monotonic() - t0

    all_lat: list[float] = []
    all_err: list[str] = []
    for lats, errs in results:
        all_lat.extend(lats)
        all_err.extend(errs)

    all_lat.sort()
    p95 = all_lat[int(0.95 * len(all_lat))] if all_lat else 0.0
    print(f"Sessions: {num_sessions}, Requests: {len(all_lat)}, Total: {total_dt:.2f}s, Max: {max(all_lat):.2f}s, p95: {p95:.2f}s")
    if all_err:
        print("ERRORS:")
        for e in all_err[:20]:
            print(" ", e)
        return 1
    print("ALL MATCHED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
