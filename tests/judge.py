"""Independent reference oracle for Night Watch specifications (imports ZERO app modules)."""

from __future__ import annotations

from datetime import date, datetime
import json
import re
from typing import Any
import unicodedata

EVENT_FIELDS = frozenset({
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band",
    "event.customer.account_age_days", "event.customer.last_active_days",
    "event.customer.avg_monthly_out", "event.customer.home_geo", "event.geo",
    "event.device_id", "event.rail", "event.memo",
    "event.counterparty.account_id", "event.counterparty.bank",
    "event.counterparty.name", "event.counterparty.first_seen",
    "event.agent_id", "event.card_id", "event.merchant.id",
    "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country",
    "event.success", "event.old_device_id", "event.new_device_id",
    "event.method", "event.beneficiary.account_id", "event.beneficiary.bank",
    "event.beneficiary.name", "event.ref_seq", "event.verdict",
})

BUILTIN_FACTS = frozenset({
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days",
    "counterparty.confirmed_fraud", "counterparty.mins_since_beneficiary_add",
})

OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = OUT_TYPES

# Independent tuple spec: name -> (agg, field, types, key, window_min, inc_curr, filt_kind)
FEATURES = {
    "f.agents_90m": ("distinct", "agent_id", {"MFS_CASHOUT"}, "account_id", 90, True, None),
    "f.bills_20m": ("count", None, {"BILL_PAY"}, "account_id", 20, False, None),
    "f.card_30m": ("count", None, {"CARD_TXN"}, "card_id", 30, False, None),
    "f.card_cnt_5m": ("count", None, {"CARD_TXN"}, "card_id", 5, False, None),
    "f.card_count_10m": ("count", None, {"CARD_TXN"}, "card_id", 10, False, None),
    "f.card_max_120m": ("max", "amount", {"CARD_TXN"}, "card_id", 120, True, None),
    "f.card_max_30m": ("max", "amount", {"CARD_TXN"}, "card_id", 30, False, None),
    "f.card_txn_15m": ("count", None, {"CARD_TXN"}, "card_id", 15, False, None),
    "f.cash_count_60m": ("count", None, {"MFS_CASHOUT"}, "customer.id", 60, False, None),
    "f.cash_max_45m": ("max", "amount", {"MFS_CASHOUT"}, "account_id", 45, False, None),
    "f.cashouts_10m": ("count", None, {"MFS_CASHOUT"}, "account_id", 10, False, None),
    "f.cp_senders_30m": ("distinct", "account_id", {"TRANSFER"}, "counterparty.account_id", 30, True, None),
    "f.cust_amt_60m": ("sum", "amount", {"TRANSFER", "LOGIN"}, "customer.id", 60, False, None),
    "f.dev_big_60m": ("count", None, {"TRANSFER", "MFS_CASHOUT"}, "device_id", 60, False, "amt>=10000"),
    "f.dev_fail_30m": ("count", None, {"LOGIN"}, "device_id", 30, False, "fail"),
    "f.dev_people_60m": ("distinct", "customer.id", {"LOGIN", "TRANSFER"}, "device_id", 60, False, None),
    "f.devices_60m": ("distinct", "device_id", {"LOGIN"}, "customer.id", 60, False, None),
    "f.failed_25m": ("count", None, {"LOGIN"}, "customer.id", 25, False, "fail"),
    "f.failed_logins_20m": ("count", None, {"LOGIN"}, "customer.id", 20, False, "fail"),
    "f.failed_logins_30m": ("count", None, {"LOGIN"}, "customer.id", 30, False, "fail"),
    "f.failed_logins_45m": ("count", None, {"LOGIN"}, "customer.id", 45, False, "fail"),
    "f.failed_logins_60m": ("count", None, {"LOGIN"}, "customer.id", 60, False, "fail"),
    "f.last_memo": ("latest", "memo", {"TRANSFER"}, "account_id", None, False, None),
    "f.last_out_memo": ("latest", "memo", {"TRANSFER", "MFS_CASHOUT"}, "account_id", None, False, None),
    "f.last_reset_method": ("latest", "method", {"PASSWORD_RESET"}, "customer.id", None, False, None),
    "f.mins_since_device_change": ("mins_since", None, {"DEVICE_CHANGE"}, "customer.id", None, False, None),
    "f.mins_since_fail": ("mins_since", None, {"LOGIN"}, "customer.id", None, False, "fail"),
    "f.mins_since_login": ("mins_since", None, {"LOGIN"}, "customer.id", None, False, "ok"),
    "f.mins_since_out": ("mins_since", None, OUT_TYPES, "account_id", None, False, None),
    "f.mins_since_reset": ("mins_since", None, {"PASSWORD_RESET"}, "customer.id", None, False, None),
    "f.mins_since_sim_swap": ("mins_since", None, {"SIM_SWAP"}, "customer.id", None, False, None),
    "f.new_device": ("latest", "new_device_id", {"DEVICE_CHANGE"}, "customer.id", None, False, None),
    "f.out_cnt_60m": ("count", None, OUT_TYPES, "account_id", 60, False, None),
    "f.out_count_10m": ("count", None, OUT_TYPES, "account_id", 10, False, None),
    "f.out_count_15m": ("count", None, OUT_TYPES, "account_id", 15, False, None),
    "f.out_count_20m": ("count", None, OUT_TYPES, "account_id", 20, False, None),
    "f.out_count_25m": ("count", None, OUT_TYPES, "account_id", 25, False, None),
    "f.out_count_30m": ("count", None, OUT_TYPES, "account_id", 30, False, None),
    "f.out_new_sum_90m": ("sum", "amount", {"TRANSFER"}, "account_id", 90, False, "new_cp"),
    "f.out_sum_30m_inc": ("sum", "amount", OUT_TYPES, "account_id", 30, True, None),
    "f.out_sum_15m": ("sum", "amount", OUT_TYPES, "account_id", 15, False, None),
    "f.out_sum_30m": ("sum", "amount", OUT_TYPES, "account_id", 30, False, None),
    "f.out_sum_60m": ("sum", "amount", OUT_TYPES, "account_id", 60, False, None),
    "f.out_sum_90m": ("sum", "amount", OUT_TYPES, "account_id", 90, False, None),
    "f.payers_60m": ("distinct", "account_id", {"TRANSFER"}, "counterparty.account_id", 60, False, None),
    "f.senders_15m": ("distinct", "account_id", {"TRANSFER"}, "counterparty.account_id", 15, True, None),
    "f.senders_to_cp_60m": ("distinct", "account_id", {"TRANSFER"}, "counterparty.account_id", 60, True, None),
    "f.small_card_10m": ("count", None, {"CARD_TXN"}, "card_id", 10, False, "amt<=100"),
    "f.tr_max_60m": ("max", "amount", {"TRANSFER"}, "account_id", 60, False, None),
}


def _dot(d: dict[str, Any], path: str) -> Any:
    cur: Any = d
    for p in path.split("."):
        if type(cur) is not dict or p not in cur:
            return None
        cur = cur[p]
        if cur is None:
            return None
    return cur


def _pass_filt(ev: dict[str, Any], fkind: str | None) -> bool:
    if fkind is None:
        return True
    if fkind == "fail":
        return ev.get("success") is False
    if fkind == "ok":
        return ev.get("success") is True
    if fkind == "amt>=10000":
        a = ev.get("amount")
        return type(a) is int and a >= 10000
    if fkind == "amt<=100":
        a = ev.get("amount")
        return type(a) is int and a <= 100
    if fkind == "new_cp":
        cp = ev.get("counterparty")
        return type(cp) is dict and cp.get("first_seen") is None
    return False


class OracleSession:
    """Reference Night Watch oracle given compiled rulesets keyed by ruleset version."""

    def __init__(self, compiled_by_version: dict[str, list[dict[str, Any]]]) -> None:
        self.compiled_by_version = compiled_by_version
        self.accounts: dict[str, int] = {}
        self.frozen: set[str] = set()
        self.holds: dict[int, tuple[str, int, str | None]] = {}
        self.hold_cap = 0
        self.hold_used: dict[tuple[str, int], int] = {}
        self.fraud_payees: set[str] = set()
        self.history: list[dict[str, Any]] = []
        self.rules: list[dict[str, Any]] = []
        self.default = {"decision": "APPROVE", "reason": "NONE"}
        self.results: dict[int, tuple[str, int, dict[str, Any]]] = {}

    def _epoch(self, ts: str) -> int:
        return int(datetime.fromisoformat(ts).timestamp())

    def _compute_fact(self, name: str, ev: dict[str, Any]) -> Any:
        if name in EVENT_FIELDS:
            return _dot(ev, name[6:])
        if name == "account.balance":
            return self.accounts[ev["account_id"]]
        if name == "txn.hour":
            return int(ev["ts"][11:13])
        if name == "txn.geo_is_home":
            g = ev.get("geo")
            return None if g is None else (type(g) is type(ev["customer"]["home_geo"]) and g == ev["customer"]["home_geo"])
        if name == "txn.amount_pct_of_monthly_avg":
            return (ev["amount"] * 100) // max(1, ev["customer"]["avg_monthly_out"])
        if name.startswith("counterparty."):
            if ev["type"] != "TRANSFER":
                return None
            cp = ev["counterparty"]
            if name == "counterparty.is_new":
                return cp["first_seen"] is None
            if name == "counterparty.first_seen_days":
                if cp["first_seen"] is None:
                    return None
                return (date.fromisoformat(ev["ts"][:10]) - date.fromisoformat(cp["first_seen"])).days
            if name == "counterparty.confirmed_fraud":
                return cp["account_id"] in self.fraud_payees
            if name == "counterparty.mins_since_beneficiary_add":
                t_ev = self._epoch(ev["ts"])
                cid = ev["customer"]["id"]
                cp_id = cp["account_id"]
                latest = None
                for h in self.history:
                    if (
                        h["type"] == "BENEFICIARY_ADD"
                        and h["customer"]["id"] == cid
                        and h["beneficiary"]["account_id"] == cp_id
                    ):
                        latest = self._epoch(h["ts"])
                return None if latest is None else (t_ev - latest) // 60

        spec = FEATURES.get(name)
        if spec is None:
            return None
        agg, fld, types, key, win, inc_curr, fkind = spec
        ck = _dot(ev, key)
        if ck is None:
            return None
        t = self._epoch(ev["ts"])
        cands = []
        for h in self.history:
            if h["type"] not in types:
                continue
            hk = _dot(h, key)
            if hk is None or type(hk) is not type(ck) or hk != ck:
                continue
            ht = self._epoch(h["ts"])
            if win is not None and not (t - win * 60 <= ht <= t):
                continue
            if not _pass_filt(h, fkind):
                continue
            cands.append(h)
        if inc_curr and ev["type"] in types and _pass_filt(ev, fkind):
            cands.append(ev)

        if not cands:
            return 0 if agg in ("count", "sum", "distinct") else None
        if agg == "count":
            return len(cands)
        if agg == "sum":
            return sum(_dot(x, fld) for x in cands if type(_dot(x, fld)) is int)
        if agg == "max":
            nums = [_dot(x, fld) for x in cands if type(_dot(x, fld)) is int]
            return max(nums) if nums else None
        if agg == "distinct":
            vals = {_dot(x, fld) for x in cands if _dot(x, fld) is not None}
            return len({(type(v).__name__, v) for v in vals})
        if agg == "latest":
            return _dot(cands[-1], fld)
        if agg == "mins_since":
            return (t - self._epoch(cands[-1]["ts"])) // 60
        return None

    def _eval_cond(self, cond: dict[str, Any], ev: dict[str, Any]) -> bool:
        if "all" in cond:
            return all(self._eval_cond(c, ev) for c in cond["all"])
        if "any" in cond:
            return any(self._eval_cond(c, ev) for c in cond["any"])
        if "not" in cond:
            return not self._eval_cond(cond["not"], ev)
        fv = self._compute_fact(cond["fact"], ev)
        op = cond["op"]
        val = cond.get("value")
        if op == "is_missing":
            return fv is None
        if fv is None:
            return False
        if op == "eq":
            return type(fv) is type(val) and fv == val
        if op == "neq":
            return type(fv) is type(val) and fv != val
        if op in ("gt", "gte", "lt", "lte"):
            if type(fv) is not int or type(val) is not int:
                return False
            return {"gt": fv > val, "gte": fv >= val, "lt": fv < val, "lte": fv <= val}[op]
        if op == "in":
            return type(val) is list and any(type(fv) is type(x) and fv == x for x in val)
        if op == "not_in":
            return type(val) is list and not any(type(fv) is type(x) and fv == x for x in val)
        if op == "contains_any":
            if type(fv) is not str or type(val) is not list:
                return False
            hay = unicodedata.normalize("NFC", fv).lower()
            return any(type(x) is str and unicodedata.normalize("NFC", x).lower() in hay for x in val)
        return False

    def _collect_gradable(self, cond: dict[str, Any], out: set[str]) -> None:
        if "all" in cond:
            for c in cond["all"]:
                self._collect_gradable(c, out)
        elif "any" in cond:
            for c in cond["any"]:
                self._collect_gradable(c, out)
        elif "not" in cond:
            self._collect_gradable(cond["not"], out)
        else:
            f = cond["fact"]
            if f in BUILTIN_FACTS or f in FEATURES:
                out.add(f)

    def step(self, ev: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        seq = ev["seq"]
        canon = json.dumps({k: v for k, v in ev.items() if k != "received_at"}, sort_keys=True, separators=(",", ":"))
        if seq in self.results:
            sc, st, bd = self.results[seq]
            return (st, bd) if canon == sc else (409, {"error": "PAYLOAD_MISMATCH"})

        t = ev["type"]
        if t == "SESSION_START":
            cfg = ev["config"]
            self.accounts = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
            self.hold_cap = cfg["hold_capacity_per_hour"]
            self.default = cfg["rules"]["default"]
            self.rules = sorted(
                [r for r in self.compiled_by_version[cfg["rules"]["version"]] if r.get("enabled", True)],
                key=lambda r: (r["priority"], r["id"]),
            )
            res = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
        elif t == "RULES_UPDATE":
            self.default = ev["rules"]["default"]
            self.rules = sorted(
                [r for r in self.compiled_by_version[ev["rules"]["version"]] if r.get("enabled", True)],
                key=lambda r: (r["priority"], r["id"]),
            )
            res = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
        elif t == "ANALYST_VERDICT":
            ref = ev["ref_seq"]
            verd = ev["verdict"]
            h = self.holds.pop(ref, None)
            if h is not None:
                ac, am, ito = h
                if verd == "FRAUD":
                    self.accounts[ac] += am
                elif verd == "LEGIT" and ito is not None:
                    self.accounts[ito] += am
            if verd == "FRAUD":
                for prev in self.history:
                    if prev["seq"] == ref and prev["type"] == "TRANSFER":
                        self.fraud_payees.add(prev["counterparty"]["account_id"])
            res = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
        elif t in MONEY_IN_TYPES:
            ac = ev["account_id"]
            self.accounts[ac] += ev["amount"]
            res = {
                "decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                "balance_after": self.accounts[ac],
            }
        elif t in MONEY_OUT_TYPES:
            ac = ev["account_id"]
            am = ev["amount"]
            if ac in self.frozen:
                res = {
                    "decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [],
                    "actions": [], "balance_after": self.accounts[ac],
                }
            elif self.accounts[ac] < am:
                res = {
                    "decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [],
                    "actions": [], "balance_after": self.accounts[ac],
                }
            else:
                req_facts: set[str] = set()
                for r in self.rules:
                    self._collect_gradable(r["when"], req_facts)
                facts = {fn: self._compute_fact(fn, ev) for fn in sorted(req_facts)}
                matched = []
                for r in self.rules:
                    if self._eval_cond(r["when"], ev):
                        matched.append(r)
                        if r["stop"]:
                            break
                if not matched:
                    dec = self.default["decision"]
                    reasons = [self.default["reason"]]
                    frz = False
                else:
                    sev = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
                    dec = max((r["then"]["decision"] for r in matched), key=lambda d: sev[d])
                    reasons = []
                    for r in matched:
                        if r["then"]["decision"] != dec:
                            continue
                        rc = r["then"]["reason"]
                        if rc != "NONE" and rc not in reasons:
                            reasons.append(rc)
                    if not reasons:
                        reasons = ["NONE"]
                    frz = dec == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched)

                if dec == "HOLD":
                    hb = (ev["ts"][:10], int(ev["ts"][11:13]))
                    if self.hold_used.get(hb, 0) >= self.hold_cap:
                        dec = "APPROVE"
                        reasons = ["HOLD_CAPACITY_EXCEEDED"]
                    else:
                        self.hold_used[hb] = self.hold_used.get(hb, 0) + 1

                actions = []
                if dec == "DECLINE" and frz:
                    actions = [{"type": "FREEZE", "account_id": ac}]
                    self.frozen.add(ac)

                cp_int = ev["counterparty"]["account_id"] if (t == "TRANSFER" and ev["rail"] == "INTERNAL") else None
                if dec == "APPROVE":
                    self.accounts[ac] -= am
                    if cp_int is not None:
                        self.accounts[cp_int] += am
                elif dec == "HOLD":
                    self.accounts[ac] -= am
                    self.holds[seq] = (ac, am, cp_int)

                res = {
                    "decision": dec,
                    "reason_codes": reasons,
                    "matched_rules": [r["id"] for r in matched],
                    "actions": actions,
                    "balance_after": self.accounts[ac],
                    "facts": facts,
                }
        else:
            res = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

        self.history.append(ev)
        self.results[seq] = (canon, 200, res)
        return 200, res
