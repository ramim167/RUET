"""Edge-case tests for the engine (no LLM needed: rules are pre-seeded).

Run:  python -m tests.test_engine
"""
import asyncio
import copy
import json
import sys
import time
import traceback
import uuid

import httpx

from app import compiler
from app.main import app

FAILS = []

# ---------------------------------------------------------------- helpers

RULES = {
    "T-HOLD-BIG": ("Hold it for the analysts as a social engineering scam and keep checking the rest when the amount is 20000 Taka or more.",
                   {"when": {"fact": "event.amount", "op": "gte", "value": 20000},
                    "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False}, "stop": False}),
    "T-DECL-HUGE": ("Decline it as an account takeover, freeze the account and keep checking the rest when the amount is more than 50000 Taka.",
                    {"when": {"fact": "event.amount", "op": "gt", "value": 50000},
                     "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": False}),
    "T-FRAUD-PAYEE": ("Decline it as mule activity and don't check any further rules when the analysts have confirmed the payee as a fraudster.",
                      {"when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                       "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": True}),
    "T-FEATS": ("Approve it with no fraud reason and keep checking the rest when all of these: the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 10 minutes before this one is 0 or more, the sum of outgoing payments in the 30 minutes before including this one is 0 or more, the number of different accounts sending to this payee in the 15 minutes before counting this one is 0 or more.",
                {"when": {"all": [{"fact": "f.out_count_10m", "op": "gte", "value": 0},
                                  {"fact": "f.out_sum_30m_inc", "op": "gte", "value": 0},
                                  {"fact": "f.senders_15m", "op": "gte", "value": 0},
                                  {"fact": "account.balance", "op": "gte", "value": 0},
                                  {"fact": "undefined.risk", "op": "gte", "value": 0}]},
                 "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": False}),
}
for _id, (text, rule) in RULES.items():
    compiler.CACHE.mem[compiler._h(text)] = compiler.normalize(rule) | {"source": "test"}


def ruleset(*ids, default=("APPROVE", "NONE")):
    return {"version": "T", "default": {"decision": default[0], "reason": default[1]},
            "rules": [{"id": i, "priority": 10 * (k + 1), "enabled": True, "text": RULES[i][0]}
                      for k, i in enumerate(ids)]}


CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 1000,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}
CUST2 = dict(CUST, id="C-2")


def ts(minute, hour=23):
    return f"2026-12-10T{hour:02d}:{minute:02d}:00+06:00"


class Night:
    def __init__(self, client, rules, accounts=None, capacity=5, gap=1500):
        self.c = client
        self.sid = "S-" + uuid.uuid4().hex[:8]
        self.rules = rules
        self.accounts = accounts or [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                                     {"account_id": "A-2", "customer_id": "C-2", "balance": 50000}]
        self.capacity = capacity
        self.gap = gap

    def start_event(self):
        return {"session_id": self.sid, "seq": 1, "type": "SESSION_START", "ts": ts(0, 22),
                "received_at": ts(0, 22),
                "config": {"night_start": ts(0, 22), "night_end": "2026-12-11T04:00:00+06:00",
                           "hold_capacity_per_hour": self.capacity, "gap_timeout_ms": self.gap,
                           "accounts": self.accounts, "rules": self.rules}}

    async def post(self, ev):
        r = await self.c.post("/decide", content=json.dumps(ev) if not isinstance(ev, (bytes, str)) else ev)
        return r.status_code, r.json()

    def ev(self, seq, typ, minute, **kw):
        e = {"session_id": self.sid, "seq": seq, "type": typ, "ts": ts(minute), "received_at": ts(minute)}
        e.update(kw)
        return e

    def transfer(self, seq, minute, amount, acct="A-1", cust=CUST, payee="X-9", rail="NPSB", first_seen=None, **kw):
        return self.ev(seq, "TRANSFER", minute, customer=cust, account_id=acct, amount=amount, rail=rail,
                       device_id="D-1", geo="Dhaka",
                       counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen}, **kw)


def check(name, cond, detail=""):
    if not cond:
        FAILS.append(f"{name}: {detail}")
        print(f"  FAIL {name} {detail}")
    else:
        print(f"  ok   {name}")


# ------------------------------------------------------------------ tests

async def t_validation(c):
    print("validation")
    n = Night(c, ruleset())
    st, b = await n.post(b"{not json")
    check("malformed", (st, b) == (400, {"error": "MALFORMED_JSON"}), (st, b))
    st, b = await n.post(b"[1,2]")
    check("array body", (st, b) == (400, {"error": "MALFORMED_JSON"}), (st, b))
    st, b = await n.post(n.ev(2, "LOGIN", 1, customer=CUST, device_id="D", geo="G", success=True))
    check("unknown session", (st, b) == (400, {"error": "UNKNOWN_SESSION"}), (st, b))
    st, b = await n.post(n.start_event())
    check("start ack", st == 200 and b["decision"] == "ACK", (st, b))
    cases = [
        ("missing type", {k: v for k, v in n.ev(2, "LOGIN", 1).items() if k != "type"}, "MISSING_FIELD"),
        ("unknown type", n.ev(2, "FOO", 1), "UNKNOWN_TYPE"),
        ("missing amount", {k: v for k, v in n.transfer(2, 1, 100).items() if k != "amount"}, "MISSING_FIELD"),
        ("null amount", n.transfer(2, 1, None), "MISSING_FIELD"),
        ("zero amount", n.transfer(2, 1, 0), "INVALID_FIELD"),
        ("negative amount", n.transfer(2, 1, -5), "INVALID_FIELD"),
        ("float amount", n.transfer(2, 1, 1.5), "INVALID_FIELD"),
        ("string amount", n.transfer(2, 1, "100"), "INVALID_FIELD"),
        ("bool amount", n.transfer(2, 1, True), "INVALID_FIELD"),
        ("bad rail", n.transfer(2, 1, 100, rail="SWIFT"), "INVALID_FIELD"),
        ("bad ts", dict(n.transfer(2, 1, 100), ts="2026-12-10 23:01:00"), "INVALID_FIELD"),
        ("bad ts tz", dict(n.transfer(2, 1, 100), ts="2026-12-10T23:01:00Z"), "INVALID_FIELD"),
        ("unknown account", n.transfer(2, 1, 100, acct="A-404"), "UNKNOWN_ACCOUNT"),
        ("internal unknown payee", n.transfer(2, 1, 100, rail="INTERNAL", payee="A-404"), "UNKNOWN_ACCOUNT"),
        ("seq zero", n.transfer(0, 1, 100), "INVALID_FIELD"),
        ("seq string", n.transfer("2", 1, 100), "INVALID_FIELD"),
        ("missing customer", {k: v for k, v in n.transfer(2, 1, 100).items() if k != "customer"}, "MISSING_FIELD"),
        ("bad segment", n.transfer(2, 1, 100, cust=dict(CUST, segment="KID")), "INVALID_FIELD"),
        ("login success not bool", n.ev(2, "LOGIN", 1, customer=CUST, device_id="D", geo="G", success="yes"), "INVALID_FIELD"),
        ("verdict bad", n.ev(2, "ANALYST_VERDICT", 1, ref_seq=1, verdict="MAYBE"), "INVALID_FIELD"),
    ]
    tr = n.transfer(2, 1, 100)
    del tr["counterparty"]["first_seen"]
    cases.append(("first_seen key missing", tr, "MISSING_FIELD"))
    for name, ev, code in cases:
        st, b = await n.post(ev)
        check(name, (st, b) == (400, {"error": code}), (st, b))
    # an invalid event does not take its seq's turn
    st, b = await n.post(n.transfer(2, 1, 100, memo=None))
    check("valid after invalid same seq (memo null ok)", st == 200 and b["decision"] == "APPROVE", (st, b))


async def t_idempotency_and_order(c):
    print("idempotency / ordering")
    n = Night(c, ruleset("T-HOLD-BIG"))
    await n.post(n.start_event())
    e2 = n.transfer(2, 1, 25000)
    st, first = await n.post(e2)
    check("hold big", first["decision"] == "HOLD" and first["balance_after"] == 75000, first)
    # rules change, duplicate must repeat the first answer
    await n.post(n.ev(3, "RULES_UPDATE", 2, rules=ruleset()))
    st, dup = await n.post(dict(e2, received_at=ts(5)))
    check("duplicate same answer after rules change", (st, dup) == (200, first), dup)
    st, b = await n.post(dict(e2, amount=26000))
    check("payload mismatch", (st, b) == (409, {"error": "PAYLOAD_MISMATCH"}), (st, b))
    # out of order: 5 before 4
    t0 = time.monotonic()
    r5, r4 = await asyncio.gather(n.post(n.transfer(5, 6, 1000)), n.post(n.transfer(4, 5, 2000)))
    check("ooo answered quickly", time.monotonic() - t0 < 1.0, time.monotonic() - t0)
    check("ooo seq4 balance", r4[1]["balance_after"] == 75000 - 2000, r4)
    check("ooo seq5 balance", r5[1]["balance_after"] == 75000 - 3000, r5)
    # lost seq 6: seq 7 waits gap timeout then proceeds
    t0 = time.monotonic()
    st, b7 = await n.post(n.transfer(7, 8, 1000))
    dt = time.monotonic() - t0
    check("gap timeout ~1.5s", 1.3 < dt < 2.5, dt)
    check("seq7 processed after gap", b7["balance_after"] == 72000 - 1000, b7)
    st, b = await n.post(n.transfer(6, 7, 1000))
    check("late copy is stale", (st, b) == (409, {"error": "STALE_SEQ"}), (st, b))
    # duplicate of a pending event while waiting
    e9 = n.transfer(9, 10, 500)
    r9a, r9b, _r8 = await asyncio.gather(n.post(e9), n.post(e9), n.post(n.transfer(8, 9, 500)))
    check("dup while pending same answer", r9a == r9b and r9a[1]["balance_after"] == 71000 - 1000, (r9a, r9b))


async def t_dup_during_processing(c):
    print("duplicate while the original is being processed")
    # a RULES_UPDATE with a text that is not cached makes the next money event wait
    slow_text = "Hold it for the analysts as an account takeover and keep checking the rest when the amount is 7777 Taka or more."
    n = Night(c, ruleset())
    await n.post(n.start_event())
    rs = {"version": "S", "default": {"decision": "APPROVE", "reason": "NONE"},
          "rules": [{"id": "S-1", "priority": 1, "enabled": True, "text": slow_text}]}
    await n.post(n.ev(2, "RULES_UPDATE", 1, rules=rs))
    e3 = n.transfer(3, 2, 8000)
    first = asyncio.ensure_future(n.post(e3))
    await asyncio.sleep(0.05)
    dups = await asyncio.gather(*(n.post(e3) for _ in range(3)))
    a = await first
    check("duplicates during processing share one answer", all(d == a for d in dups), (a, dups))
    st, b = await n.post(n.transfer(4, 3, 1))
    check("money taken once", b["balance_after"] == 100000 - 8000 - 1, b)


async def t_concurrency(c):
    print("concurrency")
    n = Night(c, ruleset(), accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}])
    await n.post(n.start_event())
    evs = [n.transfer(s, 1 + s // 10, 1000) for s in range(2, 32)]
    import random
    random.shuffle(evs)
    res = await asyncio.gather(*(n.post(e) for e in evs))
    approved = sum(1 for st, b in res if b.get("decision") == "APPROVE")
    nsf = sum(1 for st, b in res if b.get("reason_codes") == ["INSUFFICIENT_FUNDS"])
    check("exactly 10 approved", approved == 10, (approved, nsf))
    check("rest insufficient", nsf == 20, nsf)
    by_seq = {e["seq"]: b for e, (st, b) in zip(evs, res)}
    check("approved are the first 10 seqs", all(by_seq[s]["decision"] == "APPROVE" for s in range(2, 12)), "")
    check("balance never negative", min(b["balance_after"] for b in by_seq.values()) == 0, "")


async def t_isolation(c):
    print("isolation")
    nights = [Night(c, ruleset()) for _ in range(5)]
    for n in nights:
        n.sid = nights[0].sid if False else n.sid
        await n.post(n.start_event())
    res = await asyncio.gather(*(n.post(n.transfer(2, 1, 1000 * (i + 1))) for i, n in enumerate(nights)))
    check("each night own balance", [b["balance_after"] for _, b in res] == [100000 - 1000 * (i + 1) for i in range(5)], res)


async def t_capacity_freeze_verdict(c):
    print("hold capacity / freeze / verdicts")
    n = Night(c, ruleset("T-FRAUD-PAYEE", "T-DECL-HUGE", "T-HOLD-BIG"), capacity=1)
    await n.post(n.start_event())
    st, b2 = await n.post(n.transfer(2, 1, 20000, payee="X-1"))
    check("first hold", b2["decision"] == "HOLD" and b2["balance_after"] == 80000, b2)
    st, b3 = await n.post(n.transfer(3, 2, 20000, payee="X-2"))
    check("capacity exceeded -> approve", b3["decision"] == "APPROVE" and b3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
          and b3["matched_rules"] == ["T-HOLD-BIG"] and b3["balance_after"] == 60000, b3)
    # next hour: capacity again
    e4 = n.transfer(4, 5, 20000, payee="X-3")
    e4["ts"] = e4["received_at"] = "2026-12-11T00:05:00+06:00"
    st, b4 = await n.post(e4)
    check("new hour new capacity", b4["decision"] == "HOLD" and b4["balance_after"] == 40000, b4)
    # FRAUD verdict on seq 2: release + payee confirmed
    st, b5 = await n.post(dict(n.ev(5, "ANALYST_VERDICT", 0, ref_seq=2, verdict="FRAUD"),
                               ts="2026-12-11T00:06:00+06:00", received_at="2026-12-11T00:06:00+06:00"))
    check("verdict ack", b5 == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}, b5)
    e6 = n.transfer(6, 0, 100, payee="X-1")
    e6["ts"] = e6["received_at"] = "2026-12-11T00:07:00+06:00"
    st, b6 = await n.post(e6)
    check("released + confirmed fraud payee declined", b6["decision"] == "DECLINE" and b6["reason_codes"] == ["MULE_ACTIVITY"]
          and b6["balance_after"] == 60000 and b6["facts"].get("counterparty.confirmed_fraud") is True, b6)
    # repeated verdict: no more effect
    e7 = dict(n.ev(7, "ANALYST_VERDICT", 0, ref_seq=2, verdict="FRAUD"), ts="2026-12-11T00:08:00+06:00",
              received_at="2026-12-11T00:08:00+06:00")
    await n.post(e7)
    # LEGIT on seq 4 (open hold): captured, balance unchanged
    e8 = dict(n.ev(8, "ANALYST_VERDICT", 0, ref_seq=4, verdict="LEGIT"), ts="2026-12-11T00:09:00+06:00",
              received_at="2026-12-11T00:09:00+06:00")
    await n.post(e8)
    e9 = n.transfer(9, 0, 60001, payee="X-5")
    e9["ts"] = e9["received_at"] = "2026-12-11T00:10:00+06:00"
    st, b9 = await n.post(e9)
    check("insufficient funds", b9["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b9["balance_after"] == 60000, b9)
    e10 = n.transfer(10, 0, 55000, payee="X-6")
    e10["ts"] = e10["received_at"] = "2026-12-11T00:11:00+06:00"
    st, b10 = await n.post(e10)
    check("decline + freeze", b10["decision"] == "DECLINE" and b10["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
          and b10["matched_rules"] == ["T-DECL-HUGE", "T-HOLD-BIG"]
          and b10["reason_codes"] == ["ACCOUNT_TAKEOVER", "SOCIAL_ENGINEERING_SCAM"], b10)
    e11 = n.ev(11, "SALARY_CREDIT", 0, customer=CUST, account_id="A-1", amount=1000, source="ACME")
    e11["ts"] = e11["received_at"] = "2026-12-11T00:12:00+06:00"
    st, b11 = await n.post(e11)
    check("money in credited into frozen", b11["decision"] == "APPROVE" and b11["balance_after"] == 61000, b11)
    e12 = n.transfer(12, 0, 10, payee="X-7")
    e12["ts"] = e12["received_at"] = "2026-12-11T00:13:00+06:00"
    st, b12 = await n.post(e12)
    check("frozen declines", b12["reason_codes"] == ["ACCOUNT_FROZEN"] and b12["matched_rules"] == [], b12)


async def t_internal(c):
    print("internal transfers")
    n = Night(c, ruleset("T-HOLD-BIG"))
    await n.post(n.start_event())
    st, b = await n.post(n.transfer(2, 1, 1000, rail="INTERNAL", payee="A-2"))
    check("internal approve debits", b["balance_after"] == 99000, b)
    st, b = await n.post(n.transfer(3, 2, 30000, rail="INTERNAL", payee="A-2"))
    check("internal hold", b["decision"] == "HOLD", b)
    st, b = await n.post(n.transfer(4, 3, 1, acct="A-2", cust=CUST2))
    check("receiver credited by approved only", b["balance_after"] == 50000 + 1000 - 1, b)
    await n.post(n.ev(5, "ANALYST_VERDICT", 4, ref_seq=3, verdict="LEGIT"))
    st, b = await n.post(n.transfer(6, 5, 1, acct="A-2", cust=CUST2))
    check("legit credits receiver", b["balance_after"] == 50999 + 30000 - 1, b)


async def t_features(c):
    print("features / facts")
    n = Night(c, ruleset("T-FEATS"))
    await n.post(n.start_event())
    await n.post(n.transfer(2, 0, 1000, payee="X-1"))           # 23:00
    await n.post(n.transfer(3, 10, 2000, payee="X-1", acct="A-2", cust=CUST2))  # 23:10 other account
    st, b = await n.post(n.transfer(4, 10, 3000, payee="X-1"))  # 23:10, window [23:00,23:10]
    f = b["facts"]
    check("out_count_10m inclusive edge", f.get("f.out_count_10m") == 1, f)
    check("out_sum_30m_inc includes current", f.get("f.out_sum_30m_inc") == 4000, f)
    check("senders_15m distinct incl current", f.get("f.senders_15m") == 2, f)
    check("account.balance before event", f.get("account.balance") == 99000, f)
    check("undefined fact not echoed", "undefined.risk" not in f, f)
    check("no event.* echoed", not any(k.startswith("event.") for k in f), f)


async def main():
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=20)
    async with client:
        for t in (t_validation, t_idempotency_and_order, t_dup_during_processing, t_concurrency, t_isolation,
                  t_capacity_freeze_verdict, t_internal, t_features):
            try:
                await t(client)
            except Exception:
                FAILS.append(f"{t.__name__} crashed")
                traceback.print_exc()
    print(f"\n{len(FAILS)} failures")
    for f in FAILS:
        print(" -", f)
    return len(FAILS)


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
