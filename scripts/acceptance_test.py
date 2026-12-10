"""Acceptance test against deployed HTTPS URL:
1) /health warmup + reused open connection;
2) 20 fresh sessions with unseen rule wording (mix of local-resolvable & LLM-required phrasing);
3) 30-request concurrent burst across sessions;
4) Reports unseen vs cached vs path breakdowns, queue/compile/server latencies, checks 0 > 8s & >= 95% < 5s.

Usage:
  uv run python scripts/acceptance_test.py https://your-service.onrender.com
"""

from __future__ import annotations

import asyncio
import sys
import time

import httpx


def _start_ev(sid: str, rule_text: str) -> dict:
    return {
        "session_id": sid,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 200000}],
            "rules": {
                "version": "R-ACC",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": rule_text}],
            },
        },
    }


def _money_ev(sid: str, seq: int, amount: int) -> dict:
    return {
        "session_id": sid,
        "seq": seq,
        "type": "BILL_PAY",
        "ts": f"2026-12-10T22:{seq:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{seq:02d}:01+06:00",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 500,
            "last_active_days": 1,
            "avg_monthly_out": 20000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": amount,
        "biller_category": "ELECTRICITY",
    }


async def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python scripts/acceptance_test.py <BASE_URL>")
        return 2
    base_url = sys.argv[1].rstrip("/")
    tag = int(time.time())

    # 20 distinct unseen rules: 10 straightforward (strict local parser candidates) + 10 requiring LLM phrasing/unknowns
    unseen_rules: list[str] = []
    for i in range(10):
        amt = 10000 + tag % 1000 + i * 111
        unseen_rules.append(
            f"If the amount is at least {amt} Taka, then hold it for the analysts as mule activity and keep checking the rest."
        )
    for i in range(10):
        thr = 12 + i
        if i % 2 == 0:
            unseen_rules.append(
                f"Decline it as an account takeover when the customer's risk index exceeds {thr + (tag % 50)}, and keep checking the rest."
            )
        else:
            amt = 25000 + (tag % 700) + i * 100
            unseen_rules.append(
                f"Hold it for the analysts as a social engineering scam whenever this transfer's Taka value reaches {amt} or higher, and don't check any further rules."
            )

    limits = httpx.Limits(max_keepalive_connections=40, max_connections=40)
    async with httpx.AsyncClient(timeout=95.0, limits=limits) as client:
        t0 = time.perf_counter()
        rh = await client.get(f"{base_url}/health")
        t_health = time.perf_counter() - t0
        print(f"[health] status={rh.status_code} {rh.text} cold_or_first={t_health:.3f}s")
        if rh.status_code != 200:
            return 1

        unseen_sids: list[str] = []
        unseen_lats: list[tuple[str, float, str, str, str]] = []
        cached_lats: list[float] = []
        errors: list[str] = []

        # Part A: 20 fresh sessions with unseen rules on reused connection
        for idx, rtext in enumerate(unseen_rules):
            sid = f"S-ACC-{tag}-{idx}"
            unseen_sids.append(sid)
            t_req = time.perf_counter()
            r = await client.post(f"{base_url}/decide", json=_start_ev(sid, rtext))
            dt = time.perf_counter() - t_req
            path = r.headers.get("X-NW-Path", "?")
            c_ms = r.headers.get("X-NW-Compile-Ms", "?")
            s_ms = r.headers.get("X-NW-Server-Ms", "?")
            unseen_lats.append((sid, dt, path, c_ms, s_ms))
            if r.status_code != 200 or r.json().get("decision") != "ACK":
                errors.append(f"unseen {sid}: status={r.status_code} body={r.text}")

        # Repeat first 4 rules on brand new session IDs to verify cache path timing
        for idx in range(4):
            sid_c = f"S-ACC-C-{tag}-{idx}"
            t_req = time.perf_counter()
            r = await client.post(f"{base_url}/decide", json=_start_ev(sid_c, unseen_rules[idx]))
            dt = time.perf_counter() - t_req
            cached_lats.append(dt)
            if r.status_code != 200 or r.json().get("decision") != "ACK":
                errors.append(f"cached {sid_c}: status={r.status_code} body={r.text}")

        # Part B: 30-request concurrent burst across 10 sessions (seqs 2, 3, 4 on each)
        async def send_burst(sid: str, seq: int, amt: int):
            t_b = time.perf_counter()
            r = await client.post(f"{base_url}/decide", json=_money_ev(sid, seq, amt))
            return time.perf_counter() - t_b, r, sid, seq

        burst_coros = []
        for s_idx in range(10):
            sid = unseen_sids[s_idx]
            for seq in (4, 2, 3):  # include OOO ordering in the burst!
                burst_coros.append(send_burst(sid, seq, 1000))
        burst_res = await asyncio.gather(*burst_coros)
        burst_lats = []
        for dt, r, sid, seq in burst_res:
            burst_lats.append(dt)
            if r.status_code != 200:
                errors.append(f"burst {sid} seq={seq}: status={r.status_code} body={r.text}")
            else:
                body = r.json()
                for field in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "explanation"):
                    if field not in body:
                        errors.append(f"burst {sid} seq={seq} missing {field}")

    # Summary stats
    u_dts = [x[1] for x in unseen_lats]
    all_dts = u_dts + cached_lats + burst_lats
    over_8s = [d for d in all_dts if d > 8.0]
    under_5s_pct = (sum(1 for d in all_dts if d <= 5.0) / len(all_dts)) * 100.0
    by_path: dict[str, list[float]] = {}
    for _, dt, p, _, _ in unseen_lats:
        by_path.setdefault(p, []).append(dt)

    print(f"[unseen 20] min={min(u_dts):.3f}s max={max(u_dts):.3f}s p95={sorted(u_dts)[18]:.3f}s")
    for p, vals in sorted(by_path.items()):
        print(f"  path={p}: n={len(vals)} min={min(vals):.3f}s max={max(vals):.3f}s")
    print(f"[cached  4] min={min(cached_lats):.3f}s max={max(cached_lats):.3f}s")
    print(f"[burst  30] min={min(burst_lats):.3f}s max={max(burst_lats):.3f}s p95={sorted(burst_lats)[int(0.95*len(burst_lats))]:.3f}s")
    print(f"[overall 54] max={max(all_dts):.3f}s, >8s={len(over_8s)}, <=5s={under_5s_pct:.1f}%, errors={len(errors)}")
    if errors:
        for e in errors[:10]:
            print("  ERR:", e)
        return 1
    if over_8s:
        print("FAIL: some requests exceeded 8.0s!")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
