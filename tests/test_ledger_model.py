"""Generated HTTP nights checked against a small independent ledger model."""
import asyncio
import copy
from datetime import datetime, timedelta
import random
import unittest
from unittest.mock import patch

import httpx

from app.engine import Engine
from app.main import app
from tests.test_engine import CUST, Night, ruleset


class LedgerModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_random_nights_with_shuffled_delivery_and_duplicates(self):
        engine = Engine()
        with patch('app.main.ENGINE', engine), patch('app.compiler.llm_configured', return_value=False):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://model') as c:
                for seed in range(4):
                    rng = random.Random(20261210 + seed)
                    balance = {'A-1': 2**40, 'A-2': 70000}
                    n = Night(c, ruleset(), accounts=[
                        {'account_id': a, 'customer_id': 'C-1' if a == 'A-1' else 'C-2', 'balance': b}
                        for a, b in balance.items()], capacity=3)
                    self.assertEqual((await n.post(n.start_event()))[0], 200)
                    default, held, hold_hours, history = 'APPROVE', {}, {}, {}
                    expected, events = {}, []
                    base = datetime.fromisoformat('2026-12-10T23:00:00+06:00')
                    for seq in range(2, 122):
                        now = base + timedelta(seconds=70 * seq)
                        stamp = now.isoformat()
                        kind = rng.choices(['money', 'verdict', 'update', 'credit'], [6, 2, 1, 2])[0]
                        acct = rng.choice(list(balance))
                        amount = rng.choice([1, 100, 5000, 80000, 2**35])
                        customer = dict(CUST, id='C-1' if acct == 'A-1' else 'C-2')
                        common = {'session_id': n.sid, 'seq': seq, 'ts': stamp, 'received_at': stamp}
                        answer = {'decision': 'ACK', 'reason_codes': ['NONE'], 'matched_rules': [], 'actions': []}
                        if kind == 'update':
                            default = rng.choice(['APPROVE', 'HOLD', 'DECLINE'])
                            event = dict(common, type='RULES_UPDATE', rules=ruleset(default=(default, 'NONE')))
                        elif kind == 'verdict':
                            ref, verdict = rng.randrange(1, seq+4), rng.choice(['FRAUD', 'LEGIT'])
                            event = dict(common, type='ANALYST_VERDICT', ref_seq=ref, verdict=verdict)
                            if ref < seq and ref in held:
                                src, value, dst = held.pop(ref)
                                if verdict == 'FRAUD':
                                    balance[src] += value
                                elif dst is not None:
                                    balance[dst] += value
                        elif kind == 'credit':
                            event = dict(common, type='SALARY_CREDIT', customer=customer,
                                         account_id=acct, amount=amount, source='Employer')
                            balance[acct] += amount
                            answer.update(decision='APPROVE', balance_after=balance[acct])
                        else:
                            other_account = "A-2" if acct == "A-1" else "A-1"
                            dst = rng.choice([other_account, "X-9"])
                            event = dict(common, type='TRANSFER', customer=customer, account_id=acct,
                                         amount=amount, rail='INTERNAL' if dst.startswith('A-') else 'NPSB',
                                         device_id='D', geo='Dhaka', counterparty={
                                             'account_id': dst, 'bank': 'Bank', 'name': 'Payee', 'first_seen': None})
                            decision, reason = default, 'NONE'
                            hour = stamp[:13]
                            if amount > balance[acct]:
                                decision, reason = 'DECLINE', 'INSUFFICIENT_FUNDS'
                            elif decision == 'HOLD':
                                if hold_hours.get(hour, 0) == 3:
                                    decision, reason = 'APPROVE', 'HOLD_CAPACITY_EXCEEDED'
                                else:
                                    hold_hours[hour] = hold_hours.get(hour, 0) + 1
                            if decision in ('HOLD', 'APPROVE'):
                                balance[acct] -= amount
                            if decision == 'APPROVE' and dst in balance:
                                balance[dst] += amount
                            if decision == 'HOLD':
                                held[seq] = (acct, amount, dst if dst in balance else None)
                            answer.update(decision=decision, reason_codes=[reason], balance_after=balance[acct])
                        history[seq] = event
                        events.append(event)
                        expected[seq] = answer

                    for offset in range(0, len(events), 30):
                        batch = events[offset:offset+30]
                        rng.shuffle(batch)
                        # Concurrent duplicates must share one decision and money effect.
                        sent = batch + [copy.deepcopy(batch[0]), copy.deepcopy(batch[-1])]
                        replies = await asyncio.gather(*(n.post(event) for event in sent))
                        for event, (status, body) in zip(sent, replies):
                            self.assertEqual(status, 200, (seed, event['seq'], body))
                            for field, value in expected[event['seq']].items():
                                self.assertEqual(body[field], value, (seed, event['seq'], field))
                    self.assertEqual(engine.sessions[n.sid].balance, balance)
        for session in engine.sessions.values():
            session.task.cancel()
        await asyncio.gather(*(s.task for s in engine.sessions.values()), return_exceptions=True)


if __name__ == '__main__':
    unittest.main()
