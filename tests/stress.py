"""Run many Night-0-like nights at once, each with differently worded rules
(same meaning, so the expected answers are unchanged) to exercise live LLM
compilation, rate limiting and latency under concurrency.

  python -m tests.stress http://127.0.0.1:18765 8
"""
import asyncio
import copy
import json
import sys
import time
import uuid

import httpx

from tests.replay import compare

R2_VARIANTS = [
    "Decline it as an account takeover, freeze the account, and don't check any further rules when all of these are true: the customer's SIM was swapped {a} minutes ago or less; it's a transfer to a payee this customer has never paid before; and either the amount is at least 50000 Taka or the account made at least 1 outgoing payment (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one.",
    "If three things come together, namely the latest SIM swap of the customer was {a} minutes ago or less, the payee is one this customer has never paid before, and either the amount is 50000 Taka or more or the same account already made 1 or more outgoing payments (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one, then decline it as an account takeover, freeze the account and don't check any further rules.",
]
R3_VARIANTS = [
    "Hold it for the analysts as an account takeover and keep checking the rest when both the customer has failed to log in 2 or more times in the 45 minutes before this event and the customer's SIM was swapped {a} minutes ago or less.",
    "If their SIM was swapped {a} minutes ago or less and the customer failed to log in at least 2 times in the 45 minutes before this event, hold it for the analysts as an account takeover, and keep checking the rest.",
]


async def one_night(client, base_night, k, stats):
    night = copy.deepcopy(base_night)
    sid = f"STRESS-{k}-{uuid.uuid4().hex[:6]}"
    a = 60 + k * 0  # same threshold keeps the expected answers
    for d in night["deliveries"]:
        e = d["event"]
        e["session_id"] = sid
        rs = e.get("config", {}).get("rules") or e.get("rules")
        if rs:
            for r in rs["rules"]:
                if r["id"] == "R-ATO-02":
                    r["text"] = R2_VARIANTS[k % 2].format(a=a) + " " * (k // 2)
                elif r["id"] == "R-ATO-03":
                    r["text"] = R3_VARIANTS[k % 2].format(a=a) + " " * (k // 2)
    fails = 0
    for d in night["deliveries"]:
        t0 = time.monotonic()
        if d.get("wave") == "ooo" and d["event"]["seq"] == 3:
            continue  # sent together with seq 4 below
        if d.get("wave") == "ooo" and d["event"]["seq"] == 4:
            d3 = next(x for x in night["deliveries"] if x["event"]["seq"] == 3)

            async def post(x, delay):
                await asyncio.sleep(delay)
                r = await client.post("/decide", json=x["event"])
                return x, r.status_code, r.json()
            res = await asyncio.gather(post(d, 0), post(d3, 0.05))
        else:
            r = await client.post("/decide", json=d["event"])
            res = [(d, r.status_code, r.json())]
        dt = time.monotonic() - t0
        stats.append(dt)
        for x, st, body in res:
            p = compare(x["status"], x["body"], st, body)
            if p:
                fails += 1
                print(f"night {k} seq {x['event']['seq']}: {p}")
    return fails


async def main(base, n):
    night = json.load(open("tests/data/Night_Watch_Night_0.json", encoding="utf-8"))
    stats = []
    async with httpx.AsyncClient(base_url=base, timeout=20) as client:
        t0 = time.monotonic()
        fails = await asyncio.gather(*(one_night(client, night, k, stats) for k in range(n)))
    print(f"{n} nights, {sum(fails)} failed deliveries, total {time.monotonic() - t0:.1f}s, "
          f"max request latency {max(stats):.2f}s")
    return sum(fails)


if __name__ == "__main__":
    sys.exit(bool(asyncio.run(main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 8))))
