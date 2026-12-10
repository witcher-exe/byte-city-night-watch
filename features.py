"""Event fields, built-in facts, and 49 rolling-window features for Night Watch."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from night import Night

EVENT_FIELDS: frozenset[str] = frozenset({
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
})

BUILTIN_FACTS: frozenset[str] = frozenset({
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})

_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
_TRANSFER_ONLY = frozenset({"TRANSFER"})
_MFS_ONLY = frozenset({"MFS_CASHOUT"})
_CARD_ONLY = frozenset({"CARD_TXN"})
_BILL_ONLY = frozenset({"BILL_PAY"})
_LOGIN_ONLY = frozenset({"LOGIN"})
_DEV_CHG_ONLY = frozenset({"DEVICE_CHANGE"})
_PW_RESET_ONLY = frozenset({"PASSWORD_RESET"})
_SIM_SWAP_ONLY = frozenset({"SIM_SWAP"})


def get_dotted(obj: dict[str, Any], dotted_path: str) -> Any:
    """Resolve a dotted path inside an event object; return None if absent/null."""
    cur: Any = obj
    for part in dotted_path.split("."):
        if type(cur) is not dict or part not in cur:
            return None
        cur = cur[part]
        if cur is None:
            return None
    return cur


def _same_typed_value(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b


def _filt_none(_ev: dict[str, Any]) -> bool:
    return True


def _filt_fail_login(ev: dict[str, Any]) -> bool:
    return ev.get("success") is False


def _filt_ok_login(ev: dict[str, Any]) -> bool:
    return ev.get("success") is True


def _filt_big_amt(ev: dict[str, Any]) -> bool:
    amt = ev.get("amount")
    return type(amt) is int and amt >= 10000


def _filt_small_amt(ev: dict[str, Any]) -> bool:
    amt = ev.get("amount")
    return type(amt) is int and amt <= 100


def _filt_new_cp(ev: dict[str, Any]) -> bool:
    cp = ev.get("counterparty")
    return type(cp) is dict and cp.get("first_seen") is None


@dataclass(frozen=True)
class FeatureSpec:
    agg: str  # count, sum, max, distinct, latest, mins_since
    field: str | None
    types: frozenset[str]
    filt: Callable[[dict[str, Any]], bool]
    key: str
    window_min: int | None
    include_current: bool
    empty: Any


FEATURE_SPECS: dict[str, FeatureSpec] = {
    "f.agents_90m": FeatureSpec("distinct", "agent_id", _MFS_ONLY, _filt_none, "account_id", 90, True, 0),
    "f.bills_20m": FeatureSpec("count", None, _BILL_ONLY, _filt_none, "account_id", 20, False, 0),
    "f.card_30m": FeatureSpec("count", None, _CARD_ONLY, _filt_none, "card_id", 30, False, 0),
    "f.card_cnt_5m": FeatureSpec("count", None, _CARD_ONLY, _filt_none, "card_id", 5, False, 0),
    "f.card_count_10m": FeatureSpec("count", None, _CARD_ONLY, _filt_none, "card_id", 10, False, 0),
    "f.card_max_120m": FeatureSpec("max", "amount", _CARD_ONLY, _filt_none, "card_id", 120, True, None),
    "f.card_max_30m": FeatureSpec("max", "amount", _CARD_ONLY, _filt_none, "card_id", 30, False, None),
    "f.card_txn_15m": FeatureSpec("count", None, _CARD_ONLY, _filt_none, "card_id", 15, False, 0),
    "f.cash_count_60m": FeatureSpec("count", None, _MFS_ONLY, _filt_none, "customer.id", 60, False, 0),
    "f.cash_max_45m": FeatureSpec("max", "amount", _MFS_ONLY, _filt_none, "account_id", 45, False, None),
    "f.cashouts_10m": FeatureSpec("count", None, _MFS_ONLY, _filt_none, "account_id", 10, False, 0),
    "f.cp_senders_30m": FeatureSpec("distinct", "account_id", _TRANSFER_ONLY, _filt_none, "counterparty.account_id", 30, True, 0),
    "f.cust_amt_60m": FeatureSpec("sum", "amount", frozenset({"TRANSFER", "LOGIN"}), _filt_none, "customer.id", 60, False, 0),
    "f.dev_big_60m": FeatureSpec("count", None, frozenset({"TRANSFER", "MFS_CASHOUT"}), _filt_big_amt, "device_id", 60, False, 0),
    "f.dev_fail_30m": FeatureSpec("count", None, _LOGIN_ONLY, _filt_fail_login, "device_id", 30, False, 0),
    "f.dev_people_60m": FeatureSpec("distinct", "customer.id", frozenset({"LOGIN", "TRANSFER"}), _filt_none, "device_id", 60, False, 0),
    "f.devices_60m": FeatureSpec("distinct", "device_id", _LOGIN_ONLY, _filt_none, "customer.id", 60, False, 0),
    "f.failed_25m": FeatureSpec("count", None, _LOGIN_ONLY, _filt_fail_login, "customer.id", 25, False, 0),
    "f.failed_logins_20m": FeatureSpec("count", None, _LOGIN_ONLY, _filt_fail_login, "customer.id", 20, False, 0),
    "f.failed_logins_30m": FeatureSpec("count", None, _LOGIN_ONLY, _filt_fail_login, "customer.id", 30, False, 0),
    "f.failed_logins_45m": FeatureSpec("count", None, _LOGIN_ONLY, _filt_fail_login, "customer.id", 45, False, 0),
    "f.failed_logins_60m": FeatureSpec("count", None, _LOGIN_ONLY, _filt_fail_login, "customer.id", 60, False, 0),
    "f.last_memo": FeatureSpec("latest", "memo", _TRANSFER_ONLY, _filt_none, "account_id", None, False, None),
    "f.last_out_memo": FeatureSpec("latest", "memo", frozenset({"TRANSFER", "MFS_CASHOUT"}), _filt_none, "account_id", None, False, None),
    "f.last_reset_method": FeatureSpec("latest", "method", _PW_RESET_ONLY, _filt_none, "customer.id", None, False, None),
    "f.mins_since_device_change": FeatureSpec("mins_since", None, _DEV_CHG_ONLY, _filt_none, "customer.id", None, False, None),
    "f.mins_since_fail": FeatureSpec("mins_since", None, _LOGIN_ONLY, _filt_fail_login, "customer.id", None, False, None),
    "f.mins_since_login": FeatureSpec("mins_since", None, _LOGIN_ONLY, _filt_ok_login, "customer.id", None, False, None),
    "f.mins_since_out": FeatureSpec("mins_since", None, _OUT_TYPES, _filt_none, "account_id", None, False, None),
    "f.mins_since_reset": FeatureSpec("mins_since", None, _PW_RESET_ONLY, _filt_none, "customer.id", None, False, None),
    "f.mins_since_sim_swap": FeatureSpec("mins_since", None, _SIM_SWAP_ONLY, _filt_none, "customer.id", None, False, None),
    "f.new_device": FeatureSpec("latest", "new_device_id", _DEV_CHG_ONLY, _filt_none, "customer.id", None, False, None),
    "f.out_cnt_60m": FeatureSpec("count", None, _OUT_TYPES, _filt_none, "account_id", 60, False, 0),
    "f.out_count_10m": FeatureSpec("count", None, _OUT_TYPES, _filt_none, "account_id", 10, False, 0),
    "f.out_count_15m": FeatureSpec("count", None, _OUT_TYPES, _filt_none, "account_id", 15, False, 0),
    "f.out_count_20m": FeatureSpec("count", None, _OUT_TYPES, _filt_none, "account_id", 20, False, 0),
    "f.out_count_25m": FeatureSpec("count", None, _OUT_TYPES, _filt_none, "account_id", 25, False, 0),
    "f.out_count_30m": FeatureSpec("count", None, _OUT_TYPES, _filt_none, "account_id", 30, False, 0),
    "f.out_new_sum_90m": FeatureSpec("sum", "amount", _TRANSFER_ONLY, _filt_new_cp, "account_id", 90, False, 0),
    "f.out_sum_30m_inc": FeatureSpec("sum", "amount", _OUT_TYPES, _filt_none, "account_id", 30, True, 0),
    "f.out_sum_15m": FeatureSpec("sum", "amount", _OUT_TYPES, _filt_none, "account_id", 15, False, 0),
    "f.out_sum_30m": FeatureSpec("sum", "amount", _OUT_TYPES, _filt_none, "account_id", 30, False, 0),
    "f.out_sum_60m": FeatureSpec("sum", "amount", _OUT_TYPES, _filt_none, "account_id", 60, False, 0),
    "f.out_sum_90m": FeatureSpec("sum", "amount", _OUT_TYPES, _filt_none, "account_id", 90, False, 0),
    "f.payers_60m": FeatureSpec("distinct", "account_id", _TRANSFER_ONLY, _filt_none, "counterparty.account_id", 60, False, 0),
    "f.senders_15m": FeatureSpec("distinct", "account_id", _TRANSFER_ONLY, _filt_none, "counterparty.account_id", 15, True, 0),
    "f.senders_to_cp_60m": FeatureSpec("distinct", "account_id", _TRANSFER_ONLY, _filt_none, "counterparty.account_id", 60, True, 0),
    "f.small_card_10m": FeatureSpec("count", None, _CARD_ONLY, _filt_small_amt, "card_id", 10, False, 0),
    "f.tr_max_60m": FeatureSpec("max", "amount", _TRANSFER_ONLY, _filt_none, "account_id", 60, False, None),
}

ALL_KNOWN_FACTS: frozenset[str] = EVENT_FIELDS | BUILTIN_FACTS | frozenset(FEATURE_SPECS.keys())


def compute_builtin_fact(name: str, event: dict[str, Any], night: Night) -> Any:
    """Compute one of the 8 built-in facts for an event reaching step 4 (money-out)."""
    if name == "account.balance":
        return night.accounts[event["account_id"]]
    if name == "txn.hour":
        return int(event["ts"][11:13])
    if name == "txn.geo_is_home":
        geo = event.get("geo")
        if geo is None:
            return None
        return _same_typed_value(geo, event["customer"]["home_geo"])
    if name == "txn.amount_pct_of_monthly_avg":
        return (event["amount"] * 100) // max(1, event["customer"]["avg_monthly_out"])

    if event["type"] != "TRANSFER":
        return None

    cp = event["counterparty"]
    if name == "counterparty.is_new":
        return cp["first_seen"] is None
    if name == "counterparty.first_seen_days":
        fs = cp["first_seen"]
        if fs is None:
            return None
        return (date.fromisoformat(event["ts"][:10]) - date.fromisoformat(fs)).days
    if name == "counterparty.confirmed_fraud":
        return cp["account_id"] in night.fraud_payees
    if name == "counterparty.mins_since_beneficiary_add":
        add_epoch = night.bene_adds.get((event["customer"]["id"], cp["account_id"]))
        if add_epoch is None:
            return None
        return (event["_epoch"] - add_epoch) // 60

    return None


def compute_feature(name: str, event: dict[str, Any], night: Night) -> Any:
    """Compute one of the 49 rolling-window features for an event."""
    spec = FEATURE_SPECS.get(name)
    if spec is None:
        return None

    cur_key = get_dotted(event, spec.key)
    if cur_key is None:
        return None

    t = event["_epoch"]
    min_t = t - spec.window_min * 60 if spec.window_min is not None else None

    cands: list[dict[str, Any]] = []
    for past in night.history:
        if past["type"] not in spec.types:
            continue
        past_key = get_dotted(past, spec.key)
        if past_key is None or not _same_typed_value(past_key, cur_key):
            continue
        if min_t is not None:
            pt = past["_epoch"]
            if pt < min_t or pt > t:
                continue
        if not spec.filt(past):
            continue
        cands.append(past)

    if spec.include_current and event["type"] in spec.types and spec.filt(event):
        cands.append(event)

    if not cands:
        return spec.empty

    agg = spec.agg
    if agg == "count":
        return len(cands)
    if agg == "sum":
        total = 0
        for item in cands:
            val = get_dotted(item, spec.field or "")
            if type(val) is int:
                total += val
        return total
    if agg == "max":
        vals = [get_dotted(item, spec.field or "") for item in cands]
        nums = [v for v in vals if type(v) is int]
        return max(nums) if nums else None
    if agg == "distinct":
        seen: set[tuple[str, Any]] = set()
        for item in cands:
            val = get_dotted(item, spec.field or "")
            if val is not None:
                key_val = val if type(val) in (str, int, bool) else repr(val)
                seen.add((type(val).__name__, key_val))
        return len(seen)
    if agg == "latest":
        return get_dotted(cands[-1], spec.field or "")
    if agg == "mins_since":
        return (t - cands[-1]["_epoch"]) // 60

    return None


def compute_facts_dict(names: list[str], event: dict[str, Any], night: Night) -> dict[str, Any]:
    """Compute all requested built-in/feature values for response facts."""
    out: dict[str, Any] = {}
    for name in names:
        if name in BUILTIN_FACTS:
            out[name] = compute_builtin_fact(name, event, night)
        elif name in FEATURE_SPECS:
            out[name] = compute_feature(name, event, night)
    return out


def resolve_fact(name: str, event: dict[str, Any], night: Night, cached_facts: dict[str, Any]) -> Any:
    """Resolve any leaf fact name (cached built-in/feature, event.*, or unknown -> None)."""
    if name in cached_facts:
        return cached_facts[name]
    if name in EVENT_FIELDS:
        return get_dotted(event, name[len("event.") :])
    if name in BUILTIN_FACTS:
        val = compute_builtin_fact(name, event, night)
        cached_facts[name] = val
        return val
    if name in FEATURE_SPECS:
        val = compute_feature(name, event, night)
        cached_facts[name] = val
        return val
    return None
