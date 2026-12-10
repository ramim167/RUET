"""Grouping / empty-list / typing edge cases (desk conventions, §1.7)."""
from tests.compiler_cases2 import L, R

CASES3 = [
    ("Hold it for the analysts as mule activity and keep checking the rest when any one of these: the amount is 30000 Taka or more; the payee's bank is \"Unknown Bank\"; or the customer is a student.",
     R({"any": [L("event.amount", "gte", 30000), L("event.counterparty.bank", "eq", "Unknown Bank"),
                L("event.customer.segment", "eq", "STUDENT")]}, "HOLD", "MULE_ACTIVITY", False)),
    ("If it is not the case that either the memo is missing or null or the memo contains any of these, ignoring case: \"rent\", \"bazar\", then hold it as a social engineering scam and keep checking the rest.",
     R({"not": {"any": [L("event.memo", "is_missing", None), L("event.memo", "contains_any", ["rent", "bazar"])]}},
       "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
    ("If the rail is one of an empty list of values, which is never true, decline it as an account takeover and don't check any further rules.",
     R(L("event.rail", "in", []), "DECLINE", "ACCOUNT_TAKEOVER", True)),
    ("Approve it with no fraud reason and keep checking the rest when all of an empty list of conditions are met, which is always true.",
     R({"all": []}, "APPROVE", "NONE", False)),
    ("If the customer's home place is the string \"7000\", hold it as a dormant reactivation and keep checking the rest.",
     R(L("event.customer.home_geo", "eq", "7000"), "HOLD", "DORMANT_REACTIVATION", False)),
    ("Decline it as card testing and keep checking the rest if both the merchant's country is something other than \"BD\" and the card was used at a point of sale.",
     R({"all": [L("event.merchant.country", "neq", "BD"), L("event.entry_mode", "eq", "POS")]}, "DECLINE", "CARD_TESTING", False)),
    ("When the hour on a clock in Dhaka is less than 5 and the amount is more than 3 times... no: when the hour on a clock in Dhaka is less than 5 and the account has been open for less than 30 days, hold it as mule activity and keep checking the rest.",
     None),
    ("When the hour on a clock in Dhaka when the event happened is less than 5 and the customer's account was opened less than 30 days ago, hold it as mule activity and keep checking the rest.",
     R({"all": [L("txn.hour", "lt", 5), L("event.customer.account_age_days", "lt", 30)]}, "HOLD", "MULE_ACTIVITY", False)),
    ("If the remittance came from one of these countries: \"AE\", \"SA\", \"MY\", approve it with no fraud reason and don't check any further rules.",
     R(L("event.source_country", "in", ["AE", "SA", "MY"]), "APPROVE", "NONE", True)),
    ("Decline it as a dormant reactivation, freeze the account, and don't check any further rules if three things hold: the customer was last active 180 days ago or more, the amount is at least 200 percent of the customer's average monthly outgoing amount, and the event was not made in the customer's home place.",
     R({"all": [L("event.customer.last_active_days", "gte", 180), L("txn.amount_pct_of_monthly_avg", "gte", 200),
                L("txn.geo_is_home", "eq", False)]}, "DECLINE", "DORMANT_REACTIVATION", True, True)),
    ("If the what the customer could still spend from the account just before this event is less than 5000 Taka, hold it with no fraud reason and keep checking the rest.",
     R(L("account.balance", "lt", 5000), "HOLD", "NONE", False)),
]
CASES3 = [c for c in CASES3 if c[1] is not None]
