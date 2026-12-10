"""Hand-written rule texts (following Rule Language §1.7) with their exact compilation.

Used to measure the LLM compiler and the fallback parser.
"""
CASES = [
    ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.",
     {"when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}, {"fact": "counterparty.is_new", "op": "eq", "value": True}, {"any": [{"fact": "event.amount", "op": "gte", "value": 50000}, {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]}, "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True}),
    ("Hold it for the analysts as a social engineering scam, and keep checking the rest, when the customer is an elderly customer aged 60 or more and the memo contains any of these, ignoring case: \"invest\", \"bonus\", \"পুরস্কার\".",
     {"when": {"all": [{"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"}, {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}, {"fact": "event.memo", "op": "contains_any", "value": ["invest", "bonus", "পুরস্কার"]}]}, "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False}, "stop": False}),
    ("If the number of different accounts that sent transfers to the same payee account in the 15 minutes before this event, counting this one too, is 3 or more, decline it as mule activity and don't check any further rules.",
     {"when": {"fact": "f.senders_15m", "op": "gte", "value": 3}, "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": True}),
    ("When it is not the case that both the place of the event is the customer's home place and the payment is sent by RTGS, approve it with no fraud reason and keep checking the rest.",
     {"when": {"not": {"all": [{"fact": "txn.geo_is_home", "op": "eq", "value": True}, {"fact": "event.rail", "op": "eq", "value": "RTGS"}]}}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": False}),
    ("Decline it as card testing when the card has made 3 or more card payments of 100 Taka or less in the 10 minutes before this one and the amount is more than 5000 Taka. Keep checking the rest.",
     {"when": {"all": [{"fact": "f.small_card_10m", "op": "gte", "value": 3}, {"fact": "event.amount", "op": "gt", "value": 5000}]}, "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False}, "stop": False}),
    ("If the customer's risk score is 80 or more, hold it as an account takeover and don't check any further rules.",
     {"when": {"fact": "undefined.risk_score", "op": "gte", "value": 80}, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": True}),
    ("If the customer was last active 365 days ago or more and the amount is at least 90 percent of their average monthly outgoing amount, written as the number 90, decline it as a dormant reactivation, freeze the account, and keep checking the rest.",
     {"when": {"all": [{"fact": "event.customer.last_active_days", "op": "gte", "value": 365}, {"fact": "txn.amount_pct_of_monthly_avg", "op": "gte", "value": 90}]}, "then": {"decision": "DECLINE", "reason": "DORMANT_REACTIVATION", "freeze": True}, "stop": False}),
    ("Hold it for the analysts with no fraud reason and keep checking the rest if the memo is missing or null and the merchant's country is none of these: \"BD\".",
     {"when": {"all": [{"fact": "event.memo", "op": "is_missing", "value": None}, {"fact": "event.merchant.country", "op": "not_in", "value": ["BD"]}]}, "then": {"decision": "HOLD", "reason": "NONE", "freeze": False}, "stop": False}),
    ("If whether the payee is new equals the number 1, decline it as an account takeover and don't check any further rules.",
     {"when": {"fact": "counterparty.is_new", "op": "eq", "value": 1}, "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": True}),
    ("If the customer has failed to log in 2 or more times in the 15 minutes before this event, hold it for the analysts as an account takeover and keep checking the rest.",
     {"when": {"fact": "undefined.failed_logins_15m", "op": "gte", "value": 2}, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False}),
    ("Approve it with no fraud reason and don't check any further rules when either the payee was first paid 30 days ago or more, or the payee's account is one of these: \"X-100\", \"A-200\".",
     {"when": {"any": [{"fact": "counterparty.first_seen_days", "op": "gte", "value": 30}, {"fact": "event.counterparty.account_id", "op": "in", "value": ["X-100", "A-200"]}]}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": True}),
    ("If the sum of the outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one, including this one, is 100000 Taka or more, hold it as mule activity and keep checking the rest.",
     {"when": {"fact": "f.out_sum_30m_inc", "op": "gte", "value": 100000}, "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}),
]
