"""Night Watch engine: sessions, ordering, ledger and the decision pipeline.

Concurrency model
-----------------
One asyncio event loop, one worker process.  Every session (night) has its
own processor task that applies events strictly in seq order, one at a time,
so balances can never race.  Requests only park a future and wait for it.
"""
import asyncio
import json
import logging
import time
from datetime import datetime

from .compiler import compile_ruleset
from .evaluator import MISSING, FactContext, eval_cond, facts_read
from .keywords import ECHO_FACTS, MONEY_IN, MONEY_OUT
from .history import EventHistory
from .validation import project_event, validate_event

log = logging.getLogger("nightwatch.engine")

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
SESSION_IDLE_TTL = 6 * 3600  # forget a night 6 h after its last event


def canonical(ev):
    """Payload identity for duplicate detection (received_at is network data)."""
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def ack():
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def err(status, code):
    return status, {"error": code}


class Pending:
    __slots__ = ("event", "canon", "future", "arrived")

    def __init__(self, event, canon, future, arrived):
        self.event = event
        self.canon = canon
        self.future = future
        self.arrived = arrived


class Session:
    def __init__(self, ev):
        cfg = ev["config"]
        self.id = ev["session_id"]
        self.config = cfg
        self.gap = max(0, cfg["gap_timeout_ms"]) / 1000.0
        self.capacity = cfg["hold_capacity_per_hour"]
        self.balance = {}
        self.owner = {}
        for a in cfg["accounts"]:
            self.balance[a["account_id"]] = a["balance"]
            self.owner[a["account_id"]] = a["customer_id"]
        self.frozen = set()
        self.responses = {}        # seq -> (status, body)
        self.canon = {}            # seq -> canonical payload of the stored event
        self.pending = {}          # seq -> Pending (arrived, waiting for its turn)
        self.next_seq = 1
        self.history = EventHistory()  # every processed valid event, independently of live rules
        self.events = {}           # seq -> processed event
        self.holds = {}            # seq -> open/closed hold record
        self.hold_used = {}        # (date, hour) -> holds taken
        self.confirmed_fraud = set()
        # A failed SESSION_START still creates a night with its supplied default.
        self.ruleset = {"version": cfg["rules"]["version"],
                        "default": dict(cfg["rules"]["default"]), "rules": []}
        self.ruleset_tasks = []    # pending compiles of SESSION_START / RULES_UPDATE, in seq order
        self.current = None        # Pending being processed right now
        self.wake = asyncio.Event()
        self.last_activity = time.monotonic()
        self.task = None

    def available(self, account_id):
        return self.balance.get(account_id, MISSING)


class Engine:
    def __init__(self):
        self.sessions = {}
        self.rule_futures = {}  # id(rules json) cache not needed; compile is cached by text

    # ------------------------------------------------------------------ API
    async def handle(self, ev):
        """Return (status, body) for one delivered event."""
        bad = validate_event(ev)
        if bad:
            return err(*bad)
        ev = project_event(ev)
        sid, seq, typ = ev["session_id"], ev["seq"], ev["type"]
        sess = self.sessions.get(sid)

        if typ == "SESSION_START" and sess is None:
            if seq != 1:
                return err(400, "INVALID_FIELD")
            return await self._start(ev)
        if sess is None:
            return err(400, "UNKNOWN_SESSION")
        sess.last_activity = time.monotonic()

        # session-dependent validation
        if typ in MONEY_IN or typ in MONEY_OUT:
            if ev["account_id"] not in sess.balance:
                return err(400, "UNKNOWN_ACCOUNT")
            if sess.owner[ev["account_id"]] != ev["customer"]["id"]:
                return err(400, "INVALID_FIELD")
            if typ == "TRANSFER" and ev.get("rail") == "INTERNAL":
                if ev["counterparty"]["account_id"] not in sess.balance:
                    return err(400, "UNKNOWN_ACCOUNT")

        canon = canonical(ev)
        # duplicate of an answered seq
        if seq in sess.responses:
            if sess.canon.get(seq) != canon:
                return err(409, "PAYLOAD_MISMATCH")
            return sess.responses[seq]
        # duplicate of a seq that is waiting for its turn, or being processed now
        p = sess.pending.get(seq)
        if p is None and sess.current is not None and sess.current.event["seq"] == seq:
            p = sess.current
        if p is not None:
            if p.canon != canon:
                return err(409, "PAYLOAD_MISMATCH")
            return await asyncio.shield(p.future)
        if seq < sess.next_seq:
            return err(409, "STALE_SEQ")
        if typ == "SESSION_START":
            # a different SESSION_START for a live night at another seq
            return err(409, "PAYLOAD_MISMATCH") if seq == 1 else err(400, "INVALID_FIELD")

        # pre-compile a rules update as soon as it arrives, even out of order
        if typ == "RULES_UPDATE":
            ev["_compile"] = asyncio.ensure_future(compile_ruleset(ev["rules"]))

        fut = asyncio.get_running_loop().create_future()
        sess.pending[seq] = Pending(ev, canon, fut, time.monotonic())
        sess.wake.set()
        return await asyncio.shield(fut)

    # ---------------------------------------------------------- SESSION_START
    async def _start(self, ev):
        canon = canonical(ev)
        sess = Session(ev)
        self.sessions[sess.id] = sess
        ev["_compile"] = asyncio.ensure_future(compile_ruleset(ev["config"]["rules"]))
        fut = asyncio.get_running_loop().create_future()
        sess.pending[1] = Pending(ev, canon, fut, time.monotonic())
        sess.task = asyncio.ensure_future(self._run(sess))
        self._gc()
        return await asyncio.shield(fut)

    def _gc(self):
        now = time.monotonic()
        for sid in [s for s, x in self.sessions.items() if now - x.last_activity > SESSION_IDLE_TTL]:
            x = self.sessions.pop(sid)
            if x.task:
                x.task.cancel()

    # --------------------------------------------------------- ordering loop
    async def _run(self, sess):
        while True:
            try:
                if sess.next_seq in sess.pending:
                    p = sess.pending.pop(sess.next_seq)
                    sess.current = p
                    try:
                        resp = await self._process(sess, p.event)
                    except Exception:  # never let one event kill the night
                        log.exception("processing failed for %s seq %s", sess.id, p.event.get("seq"))
                        resp = (200, ack()) if p.event["type"] not in MONEY_IN | MONEY_OUT else \
                            (200, {"decision": "DECLINE", "reason_codes": ["NONE"], "matched_rules": [],
                                   "actions": [], "balance_after": sess.balance.get(p.event.get("account_id")),
                                   "facts": {}, "explanation": "internal error"})
                    seq = p.event["seq"]
                    sess.responses[seq] = resp
                    sess.canon[seq] = p.canon
                    sess.next_seq = seq + 1
                    sess.current = None
                    if not p.future.done():
                        p.future.set_result(resp)
                    continue
                # safety: anything parked below next_seq can never run; answer it
                for s in [s for s in sess.pending if s < sess.next_seq]:
                    stale = sess.pending.pop(s)
                    if not stale.future.done():
                        stale.future.set_result(sess.responses.get(s) or err(409, "STALE_SEQ"))
                if sess.pending:
                    # a later event is waiting for a seq that has not arrived
                    first_wait = min(x.arrived for x in sess.pending.values())
                    # Every parked later event already proves that its earlier
                    # slots are missing. Do not restart their timers after each
                    # processed event: interleaved gaps must expire together.
                    deadline = first_wait + sess.gap
                    now = time.monotonic()
                    if now >= deadline:
                        lowest = min(sess.pending)
                        # next_seq already identifies every abandoned slot.
                        # Never allocate one set entry per missing integer.
                        sess.next_seq = lowest
                        continue
                    sess.wake.clear()
                    try:
                        await asyncio.wait_for(sess.wake.wait(), timeout=deadline - now)
                    except asyncio.TimeoutError:
                        pass
                    continue
                sess.wake.clear()
                await sess.wake.wait()
            except asyncio.CancelledError:
                return
            except Exception:
                log.exception("ordering loop error in %s", sess.id)
                await asyncio.sleep(0.01)

    # ------------------------------------------------------------- processing
    async def _process(self, sess, ev):
        typ = ev["type"]
        seq = ev["seq"]
        t = datetime.fromisoformat(ev["ts"]).timestamp()
        if typ in MONEY_IN:
            resp = self._money_in(sess, ev)
        elif typ in MONEY_OUT:
            resp = await self._money_out(sess, ev, t)
        else:
            if typ in ("SESSION_START", "RULES_UPDATE"):
                rs = ev["config"]["rules"] if typ == "SESSION_START" else ev["rules"]
                task = ev.pop("_compile", None) or asyncio.ensure_future(compile_ruleset(rs))
                # The expected answer is always the plain ACK (Rule Language §1.8):
                # answer at once, the next money event waits for the compilation.
                sess.ruleset_tasks.append(task)
                resp = (200, ack())
            else:
                if typ == "ANALYST_VERDICT":
                    self._verdict(sess, ev)
                resp = (200, ack())
        ev.pop("_compile", None)
        sess.history.append((t, ev))
        sess.events[seq] = ev
        return resp

    def _money_in(self, sess, ev):
        acct = ev["account_id"]
        sess.balance[acct] += ev["amount"]
        bal = sess.balance[acct]
        return 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                     "actions": [], "balance_after": bal, "facts": {},
                     "explanation": f"Money coming in ({ev['type']}) is always credited: "
                                    f"+{ev['amount']} Taka, available balance now {bal}."}

    async def _settle_ruleset(self, sess):
        """Install the ruleset whose compilation is pending (if any).

        Every enabled rule that compiled is used.  If none of a RULES_UPDATE's
        rules could be compiled, the previous ruleset stays in force (§1.8).
        """
        while sess.ruleset_tasks:
            task = sess.ruleset_tasks.pop(0)
            try:
                rs, ok = await task
            except Exception:
                log.exception("ruleset compile crashed; previous ruleset stays in force")
                continue
            if not ok:
                log.error("ruleset %s: %s rule(s) could not be compiled", rs.get("version"), rs.get("failed"))
                if not rs["rules"] and rs.get("failed") and sess.ruleset.get("_installed"):
                    continue  # nothing usable: the previous ruleset stays in force
            sess.ruleset = dict(rs, _installed=True)

    async def _money_out(self, sess, ev, t):
        acct, amt, seq = ev["account_id"], ev["amount"], ev["seq"]
        avail = sess.balance[acct]
        # step 2: frozen account
        if acct in sess.frozen:
            return 200, {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [],
                         "actions": [], "balance_after": avail, "facts": {},
                         "explanation": f"Account {acct} is frozen; every money-out event is declined."}
        # step 3: funds
        if avail < amt:
            return 200, {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [],
                         "actions": [], "balance_after": avail, "facts": {},
                         "explanation": f"Available balance {avail} is lower than the amount {amt}."}
        # step 4: rule engine
        await self._settle_ruleset(sess)
        rs = sess.ruleset
        ctx = FactContext(ev, t, sess.history, sess)
        matched = []
        for rule in rs["rules"]:
            if eval_cond(rule["when"], ctx):
                matched.append(rule)
                if rule["stop"]:
                    break
        if matched:
            decision = max((r["then"]["decision"] for r in matched), key=lambda d: SEVERITY[d])
            reasons = []
            for r in matched:
                rc = r["then"]["reason"]
                if rc != "NONE" and rc not in reasons:
                    reasons.append(rc)
            if not reasons:
                reasons = ["NONE"]
        else:
            decision = rs["default"]["decision"]
            reasons = [rs["default"]["reason"]]
        matched_ids = [r["id"] for r in matched]

        # facts read by every enabled rule of the live ruleset
        names = []
        for rule in rs["rules"]:
            facts_read(rule["when"], names)
        facts = {}
        for n in names:
            if n in ECHO_FACTS:
                v = ctx.get(n)
                facts[n] = None if v is MISSING else v

        # step 5: hold capacity
        capacity_note = ""
        if decision == "HOLD":
            dt = datetime.fromisoformat(ev["ts"])
            hour_key = (dt.date().isoformat(), dt.hour)
            used = sess.hold_used.get(hour_key, 0)
            if used >= sess.capacity:
                decision = "APPROVE"
                reasons = ["HOLD_CAPACITY_EXCEEDED"]
                capacity_note = f" Analyst capacity for hour {dt.hour}:00 is used up ({sess.capacity}), so it is approved."
            else:
                sess.hold_used[hour_key] = used + 1

        # step 6: freeze
        actions = []
        if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"]["freeze"]
                                         for r in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            sess.frozen.add(acct)

        # step 7: apply money effect
        internal_to = None
        if ev.get("type") == "TRANSFER" and ev.get("rail") == "INTERNAL":
            internal_to = ev["counterparty"]["account_id"]
        if decision == "APPROVE":
            sess.balance[acct] -= amt
            if internal_to is not None:
                sess.balance[internal_to] += amt
        elif decision == "HOLD":
            sess.balance[acct] -= amt
            sess.holds[seq] = {"account": acct, "amount": amt, "open": True, "internal_to": internal_to}
        bal = sess.balance[acct]

        if matched:
            why = "; ".join(f"{r['id']} matched ({r['then']['decision']} {r['then']['reason']}"
                            f"{', freeze' if r['then']['freeze'] else ''}{', stop' if r['stop'] else ''})"
                            for r in matched)
        else:
            why = f"no rule matched, ruleset default {rs['default']['decision']} {rs['default']['reason']}"
        fact_txt = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
        explanation = f"{decision} {reasons}: {why}.{capacity_note}"
        if fact_txt:
            explanation += f" Facts: {fact_txt}."
        explanation += f" Available balance after: {bal}."
        return 200, {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
                     "actions": actions, "balance_after": bal, "facts": facts,
                     "explanation": explanation}

    def _verdict(self, sess, ev):
        ref = ev["ref_seq"]
        verdict = ev["verdict"]
        if ref >= ev["seq"]:
            return  # still in the future: no effect
        hold = sess.holds.get(ref)
        if hold is not None and hold["open"]:
            hold["open"] = False
            if verdict == "FRAUD":
                sess.balance[hold["account"]] += hold["amount"]          # released
            else:
                if hold["internal_to"] is not None:                       # captured
                    sess.balance[hold["internal_to"]] += hold["amount"]
        target = sess.events.get(ref)
        if verdict == "FRAUD" and target is not None and target.get("type") == "TRANSFER":
            payee = (target.get("counterparty") or {}).get("account_id")
            if payee is not None:
                sess.confirmed_fraud.add(payee)


ENGINE = Engine()
