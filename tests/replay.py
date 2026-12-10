"""Replay a Night file (format of Night_Watch_Night_0.json) against the service.

Usage:
  python -m tests.replay <night.json> [base_url]
Without base_url the app is driven in-process (no server needed).
Deliveries of an "ooo" wave are sent concurrently in the wave's order with a
small stagger; everything else is sent one by one, like the grader.
"""
import asyncio
import json
import sys
import uuid

import httpx

from app.evaluator import jeq
from app.keywords import ECHO_FACTS

GRADED = ["decision", "reason_codes", "matched_rules", "actions", "balance_after", "error"]


def compare(expected_status, expected, status, got):
    problems = []
    if status != expected_status:
        problems.append(f"status {status} != {expected_status}")
    for k in GRADED:
        if k not in expected:
            continue
        if not jeq((got or {}).get(k), expected[k]):
            problems.append(f"{k}: {(got or {}).get(k)!r} != {expected[k]!r}")
    expected_facts = expected.get("facts", {})
    actual_facts = (got or {}).get("facts", {})
    if not isinstance(actual_facts, dict):
        problems.append(f"facts must be an object, got {actual_facts!r}")
        return problems
    for name in sorted((expected_facts.keys() | actual_facts.keys()) & ECHO_FACTS):
        if name not in actual_facts:
            problems.append(f"facts.{name} missing (expected {expected_facts[name]!r})")
        elif name not in expected_facts:
            problems.append(f"facts.{name} is not read by the expected ruleset")
        elif not jeq(actual_facts[name], expected_facts[name]):
            problems.append(f"facts.{name}: {actual_facts[name]!r} != {expected_facts[name]!r}")
    return problems


async def run(path, base_url=None, session_suffix=True):
    night = json.load(open(path, encoding="utf-8"))
    if base_url:
        client = httpx.AsyncClient(base_url=base_url, timeout=15)
    else:
        from app.main import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=15)
    suffix = "-" + uuid.uuid4().hex[:6] if session_suffix else ""
    deliveries = night["deliveries"]
    for d in deliveries:
        d["event"]["session_id"] = d["event"]["session_id"] + suffix
    fails = 0
    total = 0

    async def send(d, delay=0.0):
        if delay:
            await asyncio.sleep(delay)
        r = await client.post("/decide", json=d["event"])
        return d, r.status_code, r.json()

    i = 0
    async with client:
        while i < len(deliveries):
            d = deliveries[i]
            if d.get("wave") == "ooo":
                group = [d]
                j = i + 1
                while j < len(deliveries) and deliveries[j].get("wave") == "ooo" and \
                        deliveries[j].get("block") == d.get("block"):
                    group.append(deliveries[j])
                    j += 1
                wave = next((w for w in night.get("waves", []) if w.get("kind") == "ooo"), None)
                order = wave["order"] if wave else [g["event"]["seq"] for g in group]
                by_seq = {g["event"]["seq"]: g for g in group}
                tasks = [send(by_seq[s], k * 0.03) for k, s in enumerate(order) if s in by_seq]
                results = await asyncio.gather(*tasks)
                i = j
            else:
                results = [await send(d)]
                i += 1
            for dd, st, body in results:
                total += 1
                probs = compare(dd["status"], dd["body"], st, body)
                tag = "OK " if not probs else "BAD"
                if probs:
                    fails += 1
                print(f"{tag} seq {dd['event']['seq']:>3} {dd['event']['type']:<16} -> {st} "
                      f"{json.dumps({k: body.get(k) for k in ('decision','reason_codes','matched_rules','balance_after','error') if k in body})}")
                for p in probs:
                    print("      ", p)
    print(f"\n{total - fails}/{total} deliveries match")
    return fails


if __name__ == "__main__":
    base = sys.argv[2] if len(sys.argv) > 2 else None
    sys.exit(1 if asyncio.run(run(sys.argv[1], base)) else 0)
