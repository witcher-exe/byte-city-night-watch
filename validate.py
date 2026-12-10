"""Strict JSON parsing and event schema validation for Night Watch."""

from __future__ import annotations

from datetime import date, datetime
import json
import re
from typing import Any

VALID_TYPES = frozenset({
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
})

MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

SEGMENTS = frozenset({"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"})
AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
ENTRY_MODES = frozenset({"ONLINE", "POS"})
VERDICTS = frozenset({"FRAUD", "LEGIT"})

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(Exception):
    """Error carrying the exact API error status and code."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def _reject_nonfinite(val: str) -> Any:
    raise ValueError(f"Non-finite JSON constant: {val}")


def parse_json_body(raw_bytes: bytes) -> dict[str, Any]:
    """Decode UTF-8 (stripping optional BOM), parse strict JSON object."""
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError(400, "MALFORMED_JSON") from exc

    try:
        parsed = json.loads(text, parse_constant=_reject_nonfinite)
    except Exception as exc:
        raise ValidationError(400, "MALFORMED_JSON") from exc

    if type(parsed) is not dict:
        raise ValidationError(400, "MALFORMED_JSON")
    return parsed


def _req(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise ValidationError(400, "MISSING_FIELD")
    return obj[key]


def _req_str(obj: dict[str, Any], key: str, *, non_empty: bool = False) -> str:
    val = _req(obj, key)
    if type(val) is not str:
        raise ValidationError(400, "INVALID_FIELD")
    if non_empty and len(val) == 0:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _req_int(obj: dict[str, Any], key: str, *, min_val: int = 0) -> int:
    val = _req(obj, key)
    if type(val) is not int:
        raise ValidationError(400, "INVALID_FIELD")
    if val < min_val:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _req_bool(obj: dict[str, Any], key: str) -> bool:
    val = _req(obj, key)
    if type(val) is not bool:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _req_enum(obj: dict[str, Any], key: str, allowed: frozenset[str]) -> str:
    val = _req_str(obj, key)
    if val not in allowed:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _req_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    val = _req(obj, key)
    if type(val) is not dict:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _req_ts(obj: dict[str, Any], key: str) -> str:
    val = _req_str(obj, key)
    if not _TS_RE.match(val):
        raise ValidationError(400, "INVALID_FIELD")
    try:
        datetime.fromisoformat(val)
    except ValueError as exc:
        raise ValidationError(400, "INVALID_FIELD") from exc
    return val


def _validate_customer(event: dict[str, Any]) -> None:
    cust = _req_dict(event, "customer")
    _req_str(cust, "id", non_empty=False)
    _req_enum(cust, "segment", SEGMENTS)
    _req_enum(cust, "age_band", AGE_BANDS)
    _req_int(cust, "account_age_days", min_val=0)
    _req_int(cust, "last_active_days", min_val=0)
    _req_int(cust, "avg_monthly_out", min_val=0)
    _req_str(cust, "home_geo", non_empty=False)


def _validate_counterparty(event: dict[str, Any]) -> dict[str, Any]:
    cp = _req_dict(event, "counterparty")
    _req_str(cp, "account_id", non_empty=False)
    _req_str(cp, "bank", non_empty=False)
    _req_str(cp, "name", non_empty=False)
    if "first_seen" not in cp:
        raise ValidationError(400, "MISSING_FIELD")
    fs = cp["first_seen"]
    if fs is not None:
        if type(fs) is not str or not _DATE_RE.match(fs):
            raise ValidationError(400, "INVALID_FIELD")
        try:
            date.fromisoformat(fs)
        except ValueError as exc:
            raise ValidationError(400, "INVALID_FIELD") from exc
    return cp


def _validate_beneficiary(event: dict[str, Any]) -> None:
    ben = _req_dict(event, "beneficiary")
    _req_str(ben, "account_id", non_empty=False)
    _req_str(ben, "bank", non_empty=False)
    _req_str(ben, "name", non_empty=False)


def _validate_merchant(event: dict[str, Any]) -> None:
    merch = _req_dict(event, "merchant")
    _req_str(merch, "id", non_empty=False)
    _req_str(merch, "category", non_empty=False)
    _req_str(merch, "country", non_empty=False)


def _validate_optional_memo(event: dict[str, Any]) -> None:
    if "memo" in event and event["memo"] is not None:
        if type(event["memo"]) is not str:
            raise ValidationError(400, "INVALID_FIELD")


def _validate_config(event: dict[str, Any]) -> None:
    cfg = _req_dict(event, "config")
    _req_ts(cfg, "night_start")
    _req_ts(cfg, "night_end")
    _req_int(cfg, "hold_capacity_per_hour", min_val=0)
    _req_int(cfg, "gap_timeout_ms", min_val=0)
    accounts = _req(cfg, "accounts")
    if type(accounts) is not list:
        raise ValidationError(400, "INVALID_FIELD")
    for item in accounts:
        if type(item) is not dict:
            raise ValidationError(400, "INVALID_FIELD")
        _req_str(item, "account_id", non_empty=True)
        _req_str(item, "customer_id", non_empty=True)
        _req_int(item, "balance", min_val=0)
    _req_dict(cfg, "rules")


def validate_event(event: dict[str, Any], nights: dict[str, Any]) -> None:
    """Validate event envelope, type fields, session existence, and accounts.

    Raises ValidationError(status, code) on any invalid input.
    """
    session_id = _req_str(event, "session_id", non_empty=True)
    seq = _req_int(event, "seq", min_val=1)
    ev_type = _req_str(event, "type")
    if ev_type not in VALID_TYPES:
        raise ValidationError(400, "UNKNOWN_TYPE")
    _req_ts(event, "ts")
    _req_ts(event, "received_at")

    if ev_type == "SESSION_START":
        if seq != 1:
            raise ValidationError(400, "INVALID_FIELD")
        _validate_config(event)
        return

    if ev_type == "SESSION_END":
        pass
    elif ev_type == "RULES_UPDATE":
        _req_dict(event, "rules")
    elif ev_type == "ANALYST_VERDICT":
        _req_int(event, "ref_seq", min_val=1)
        _req_enum(event, "verdict", VERDICTS)
    elif ev_type == "BENEFICIARY_ADD":
        _validate_customer(event)
        _validate_beneficiary(event)
    elif ev_type == "BILL_PAY":
        _validate_customer(event)
        _req_str(event, "account_id", non_empty=True)
        _req_int(event, "amount", min_val=1)
        _req_str(event, "biller_category", non_empty=False)
    elif ev_type == "CARD_TXN":
        _validate_customer(event)
        _req_str(event, "account_id", non_empty=True)
        _req_int(event, "amount", min_val=1)
        _req_str(event, "card_id", non_empty=False)
        _validate_merchant(event)
        _req_enum(event, "entry_mode", ENTRY_MODES)
    elif ev_type == "DEVICE_CHANGE":
        _validate_customer(event)
        _req_str(event, "old_device_id", non_empty=False)
        _req_str(event, "new_device_id", non_empty=False)
    elif ev_type == "LOGIN":
        _validate_customer(event)
        _req_str(event, "device_id", non_empty=False)
        _req_str(event, "geo", non_empty=False)
        _req_bool(event, "success")
    elif ev_type == "MFS_CASHOUT":
        _validate_customer(event)
        _req_str(event, "account_id", non_empty=True)
        _req_int(event, "amount", min_val=1)
        _req_str(event, "agent_id", non_empty=False)
        _req_str(event, "geo", non_empty=False)
        _validate_optional_memo(event)
    elif ev_type == "PASSWORD_RESET":
        _validate_customer(event)
        _req_str(event, "device_id", non_empty=False)
        _req_str(event, "method", non_empty=False)
    elif ev_type == "REMITTANCE_IN":
        _validate_customer(event)
        _req_str(event, "account_id", non_empty=True)
        _req_int(event, "amount", min_val=1)
        _req_str(event, "source_country", non_empty=False)
    elif ev_type == "SALARY_CREDIT":
        _validate_customer(event)
        _req_str(event, "account_id", non_empty=True)
        _req_int(event, "amount", min_val=1)
        _req_str(event, "source", non_empty=False)
    elif ev_type == "SIM_SWAP":
        _validate_customer(event)
    elif ev_type == "TRANSFER":
        _validate_customer(event)
        _req_str(event, "account_id", non_empty=True)
        _req_int(event, "amount", min_val=1)
        _req_enum(event, "rail", RAILS)
        _req_str(event, "device_id", non_empty=False)
        _req_str(event, "geo", non_empty=False)
        _validate_counterparty(event)
        _validate_optional_memo(event)

    night = nights.get(session_id)
    if night is None:
        raise ValidationError(400, "UNKNOWN_SESSION")

    if ev_type in MONEY_TYPES:
        acct = event["account_id"]
        if acct not in night.accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT")
        if ev_type == "TRANSFER" and event["rail"] == "INTERNAL":
            cp_acct = event["counterparty"]["account_id"]
            if cp_acct not in night.accounts:
                raise ValidationError(400, "UNKNOWN_ACCOUNT")


_ENVELOPE_KEYS = ("session_id", "seq", "type", "ts", "received_at")
_CUSTOMER_KEYS = ("id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo")
_COUNTERPARTY_KEYS = ("account_id", "bank", "name", "first_seen")
_BENEFICIARY_KEYS = ("account_id", "bank", "name")
_MERCHANT_KEYS = ("id", "category", "country")
_CONFIG_KEYS = ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules")

_TYPE_ALLOWED_FIELDS: dict[str, tuple[str, ...]] = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo", "memo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SESSION_START": ("config",),
    "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty", "memo"),
}


def sanitize_event(event: dict[str, Any]) -> dict[str, Any]:
    """Strip any unlisted fields (Problem Statement §7.2: ignore them)."""
    ev_type = event["type"]
    clean: dict[str, Any] = {k: event[k] for k in _ENVELOPE_KEYS if k in event}
    for k in _TYPE_ALLOWED_FIELDS.get(ev_type, ()):
        if k not in event:
            continue
        val = event[k]
        if k == "customer" and type(val) is dict:
            clean[k] = {sk: val[sk] for sk in _CUSTOMER_KEYS if sk in val}
        elif k == "counterparty" and type(val) is dict:
            clean[k] = {sk: val[sk] for sk in _COUNTERPARTY_KEYS if sk in val}
        elif k == "beneficiary" and type(val) is dict:
            clean[k] = {sk: val[sk] for sk in _BENEFICIARY_KEYS if sk in val}
        elif k == "merchant" and type(val) is dict:
            clean[k] = {sk: val[sk] for sk in _MERCHANT_KEYS if sk in val}
        elif k == "config" and type(val) is dict:
            clean[k] = {sk: val[sk] for sk in _CONFIG_KEYS if sk in val}
        else:
            clean[k] = val
    return clean
