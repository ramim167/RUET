"""HTTP regressions for deadlines, compilation and newly parsed rule texts."""
import asyncio
import time
import unittest
from unittest.mock import patch

import httpx

from app.engine import ENGINE
from app.main import app
from tests.test_engine import CUST, Night, ruleset


class EngineRegressions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_sessions = set(ENGINE.sessions)
        self.offline = patch('app.compiler.llm_configured', return_value=False)
        self.offline.start()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')

    async def asyncTearDown(self):
        await self.client.aclose()
        tasks = []
        for sid in set(ENGINE.sessions) - self.old_sessions:
            session = ENGINE.sessions.pop(sid)
            session.task.cancel()
            tasks.append(session.task)
        await asyncio.gather(*tasks, return_exceptions=True)
        self.offline.stop()

    async def test_interleaved_gaps_share_elapsed_wait(self):
        n = Night(self.client, ruleset())
        await n.post(n.start_event())
        started = time.monotonic()
        responses = await asyncio.gather(*(n.post(n.transfer(seq, seq, 1000))
                                           for seq in (3, 5, 7, 9, 11, 13)))
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 1.4)
        self.assertLess(elapsed, 3.0, 'missing-slot waits accumulated across the same burst')
        self.assertEqual([body['balance_after'] for _, body in responses],
                         [99000, 98000, 97000, 96000, 95000, 94000])
        self.assertEqual(await n.post(n.transfer(12, 12, 1000)),
                         (409, {'error': 'STALE_SEQ'}))

    async def test_quoted_outcome_is_only_memo_data(self):
        rs = {'version': 'QUOTE', 'default': {'decision': 'APPROVE', 'reason': 'NONE'},
              'rules': [{'id': 'Q', 'priority': 1, 'enabled': True,
                         'text': 'If the memo contains any of these, ignoring case: "approve it", '
                                 'hold it as a social engineering scam and keep checking the rest.'}]}
        n = Night(self.client, rs)
        await n.post(n.start_event())
        status, body = await n.post(n.transfer(2, 1, 1000, memo='approve it'))
        self.assertEqual(status, 200)
        self.assertEqual(body['decision'], 'HOLD')
        self.assertEqual(body['matched_rules'], ['Q'])

    async def test_online_card_uses_entry_mode(self):
        rs = {'version': 'ENTRY', 'default': {'decision': 'APPROVE', 'reason': 'NONE'},
              'rules': [{'id': 'E', 'priority': 1, 'enabled': True,
                         'text': 'If how the card was used is "ONLINE", decline it '
                                 'as card testing and keep checking the rest.'}]}
        n = Night(self.client, rs)
        await n.post(n.start_event())
        status, body = await n.post(n.ev(2, 'CARD_TXN', 1, customer=CUST, account_id='A-1',
                                        amount=1000, card_id='CARD-7', entry_mode='ONLINE',
                                        merchant={'id': 'M', 'category': 'GROCERY', 'country': 'BD'}))
        self.assertEqual(status, 200)
        self.assertEqual(body['decision'], 'DECLINE')
        self.assertEqual(body['balance_after'], 100000)
        self.assertEqual(body['matched_rules'], ['E'])


if __name__ == '__main__':
    unittest.main()
