"""Keyword table of the Night Watch rule language (Rule Language §2).

Every fact a rule may read is defined here: event fields, built-in facts and
features.  Anything not listed counts as *missing* when a rule reads it.
"""

EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT
OUT = ["TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"]

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {
    "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING", "DORMANT_REACTIVATION", "NONE",
}

# Event fields a rule may read (event.<path>).
EVENT_FIELDS = {
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band",
    "event.customer.account_age_days", "event.customer.last_active_days",
    "event.customer.avg_monthly_out", "event.customer.home_geo", "event.geo",
    "event.device_id", "event.rail", "event.memo", "event.counterparty.account_id",
    "event.counterparty.bank", "event.counterparty.name",
    "event.counterparty.first_seen", "event.agent_id", "event.card_id",
    "event.merchant.id", "event.merchant.category", "event.merchant.country",
    "event.entry_mode", "event.biller_category", "event.source",
    "event.source_country", "event.success", "event.old_device_id",
    "event.new_device_id", "event.method", "event.beneficiary.account_id",
    "event.beneficiary.bank", "event.beneficiary.name", "event.ref_seq",
    "event.verdict",
}

BUILTIN_FACTS = {
    "account.balance", "txn.hour", "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg", "counterparty.is_new",
    "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

# ---------------------------------------------------------------------------
# Feature specifications.
#   kind:    count | distinct | sum | max | latest | mins_since
#   types:   event types that qualify
#   key:     account | customer | card | device | payee  (shared with current)
#   window:  minutes (None = whole night history, for latest / mins_since)
#   inc:     whether the current event also counts if it qualifies
#   filter:  optional predicate on the past event
#   field:   value field for distinct / sum / max / latest
# ---------------------------------------------------------------------------

def _is_false(e):
    return e.get("success") is False


def _is_true(e):
    return e.get("success") is True


def _amount_gte(n):
    def f(e):
        a = e.get("amount")
        return isinstance(a, int) and not isinstance(a, bool) and a >= n
    return f


def _amount_lte(n):
    def f(e):
        a = e.get("amount")
        return isinstance(a, int) and not isinstance(a, bool) and a <= n
    return f


def _payee_new(e):
    cp = e.get("counterparty")
    return not isinstance(cp, dict) or cp.get("first_seen") is None


def F(kind, types, key, window=None, inc=False, filt=None, field=None):
    return {"kind": kind, "types": set(types), "key": key, "window": window,
            "inc": inc, "filter": filt, "field": field}


FEATURES = {
    "f.agents_90m": F("distinct", ["MFS_CASHOUT"], "account", 90, True, field="agent_id"),
    "f.bills_20m": F("count", ["BILL_PAY"], "account", 20),
    "f.card_30m": F("count", ["CARD_TXN"], "card", 30),
    "f.card_cnt_5m": F("count", ["CARD_TXN"], "card", 5),
    "f.card_count_10m": F("count", ["CARD_TXN"], "card", 10),
    "f.card_max_120m": F("max", ["CARD_TXN"], "card", 120, True, field="amount"),
    "f.card_max_30m": F("max", ["CARD_TXN"], "card", 30, field="amount"),
    "f.card_txn_15m": F("count", ["CARD_TXN"], "card", 15),
    "f.cash_count_60m": F("count", ["MFS_CASHOUT"], "customer", 60),
    "f.cash_max_45m": F("max", ["MFS_CASHOUT"], "account", 45, field="amount"),
    "f.cashouts_10m": F("count", ["MFS_CASHOUT"], "account", 10),
    "f.cp_senders_30m": F("distinct", ["TRANSFER"], "payee", 30, True, field="account_id"),
    "f.cust_amt_60m": F("sum", ["TRANSFER", "LOGIN"], "customer", 60, field="amount"),
    "f.dev_big_60m": F("count", ["TRANSFER", "MFS_CASHOUT"], "device", 60, filt=_amount_gte(10000)),
    "f.dev_fail_30m": F("count", ["LOGIN"], "device", 30, filt=_is_false),
    "f.dev_people_60m": F("distinct", ["LOGIN", "TRANSFER"], "device", 60, field="customer.id"),
    "f.devices_60m": F("distinct", ["LOGIN"], "customer", 60, field="device_id"),
    "f.failed_25m": F("count", ["LOGIN"], "customer", 25, filt=_is_false),
    "f.last_memo": F("latest", ["TRANSFER"], "account", field="memo"),
    "f.last_out_memo": F("latest", ["TRANSFER", "MFS_CASHOUT"], "account", field="memo"),
    "f.last_reset_method": F("latest", ["PASSWORD_RESET"], "customer", field="method"),
    "f.mins_since_device_change": F("mins_since", ["DEVICE_CHANGE"], "customer"),
    "f.mins_since_fail": F("mins_since", ["LOGIN"], "customer", filt=_is_false),
    "f.mins_since_login": F("mins_since", ["LOGIN"], "customer", filt=_is_true),
    "f.mins_since_out": F("mins_since", OUT, "account"),
    "f.mins_since_reset": F("mins_since", ["PASSWORD_RESET"], "customer"),
    "f.mins_since_sim_swap": F("mins_since", ["SIM_SWAP"], "customer"),
    "f.new_device": F("latest", ["DEVICE_CHANGE"], "customer", field="new_device_id"),
    "f.out_cnt_60m": F("count", OUT, "account", 60),
    "f.out_new_sum_90m": F("sum", ["TRANSFER"], "account", 90, filt=_payee_new, field="amount"),
    "f.out_sum_30m_inc": F("sum", OUT, "account", 30, True, field="amount"),
    "f.payers_60m": F("distinct", ["TRANSFER"], "payee", 60, field="account_id"),
    "f.senders_15m": F("distinct", ["TRANSFER"], "payee", 15, True, field="account_id"),
    "f.senders_to_cp_60m": F("distinct", ["TRANSFER"], "payee", 60, True, field="account_id"),
    "f.small_card_10m": F("count", ["CARD_TXN"], "card", 10, filt=_amount_lte(100)),
    "f.tr_max_60m": F("max", ["TRANSFER"], "account", 60, field="amount"),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = F("count", ["LOGIN"], "customer", _n, filt=_is_false)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = F("count", OUT, "account", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = F("sum", OUT, "account", _n, field="amount")

ALL_KEYWORDS = EVENT_FIELDS | BUILTIN_FACTS | set(FEATURES)
# Facts that are echoed in the response's `facts` object (never event.*).
ECHO_FACTS = BUILTIN_FACTS | set(FEATURES)

OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
