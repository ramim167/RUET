"""More rule texts covering the feature table (desk conventions, §1.7)."""


def R(when, d, r, stop, freeze=False):
    return {"when": when, "then": {"decision": d, "reason": r, "freeze": freeze}, "stop": stop}


def L(f, op, v):
    return {"fact": f, "op": op, "value": v}


CASES2 = [
    ("If the account has used 3 or more different MFS agents for its MFS cash-outs in the 90 minutes before this event, counting this one, hold it as mule activity and keep checking the rest.",
     R(L("f.agents_90m", "gte", 3), "HOLD", "MULE_ACTIVITY", False)),
    ("Decline it as card testing and don't check any further rules when the same card made 4 or more card payments in the 5 minutes before this one.",
     R(L("f.card_cnt_5m", "gte", 4), "DECLINE", "CARD_TESTING", True)),
    ("If the largest card payment on the same card in the 120 minutes before this one, including this one, is more than 20000 Taka, hold it as card testing and keep checking the rest.",
     R(L("f.card_max_120m", "gt", 20000), "HOLD", "CARD_TESTING", False)),
    ("When the customer has made 2 or more MFS cash-outs in the 60 minutes before this one and the place of the event is not the customer's home place, which means whether it is at home is false, decline it as an account takeover and keep checking the rest.",
     R({"all": [L("f.cash_count_60m", "gte", 2), L("txn.geo_is_home", "eq", False)]}, "DECLINE", "ACCOUNT_TAKEOVER", False)),
    ("If 4 or more different accounts sent transfers to the same payee account in the 30 minutes before this one, counting this one, decline it as mule activity, freeze the account and don't check any further rules.",
     R(L("f.cp_senders_30m", "gte", 4), "DECLINE", "MULE_ACTIVITY", True, True)),
    ("Hold it for the analysts as an account takeover and keep checking the rest if the same device made 2 or more transfers or MFS cash-outs of at least 10000 Taka in the 60 minutes before this one.",
     R(L("f.dev_big_60m", "gte", 2), "HOLD", "ACCOUNT_TAKEOVER", False)),
    ("If there were 3 or more failed logins on the same device in the 30 minutes before this event, decline it as an account takeover and don't check any further rules.",
     R(L("f.dev_fail_30m", "gte", 3), "DECLINE", "ACCOUNT_TAKEOVER", True)),
    ("If 3 or more different customers used the same device for logins or transfers in the 60 minutes before this one, hold it as mule activity and keep checking the rest.",
     R(L("f.dev_people_60m", "gte", 3), "HOLD", "MULE_ACTIVITY", False)),
    ("Decline it as an account takeover and keep checking the rest when the customer logged in from 3 or more different devices in the 60 minutes before this event.",
     R(L("f.devices_60m", "gte", 3), "DECLINE", "ACCOUNT_TAKEOVER", False)),
    ("If the customer failed to log in 3 or more times in the 25 minutes before this event, hold it as an account takeover, and keep checking the rest.",
     R(L("f.failed_25m", "gte", 3), "HOLD", "ACCOUNT_TAKEOVER", False)),
    ("If the memo of the account's latest earlier transfer contains any of these, ignoring case: \"gift\", \"lottery\", hold it as a social engineering scam and keep checking the rest.",
     R(L("f.last_memo", "contains_any", ["gift", "lottery"]), "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
    ("When the customer's latest password reset was done by \"CALL_CENTER\" and the customer's password was reset 30 minutes ago or less, decline it as an account takeover, freeze the account, and don't check any further rules.",
     R({"all": [L("f.last_reset_method", "eq", "CALL_CENTER"), L("f.mins_since_reset", "lte", 30)]}, "DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    ("If the customer changed their device 20 minutes ago or less and this transfer comes from a device that is something other than the new device of that latest device change, hold it as an account takeover and keep checking the rest.",
     None),
    ("If the account made its latest outgoing payment (a transfer, MFS cash-out, card payment or bill payment) 1 minutes ago or less, hold it as mule activity and keep checking the rest.",
     R(L("f.mins_since_out", "lte", 1), "HOLD", "MULE_ACTIVITY", False)),
    ("If the account made 5 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 60 minutes before this one, decline it as mule activity and keep checking the rest.",
     R(L("f.out_cnt_60m", "gte", 5), "DECLINE", "MULE_ACTIVITY", False)),
    ("Hold it as a social engineering scam and keep checking the rest if the total of the account's transfers to payees it had never paid before in the 90 minutes before this one is 50000 Taka or more.",
     R(L("f.out_new_sum_90m", "gte", 50000), "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
    ("If 2 or more different accounts sent transfers to the same payee account in the 60 minutes before this one, not counting this one, hold it as mule activity and keep checking the rest.",
     R(L("f.payers_60m", "gte", 2), "HOLD", "MULE_ACTIVITY", False)),
    ("If the largest transfer from the same account in the 60 minutes before this one is less than 1000 Taka and the amount is 40000 Taka or more, hold it as an account takeover and keep checking the rest.",
     R({"all": [L("f.tr_max_60m", "lt", 1000), L("event.amount", "gte", 40000)]}, "HOLD", "ACCOUNT_TAKEOVER", False)),
    ("If the customer added this payee as a beneficiary 10 minutes ago or less, hold it as a social engineering scam and keep checking the rest.",
     R(L("counterparty.mins_since_beneficiary_add", "lte", 10), "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
    ("Decline it as a dormant reactivation and don't check any further rules when the hour on a Dhaka clock is 2 or more and the hour is 4 or less, and the amount is more than what the customer could still spend minus nothing, that is the available balance is less than 100000 Taka.",
     None),
    ("If the sum of the outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 60 minutes before this one, not counting this one, is 80000 Taka or more, hold it as mule activity and keep checking the rest.",
     R(L("f.out_sum_60m", "gte", 80000), "HOLD", "MULE_ACTIVITY", False)),
    ("If the customer's last successful login was 5 minutes ago or less and their last failed login was 10 minutes ago or less, hold it as an account takeover and keep checking the rest.",
     R({"all": [L("f.mins_since_login", "lte", 5), L("f.mins_since_fail", "lte", 10)]}, "HOLD", "ACCOUNT_TAKEOVER", False)),
    ("If the account made 2 or more bill payments in the 20 minutes before this one, approve it with no fraud reason and keep checking the rest.",
     R(L("f.bills_20m", "gte", 2), "APPROVE", "NONE", False)),
    ("If the customer's sum of amounts over transfers or logins in the 60 minutes before this one is more than 70000 Taka, hold it as an account takeover and keep checking the rest.",
     R(L("f.cust_amt_60m", "gt", 70000), "HOLD", "ACCOUNT_TAKEOVER", False)),
]
CASES2 = [c for c in CASES2 if c[1] is not None]
