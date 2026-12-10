"""Unit tests for feature / fact semantics (Rule Language §1.4-§1.6, §2).

Run:  python -m tests.test_features
"""
import sys
from datetime import datetime

from app.evaluator import MISSING, FactContext, compute_feature, eval_leaf

FAILS = []


def T(m, s=0, h=23):
    return f"2026-12-10T{h:02d}:{m:02d}:{s:02d}+06:00"


def ev(typ, m, s=0, **kw):
    e = {"type": typ, "ts": T(m, s), "customer": {"id": kw.pop("cust", "C-1"), "home_geo": "Rajshahi",
                                                   "avg_monthly_out": kw.pop("avg", 30000)}}
    e.update(kw)
    return e


def hist(*events):
    return [(datetime.fromisoformat(e["ts"]).timestamp(), e) for e in events]


def check(name, got, exp):
    ok = (got is MISSING and exp is MISSING) or (got is not MISSING and exp is not MISSING and got == exp
                                                 and type(got) == type(exp))
    print(("  ok   " if ok else "  FAIL ") + name + ("" if ok else f": got {got!r}, expected {exp!r}"))
    if not ok:
        FAILS.append(name)


def feat(name, cur, *past):
    t = datetime.fromisoformat(cur["ts"]).timestamp()
    return compute_feature(name, cur, t, hist(*past))


class S:
    confirmed_fraud = {"X-BAD"}

    def available(self, a):
        return 1234


def main():
    out = lambda m, s=0, **kw: ev("TRANSFER", m, s, account_id=kw.pop("acct", "A-1"), amount=kw.pop("amount", 100),
                                  device_id=kw.pop("dev", "D-1"), geo="Dhaka",
                                  counterparty={"account_id": kw.pop("payee", "X-1"), "first_seen": kw.pop("fs", None)}, **kw)
    cur = out(30)
    print("windows")
    check("edge t-W included", feat("f.out_count_10m", cur, out(20)), 1)
    check("just outside", feat("f.out_count_10m", cur, out(19, 59)), 0)
    check("other account ignored", feat("f.out_count_10m", cur, out(25, acct="A-2")), 0)
    check("card/bill/cashout count as outgoing", feat("f.out_count_10m", cur,
          ev("CARD_TXN", 25, account_id="A-1", amount=5, card_id="K"), ev("BILL_PAY", 26, account_id="A-1", amount=5),
          ev("MFS_CASHOUT", 27, account_id="A-1", amount=5, agent_id="G")), 3)
    check("money-in not outgoing", feat("f.out_count_10m", cur, ev("SALARY_CREDIT", 25, account_id="A-1", amount=5)), 0)
    check("out_sum excludes current", feat("f.out_sum_30m", out(30, amount=7), out(10, amount=3)), 3)
    check("out_sum_30m_inc includes current", feat("f.out_sum_30m_inc", out(30, amount=7), out(10, amount=3)), 10)
    check("out_cnt_60m", feat("f.out_cnt_60m", cur, out(0), out(29)), 2)
    print("distinct")
    check("senders_15m incl current", feat("f.senders_15m", out(30, acct="A-3"), out(20, acct="A-1"), out(21, acct="A-1"), out(22, acct="A-2")), 3)
    check("payers_60m excl current", feat("f.payers_60m", out(30, acct="A-3"), out(20, acct="A-1"), out(22, acct="A-2")), 2)
    check("agents_90m incl current", feat("f.agents_90m", ev("MFS_CASHOUT", 30, account_id="A-1", amount=1, agent_id="G1"),
                                           ev("MFS_CASHOUT", 0, account_id="A-1", amount=1, agent_id="G1"),
                                           ev("MFS_CASHOUT", 10, account_id="A-1", amount=1, agent_id="G2")), 2)
    check("dev_people_60m", feat("f.dev_people_60m", out(30), ev("LOGIN", 5, device_id="D-1", success=True, cust="C-9"),
                                  out(6, cust="C-1")), 2)
    check("devices_60m", feat("f.devices_60m", cur, ev("LOGIN", 5, device_id="D-1", success=True),
                               ev("LOGIN", 6, device_id="D-2", success=False), ev("LOGIN", 7, device_id="D-2", success=True)), 2)
    print("max / sum / filters")
    card = lambda m, a, k="K1": ev("CARD_TXN", m, account_id="A-1", amount=a, card_id=k, merchant={"country": "BD"})
    check("card_max_30m missing if none", feat("f.card_max_30m", card(30, 50)), MISSING)
    check("card_max_120m incl current", feat("f.card_max_120m", card(30, 500), card(0, 100)), 500)
    check("card_max_30m excl current", feat("f.card_max_30m", card(30, 500), card(10, 100)), 100)
    check("small_card_10m <=100", feat("f.small_card_10m", card(30, 1), card(21, 100), card(22, 101), card(23, 5, "K2")), 1)
    check("dev_big_60m >=10000", feat("f.dev_big_60m", out(30), out(5, amount=10000), out(6, amount=9999),
                                      ev("MFS_CASHOUT", 7, account_id="A-1", amount=20000, agent_id="G")), 1)
    check("dev_big missing key on card", feat("f.dev_big_60m", card(30, 1)), MISSING)
    check("cust_amt_60m skips logins", feat("f.cust_amt_60m", cur, out(5, amount=40), ev("LOGIN", 6, device_id="D", success=True)), 40)
    check("out_new_sum_90m new payees only", feat("f.out_new_sum_90m", cur, out(5, amount=10), out(6, amount=20, fs="2026-01-01")), 10)
    check("failed_logins_45m", feat("f.failed_logins_45m", cur, ev("LOGIN", 0, device_id="D", success=False),
                                     ev("LOGIN", 1, device_id="D", success=True)), 1)
    print("latest / mins_since")
    check("mins_since floors", feat("f.mins_since_sim_swap", out(30), ev("SIM_SWAP", 20, 1)), 9)
    check("mins_since latest", feat("f.mins_since_sim_swap", out(30), ev("SIM_SWAP", 1), ev("SIM_SWAP", 20)), 10)
    check("mins_since missing", feat("f.mins_since_sim_swap", out(30)), MISSING)
    check("last_memo latest null -> missing", feat("f.last_memo", cur, out(1, memo="gift"), out(2, memo=None)), MISSING)
    check("last_out_memo includes cashout", feat("f.last_out_memo", cur, out(1, memo="a"),
                                                  ev("MFS_CASHOUT", 2, account_id="A-1", amount=1, agent_id="G", memo="b")), "b")
    check("new_device", feat("f.new_device", cur, ev("DEVICE_CHANGE", 1, old_device_id="D-0", new_device_id="D-9")), "D-9")
    check("last_reset_method", feat("f.last_reset_method", cur, ev("PASSWORD_RESET", 1, device_id="D", method="SMS_OTP"),
                                     ev("PASSWORD_RESET", 2, device_id="D", method="CALL_CENTER")), "CALL_CENTER")
    print("built-ins")
    s = S()
    c = out(30, payee="X-BAD", fs="2026-12-01", amount=45000)
    ctx = FactContext(c, datetime.fromisoformat(c["ts"]).timestamp(),
                      hist(ev("BENEFICIARY_ADD", 10, beneficiary={"account_id": "X-BAD"})), s)
    check("first_seen_days calendar", ctx.get("counterparty.first_seen_days"), 9)
    check("is_new false", ctx.get("counterparty.is_new"), False)
    check("confirmed_fraud", ctx.get("counterparty.confirmed_fraud"), True)
    check("mins_since_beneficiary_add", ctx.get("counterparty.mins_since_beneficiary_add"), 20)
    check("pct of monthly avg floor", ctx.get("txn.amount_pct_of_monthly_avg"), 150)
    check("txn.hour", ctx.get("txn.hour"), 23)
    check("geo_is_home false", ctx.get("txn.geo_is_home"), False)
    check("account.balance", ctx.get("account.balance"), 1234)
    cc = card(30, 5)
    ctx2 = FactContext(cc, 0, [], s)
    check("geo_is_home missing on card", ctx2.get("txn.geo_is_home"), MISSING)
    check("counterparty.* missing on card", ctx2.get("counterparty.is_new"), MISSING)
    check("avg 0 -> max(1, avg)", FactContext(ev("BILL_PAY", 1, account_id="A-1", amount=3, avg=0), 0, [], s)
          .get("txn.amount_pct_of_monthly_avg"), 300)
    print("operators")
    ctx3 = FactContext(dict(out(30, memo="  Invest NOW "), success=True), 0, [], s)
    L = lambda f, op, v: eval_leaf({"fact": f, "op": op, "value": v}, ctx3)
    check("bool not number", L("counterparty.is_new", "eq", 1), False)
    check("neq type mismatch false", L("event.amount", "neq", "100"), False)
    check("neq missing false", L("event.merchant.country", "neq", "BD"), False)
    check("not_in missing false", L("event.merchant.country", "not_in", ["BD"]), False)
    check("not_in empty true", L("event.account_id", "not_in", []), True)
    check("in empty false", L("event.account_id", "in", []), False)
    check("not_in on missing rail false", L("event.rail", "not_in", []), False)
    check("contains_any case-insensitive", L("event.memo", "contains_any", ["invest"]), True)
    check("contains_any empty string matches", L("event.memo", "contains_any", [""]), True)
    check("contains_any empty list false", L("event.memo", "contains_any", []), False)
    check("contains_any on number false", L("event.amount", "contains_any", ["1"]), False)
    check("is_missing on null first_seen", L("event.counterparty.first_seen", "is_missing", None), True)
    check("gte on bool false", L("counterparty.is_new", "gte", 0), False)
    check("undefined fact missing", L("undefined.risk", "is_missing", None), True)
    check("in mixed types", L("event.amount", "in", ["100", 100]), True)
    check("eq string exact case", L("event.account_id", "eq", "a-1"), False)
    print(f"\n{len(FAILS)} failures")
    return len(FAILS)


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
