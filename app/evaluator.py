"""Fact computation and rule evaluation (Rule Language §1.3-§1.6)."""
import math
import unicodedata
from datetime import date, datetime

from .keywords import BUILTIN_FACTS, EVENT_FIELDS, FEATURES, MONEY_OUT


class _Missing:
    def __repr__(self):
        return "MISSING"


MISSING = _Missing()


def is_num(v):
    return isinstance(v, int) and not isinstance(v, bool)


def jtype(v):
    """JSON type of a value: bool, number, string, null, array, object."""
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if v is None:
        return "null"
    if isinstance(v, list):
        return "array"
    return "object"


def jeq(a, b):
    """Strict JSON equality: same JSON type and same value."""
    ta, tb = jtype(a), jtype(b)
    if ta != tb:
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(jeq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(jeq(a[k], b[k]) for k in a)
    return a == b


def json_key(value):
    """Hashable identity with strict JSON types, including nested containers."""
    kind = jtype(value)
    if isinstance(value, list):
        value = tuple(json_key(v) for v in value)
    elif isinstance(value, dict):
        value = tuple((k, json_key(v)) for k, v in sorted(value.items()))
    return kind, value


def get_path(obj, path):
    cur = obj
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return MISSING
        cur = cur[p]
    if cur is None:
        return MISSING
    return cur


# --------------------------------------------------------------------------
# Feature keys
# --------------------------------------------------------------------------

def key_of(ev, key):
    if key == "account":
        v = ev.get("account_id")
    elif key == "customer":
        c = ev.get("customer")
        v = c.get("id") if isinstance(c, dict) else None
    elif key == "card":
        v = ev.get("card_id")
    elif key == "device":
        v = ev.get("device_id")
    elif key == "payee":
        cp = ev.get("counterparty")
        v = cp.get("account_id") if isinstance(cp, dict) else None
    else:
        v = None
    return MISSING if v is None else v


def _field(ev, field):
    v = get_path(ev, field)
    return v


def compute_feature(name, ev, t, history):
    """Compute feature `name` for current event `ev` (time t) over history.

    history: list of (t_seconds, event) for every valid processed event of the
    night, in seq order.  Returns a value or MISSING.
    """
    spec = FEATURES[name]
    k = key_of(ev, spec["key"])
    if k is MISSING:
        return MISSING
    kind = spec["kind"]
    types = spec["types"]
    filt = spec["filter"]
    window = spec["window"]
    lo = t - window * 60 if window is not None else None
    if hasattr(history, 'candidates'):
        history = history.candidates(spec['key'], k, types, lo, t if lo is not None else None)

    def qualifies(pe, pt):
        if pe.get("type") not in types:
            return False
        pk = key_of(pe, spec["key"])
        if pk is MISSING or not jeq(pk, k):
            return False
        if lo is not None and not (lo <= pt <= t):
            return False
        if filt is not None and not filt(pe):
            return False
        return True

    if kind in ("latest", "mins_since"):
        latest = None
        latest_t = None
        for pt, pe in history:
            if qualifies(pe, pt):
                latest, latest_t = pe, pt  # history is in seq order
        if latest is None:
            return MISSING
        if kind == "mins_since":
            return int(math.floor((t - latest_t) / 60))
        v = _field(latest, spec["field"])
        return v

    items = [pe for pt, pe in history if qualifies(pe, pt)]
    if spec["inc"] and qualifies(ev, t):
        items.append(ev)

    if kind == "count":
        return len(items)
    if kind == "distinct":
        seen = set()
        for pe in items:
            v = _field(pe, spec["field"])
            if v is MISSING:
                continue
            seen.add(json_key(v))
        return len(seen)
    if kind == "sum":
        s = 0
        for pe in items:
            v = _field(pe, spec["field"])
            if is_num(v):
                s += v
        return s
    if kind == "max":
        vals = [v for v in (_field(pe, spec["field"]) for pe in items) if is_num(v)]
        return max(vals) if vals else MISSING
    return MISSING


# --------------------------------------------------------------------------
# Fact context
# --------------------------------------------------------------------------

class FactContext:
    """Lazily computes and memoises every fact for one event."""

    def __init__(self, ev, t, history, session):
        self.ev = ev
        self.t = t
        self.history = history
        self.session = session
        self.cache = {}

    def get(self, name):
        if name in self.cache:
            return self.cache[name]
        v = self._compute(name)
        self.cache[name] = v
        return v

    def _compute(self, name):
        ev = self.ev
        if not isinstance(name, str):
            return MISSING
        if name in EVENT_FIELDS:
            return get_path(ev, name[len("event."):])
        if name in FEATURES:
            return compute_feature(name, ev, self.t, self.history)
        if name in BUILTIN_FACTS:
            return self._builtin(name)
        return MISSING

    def _builtin(self, name):
        ev = self.ev
        typ = ev.get("type")
        money_out = typ in MONEY_OUT
        if name == "account.balance":
            if not money_out:
                return MISSING
            return self.session.available(ev.get("account_id"))
        if name == "txn.hour":
            if not money_out:
                return MISSING
            return datetime.fromisoformat(ev["ts"]).hour
        if name == "txn.geo_is_home":
            if not money_out or ev.get("geo") is None:
                return MISSING
            home = (ev.get("customer") or {}).get("home_geo")
            return ev.get("geo") == home
        if name == "txn.amount_pct_of_monthly_avg":
            if not money_out:
                return MISSING
            avg = (ev.get("customer") or {}).get("avg_monthly_out")
            if not is_num(avg):
                return MISSING
            return (ev["amount"] * 100) // max(1, avg)
        # counterparty.* : transfers only
        if typ != "TRANSFER":
            return MISSING
        cp = ev.get("counterparty") or {}
        if name == "counterparty.is_new":
            return cp.get("first_seen") is None
        if name == "counterparty.first_seen_days":
            fs = cp.get("first_seen")
            if fs is None:
                return MISSING
            d_ev = datetime.fromisoformat(ev["ts"]).date()
            return (d_ev - date.fromisoformat(fs)).days
        if name == "counterparty.confirmed_fraud":
            return cp.get("account_id") in self.session.confirmed_fraud
        if name == "counterparty.mins_since_beneficiary_add":
            payee = cp.get("account_id")
            cust = (ev.get("customer") or {}).get("id")
            latest_t = None
            history = self.history
            if hasattr(history, 'candidates'):
                history = history.candidates('customer', cust, {'BENEFICIARY_ADD'})
            for pt, pe in history:
                if pe.get("type") != "BENEFICIARY_ADD":
                    continue
                if (pe.get("customer") or {}).get("id") != cust:
                    continue
                b = pe.get("beneficiary") or {}
                if b.get("account_id") is not None and jeq(b.get("account_id"), payee):
                    latest_t = pt
            if latest_t is None:
                return MISSING
            return int(math.floor((self.t - latest_t) / 60))
        return MISSING


# --------------------------------------------------------------------------
# Conditions
# --------------------------------------------------------------------------

def _nfc_lower(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(cond, ctx):
    op = cond.get("op")
    v = ctx.get(cond.get("fact"))
    value = cond.get("value")
    if op == "is_missing":
        return v is MISSING or v is None
    if v is MISSING or v is None:
        return False
    if op == "eq":
        return jeq(v, value)
    if op == "neq":
        if jtype(v) != jtype(value):
            return False
        return v != value
    if op in ("gt", "gte", "lt", "lte"):
        if not is_num(v) or not is_num(value):
            return False
        if op == "gt":
            return v > value
        if op == "gte":
            return v >= value
        if op == "lt":
            return v < value
        return v <= value
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        found = any(jeq(v, x) for x in value)
        return found if op == "in" else not found
    if op == "contains_any":
        if not isinstance(v, str) or not isinstance(value, list):
            return False
        hay = _nfc_lower(v)
        for x in value:
            if isinstance(x, str) and _nfc_lower(x) in hay:
                return True
        return False
    return False


def eval_cond(cond, ctx):
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_cond(c, ctx) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, ctx) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], ctx)
    if "fact" in cond:
        return eval_leaf(cond, ctx)
    return False


def facts_read(cond, out):
    """Collect every fact keyword a condition reads, in order of appearance."""
    if not isinstance(cond, dict):
        return out
    if "all" in cond:
        for c in cond["all"]:
            facts_read(c, out)
    elif "any" in cond:
        for c in cond["any"]:
            facts_read(c, out)
    elif "not" in cond:
        facts_read(cond["not"], out)
    elif "fact" in cond:
        f = cond["fact"]
        if isinstance(f, str) and f not in out:
            out.append(f)
    return out
