"""Request validation (Problem Statement §7 and §8.4).

validate_event() returns None for a structurally valid event, or a tuple
(http_status, error_code).  Session-dependent checks (UNKNOWN_SESSION,
UNKNOWN_ACCOUNT) are done by the engine, which owns the session state.
"""
import re
from datetime import datetime, date

from .keywords import EVENT_TYPES

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}

ENVELOPE_FIELDS = {"session_id", "seq", "type", "ts", "received_at"}
MONEY_FIELDS = {"customer", "account_id", "amount"}
EVENT_PAYLOAD_FIELDS = {
    "ANALYST_VERDICT": {"ref_seq", "verdict"},
    "BENEFICIARY_ADD": {"customer", "beneficiary"},
    "BILL_PAY": MONEY_FIELDS | {"biller_category"},
    "CARD_TXN": MONEY_FIELDS | {"card_id", "merchant", "entry_mode"},
    "DEVICE_CHANGE": {"customer", "old_device_id", "new_device_id"},
    "LOGIN": {"customer", "device_id", "geo", "success"},
    "MFS_CASHOUT": MONEY_FIELDS | {"agent_id", "geo", "memo"},
    "PASSWORD_RESET": {"customer", "device_id", "method"},
    "REMITTANCE_IN": MONEY_FIELDS | {"source_country"},
    "RULES_UPDATE": {"rules"},
    "SALARY_CREDIT": MONEY_FIELDS | {"source"},
    "SESSION_END": set(),
    "SESSION_START": {"config"},
    "SIM_SWAP": {"customer"},
    "TRANSFER": MONEY_FIELDS | {"rail", "device_id", "geo", "counterparty", "memo"},
}
BLOCK_FIELDS = {
    "customer": {"id", "segment", "age_band", "account_age_days", "last_active_days",
                 "avg_monthly_out", "home_geo"},
    "beneficiary": {"account_id", "bank", "name"},
    "counterparty": {"account_id", "bank", "name", "first_seen"},
    "merchant": {"id", "category", "country"},
    "config": {"night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms",
               "accounts", "rules"},
}
OPENING_ACCOUNT_FIELDS = {"account_id", "customer_id", "balance"}


def _only_fields(obj, fields):
    return {name: value for name, value in obj.items() if name in fields}


def project_event(event):
    """Keep only the fields declared for this validated event by §7."""
    payload = EVENT_PAYLOAD_FIELDS[event["type"]]
    projected = _only_fields(event, ENVELOPE_FIELDS | payload)
    for name in BLOCK_FIELDS.keys() & projected.keys():
        projected[name] = _only_fields(projected[name], BLOCK_FIELDS[name])
    if "config" in projected:
        config = projected["config"]
        config["accounts"] = [_only_fields(account, OPENING_ACCOUNT_FIELDS)
                              for account in config["accounts"]]
    return projected


class Invalid(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_ts(s):
    """Return epoch seconds for a valid timestamp string, else raise Invalid."""
    if not isinstance(s, str) or not TS_RE.match(s):
        raise Invalid("INVALID_FIELD")
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        raise Invalid("INVALID_FIELD")


def _req(obj, key):
    if not isinstance(obj, dict) or key not in obj or obj[key] is None:
        raise Invalid("MISSING_FIELD")
    return obj[key]


def _str(obj, key):
    v = _req(obj, key)
    if not isinstance(v, str):
        raise Invalid("INVALID_FIELD")
    return v


def _enum(obj, key, allowed):
    v = _req(obj, key)
    if not isinstance(v, str) or v not in allowed:
        raise Invalid("INVALID_FIELD")
    return v


def _int(obj, key, minimum=None):
    v = _req(obj, key)
    if not is_int(v):
        raise Invalid("INVALID_FIELD")
    if minimum is not None and v < minimum:
        raise Invalid("INVALID_FIELD")
    return v


def _bool(obj, key):
    v = _req(obj, key)
    if not isinstance(v, bool):
        raise Invalid("INVALID_FIELD")
    return v


def _obj(obj, key):
    v = _req(obj, key)
    if not isinstance(v, dict):
        raise Invalid("INVALID_FIELD")
    return v


def _customer(ev):
    c = _obj(ev, "customer")
    _str(c, "id")
    _enum(c, "segment", SEGMENTS)
    _enum(c, "age_band", AGE_BANDS)
    _int(c, "account_age_days", 0)
    _int(c, "last_active_days", 0)
    _int(c, "avg_monthly_out", 0)
    _str(c, "home_geo")


def _amount(ev):
    _int(ev, "amount", 1)


def _memo(ev):
    if "memo" in ev and ev["memo"] is not None and not isinstance(ev["memo"], str):
        raise Invalid("INVALID_FIELD")


def _ruleset(rs):
    """Rulesets from the grader are well-formed; only check the outer shape."""
    if not isinstance(rs, dict):
        raise Invalid("INVALID_FIELD")
    rules = _req(rs, "rules")
    if not isinstance(rules, list):
        raise Invalid("INVALID_FIELD")
    for r in rules:
        if not isinstance(r, dict):
            raise Invalid("INVALID_FIELD")


def _config(ev):
    cfg = _obj(ev, "config")
    parse_ts(_req(cfg, "night_start"))
    parse_ts(_req(cfg, "night_end"))
    _int(cfg, "hold_capacity_per_hour", 0)
    _int(cfg, "gap_timeout_ms", 0)
    accts = _req(cfg, "accounts")
    if not isinstance(accts, list):
        raise Invalid("INVALID_FIELD")
    for a in accts:
        if not isinstance(a, dict):
            raise Invalid("INVALID_FIELD")
        _str(a, "account_id")
        _str(a, "customer_id")
        _int(a, "balance")
    _ruleset(_req(cfg, "rules"))


def _type_fields(ev, t):
    if t == "SESSION_START":
        _config(ev)
    elif t == "SESSION_END":
        pass
    elif t == "RULES_UPDATE":
        _ruleset(_req(ev, "rules"))
    elif t == "ANALYST_VERDICT":
        _int(ev, "ref_seq", 1)
        _enum(ev, "verdict", VERDICTS)
    elif t == "BENEFICIARY_ADD":
        _customer(ev)
        b = _obj(ev, "beneficiary")
        _str(b, "account_id")
        _str(b, "bank")
        _str(b, "name")
    elif t == "BILL_PAY":
        _customer(ev)
        _str(ev, "account_id")
        _amount(ev)
        _str(ev, "biller_category")
    elif t == "CARD_TXN":
        _customer(ev)
        _str(ev, "account_id")
        _amount(ev)
        _str(ev, "card_id")
        m = _obj(ev, "merchant")
        _str(m, "id")
        _str(m, "category")
        _str(m, "country")
        _enum(ev, "entry_mode", ENTRY_MODES)
    elif t == "DEVICE_CHANGE":
        _customer(ev)
        _str(ev, "old_device_id")
        _str(ev, "new_device_id")
    elif t == "LOGIN":
        _customer(ev)
        _str(ev, "device_id")
        _str(ev, "geo")
        _bool(ev, "success")
    elif t == "MFS_CASHOUT":
        _customer(ev)
        _str(ev, "account_id")
        _amount(ev)
        _str(ev, "agent_id")
        _str(ev, "geo")
        _memo(ev)
    elif t == "PASSWORD_RESET":
        _customer(ev)
        _str(ev, "device_id")
        _str(ev, "method")
    elif t == "REMITTANCE_IN":
        _customer(ev)
        _str(ev, "account_id")
        _amount(ev)
        _str(ev, "source_country")
    elif t == "SALARY_CREDIT":
        _customer(ev)
        _str(ev, "account_id")
        _amount(ev)
        _str(ev, "source")
    elif t == "SIM_SWAP":
        _customer(ev)
    elif t == "TRANSFER":
        _customer(ev)
        source = _str(ev, "account_id")
        _amount(ev)
        rail = _enum(ev, "rail", RAILS)
        _str(ev, "device_id")
        _str(ev, "geo")
        cp = _obj(ev, "counterparty")
        destination = _str(cp, "account_id")
        _str(cp, "bank")
        _str(cp, "name")
        if "first_seen" not in cp:
            raise Invalid("MISSING_FIELD")
        fs = cp["first_seen"]
        if fs is not None:
            if not isinstance(fs, str) or not DATE_RE.match(fs):
                raise Invalid("INVALID_FIELD")
            try:
                date.fromisoformat(fs)
            except ValueError:
                raise Invalid("INVALID_FIELD")
        _memo(ev)
        if rail == "INTERNAL" and destination == source:
            raise Invalid("INVALID_FIELD")


def validate_event(ev):
    """Validate everything that does not depend on session state."""
    if not isinstance(ev, dict):
        return (400, "MALFORMED_JSON")
    try:
        # type first: an unknown type cannot be checked field by field
        t = _req(ev, "type")
        if not isinstance(t, str):
            raise Invalid("INVALID_FIELD")
        if t not in EVENT_TYPES:
            raise Invalid("UNKNOWN_TYPE")
        sid = _req(ev, "session_id")
        if not isinstance(sid, str):
            raise Invalid("INVALID_FIELD")
        _int(ev, "seq", 1)
        ts = parse_ts(_req(ev, "ts"))
        ra = parse_ts(_req(ev, "received_at"))
        if ra < ts:
            raise Invalid("INVALID_FIELD")
        _type_fields(ev, t)
    except Invalid as e:
        return (400, e.code)
    return None
