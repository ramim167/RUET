"""HTTP regressions for deadlines, compilation and newly parsed rule texts."""
import asyncio
import json
import time
import unittest
from unittest.mock import patch

import httpx

from app.engine import ENGINE
from app.main import app
from app import compiler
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

    async def test_non_json_numbers_are_malformed_and_consume_no_sequence(self):
        n = Night(self.client, ruleset())
        await n.post(n.start_event())
        valid = n.transfer(2, 1, 1000)
        for token in ('NaN', 'Infinity', '-Infinity'):
            with self.subTest(token=token):
                raw = json.dumps(valid).replace('"amount": 1000', f'"amount": {token}')
                self.assertEqual(await n.post(raw), (400, {'error': 'MALFORMED_JSON'}))
        self.assertEqual((await n.post(valid))[1]['balance_after'], 99000)

    async def test_money_account_must_belong_to_event_customer(self):
        n = Night(self.client, ruleset())
        await n.post(n.start_event())
        self.assertEqual(await n.post(n.transfer(2, 1, 1000, acct='A-2')),
                         (400, {'error': 'INVALID_FIELD'}))
        status, body = await n.post(n.transfer(2, 1, 1000, acct='A-2', cust=dict(CUST, id='C-2')))
        self.assertEqual(status, 200)
        self.assertEqual(body['balance_after'], 49000)

    async def test_internal_transfer_requires_another_account(self):
        n = Night(self.client, ruleset())
        await n.post(n.start_event())
        self.assertEqual(await n.post(n.transfer(2, 1, 1000, rail="INTERNAL", payee="A-1")),
                         (400, {"error": "INVALID_FIELD"}))
        status, body = await n.post(n.transfer(2, 1, 1000, rail="INTERNAL", payee="A-2"))
        self.assertEqual((status, body["balance_after"]), (200, 99000))

    async def test_sparse_sequence_numbers_do_not_allocate_missing_slots(self):
        n = Night(self.client, ruleset(), gap=10)
        await n.post(n.start_event())
        seq = 10**12
        status, body = await asyncio.wait_for(n.post(n.transfer(seq, 1, 1000)), 1)
        self.assertEqual(status, 200)
        self.assertEqual(body['balance_after'], 99000)
        self.assertEqual(await n.post(n.transfer(seq-1, 0, 1000)),
                         (409, {'error': 'STALE_SEQ'}))

    async def test_extra_envelope_fields_are_ignored_for_retries(self):
        n = Night(self.client, ruleset())
        await n.post(n.start_event())
        transfer = n.transfer(2, 1, 1000)
        first = await n.post(dict(transfer, extra={"note": 1}))
        self.assertEqual(await n.post(dict(transfer, extra={"note": 2})), first)
        self.assertEqual((await n.post(n.transfer(3, 2, 1)))[1]["balance_after"], 98999)

    async def test_extra_nested_fields_are_ignored_for_retries(self):
        n = Night(self.client, ruleset())
        start = n.start_event()
        first = await n.post(start)
        changed_config = dict(start["config"], extra=True)
        changed_config["accounts"] = [dict(account, extra=True) for account in n.accounts]
        self.assertEqual(await n.post(dict(start, config=changed_config)), first)
        transfer = n.transfer(2, 1, 1000)
        first = await n.post(transfer)
        self.assertEqual(await n.post(dict(transfer, customer=dict(CUST, extra=True),
                                          counterparty=dict(transfer["counterparty"], extra=True))), first)
        self.assertEqual(await n.post(dict(transfer, counterparty=dict(transfer["counterparty"], name="Other"))),
                         (409, {"error": "PAYLOAD_MISMATCH"}))

    async def test_login_extra_amount_does_not_enter_history_totals(self):
        rs = ruleset()
        rs["rules"].append({
            "id": "SUM", "priority": 1, "enabled": True,
            "text": "If the sum of amounts over earlier transfers or logins of the same customer "
                    "in the 60 minutes before this event is at least 1000, hold it as mule "
                    "activity and keep checking the rest.",
        })
        n = Night(self.client, rs)
        await n.post(n.start_event())
        self.assertEqual((await n.post(n.ev(2, "LOGIN", 1, customer=CUST, device_id="D-1",
                                           geo="Dhaka", success=True, amount=5000)))[0], 200)
        status, body = await n.post(n.transfer(3, 2, 1000))
        self.assertEqual(status, 200)
        self.assertEqual(body["facts"], {"f.cust_amt_60m": 0})
        self.assertEqual(body["decision"], "APPROVE")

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

    async def test_new_memo_rule_reads_history_and_reserves_the_transfer_once(self):
        n = Night(self.client, ruleset())
        await n.post(n.start_event())
        self.assertEqual((await n.post(n.transfer(2, 1, 1000, memo="Rent")))[1]["balance_after"],
                         99000)
        update = ruleset()
        update["rules"].append({
            "id": "HIST-MEMO", "priority": 10, "enabled": True,
            "text": "If the memo of the account's most recent earlier transfer contains any of "
                    "these, ignoring case: \"rent\", hold it as mule activity and keep checking the rest.",
        })
        transfer = n.transfer(4, 3, 6000, memo="food")
        first, updated, duplicate = await asyncio.gather(
            n.post(transfer),
            n.post(n.ev(3, "RULES_UPDATE", 2, rules=update)),
            n.post(transfer),
        )
        self.assertEqual(updated[1]["decision"], "ACK")
        self.assertEqual(duplicate, first)
        http_status, body = first
        self.assertEqual(http_status, 200)
        self.assertEqual(body["facts"], {"f.last_memo": "Rent"})
        self.assertEqual(body["matched_rules"], ["HIST-MEMO"])
        self.assertEqual((body["decision"], body["balance_after"]), ("HOLD", 93000))

        await n.post(n.ev(5, "ANALYST_VERDICT", 4, ref_seq=4, verdict="FRAUD"))
        next_status, next_body = await n.post(n.transfer(6, 5, 1, memo="Rent"))
        self.assertEqual(next_status, 200)
        self.assertEqual(next_body["facts"], {"f.last_memo": "food"})
        self.assertEqual((next_body["decision"], next_body["balance_after"]), ("APPROVE", 98999))

    async def test_internal_rail_matches_a_nested_list_after_two_failed_logins(self):
        rs = ruleset()
        rs["rules"].append({
            "id": "FAIL-AND-RAIL", "priority": 1, "enabled": True,
            "text": "If both the rail is one of these: RTGS or INTERNAL and the number of "
                    "earlier logins of the same customer whose success equals false in the "
                    "45 minutes before this event equals the number 2, hold it as mule activity "
                    "and keep checking the rest.",
        })
        n = Night(self.client, rs)
        self.assertEqual((await n.post(n.start_event()))[1]["decision"], "ACK")
        for seq, success in ((2, False), (3, True)):
            await n.post(n.ev(seq, "LOGIN", seq, customer=CUST, device_id="D-1",
                              geo="Dhaka", success=success))
        status, body = await n.post(n.transfer(4, 4, 1000, rail="INTERNAL", payee="A-2"))
        self.assertEqual((status, body["decision"], body["facts"]),
                         (200, "APPROVE", {"f.failed_logins_45m": 1}))
        await n.post(n.ev(5, "LOGIN", 5, customer=CUST, device_id="D-1",
                          geo="Dhaka", success=False))
        status, body = await n.post(n.transfer(6, 6, 1000, rail="INTERNAL", payee="A-2"))
        self.assertEqual((status, body["decision"], body["matched_rules"], body["facts"]),
                         (200, "HOLD", ["FAIL-AND-RAIL"], {"f.failed_logins_45m": 2}))

    async def test_new_payee_total_uses_only_new_payees_at_the_inclusive_window_boundary(self):
        n = Night(self.client, ruleset())
        self.assertEqual((await n.post(n.start_event()))[1]["decision"], "ACK")

        async def post_at(event, timestamp):
            return await n.post(dict(event, ts=timestamp, received_at=timestamp))

        await post_at(n.transfer(2, 1, 9000), "2026-12-10T22:59:59+06:00")
        await post_at(n.transfer(3, 2, 1000), "2026-12-10T23:00:00+06:00")
        await post_at(n.transfer(4, 3, 50000, first_seen="2026-12-01"),
                      "2026-12-10T23:04:00+06:00")
        update = ruleset()
        update["rules"].append({
            "id": "PAYEE-SUM", "priority": 1, "enabled": True,
            "text": "If the sum of amounts over earlier transfers from the same account whose "
                    "payee's first-paid date is missing or null in the 90 minutes before this event "
                    "is at least 1000, hold it as mule activity and keep checking the rest.",
        })
        _, response = await post_at(n.ev(5, "RULES_UPDATE", 4, rules=update),
                                    "2026-12-11T00:29:50+06:00")
        self.assertEqual(response["decision"], "ACK")
        for seq, timestamp, decision, total in (
            (6, "2026-12-11T00:30:00+06:00", "HOLD", 1000),
            (7, "2026-12-11T00:30:01+06:00", "APPROVE", 0),
        ):
            status, body = await post_at(n.transfer(seq, 5, 1000, first_seen="2026-12-01"), timestamp)
            self.assertEqual((status, body["decision"], body["facts"]),
                             (200, decision, {"f.out_new_sum_90m": total}))

    def partial_rules(self):
        return {'version': 'PARTIAL', 'default': {'decision': 'DECLINE', 'reason': 'MULE_ACTIVITY'},
                'rules': [{'id': 'P', 'priority': 1, 'enabled': True, 'text': 'first valid rule'},
                          {'id': 'F', 'priority': 2, 'enabled': True, 'text': 'second valid rule'}]}

    async def partial_compile(self, text, budget):
        # Simulate a translator that understands only one of two valid texts.
        if text == 'second valid rule':
            return None
        return {'when': {'all': []}, 'then': {'decision': 'APPROVE', 'reason': 'NONE',
                                             'freeze': False}, 'stop': False}

    async def test_partial_start_acks_and_keeps_compiled_rules(self):
        # 422 is never the expected answer: ACK and run every rule that compiled.
        n = Night(self.client, self.partial_rules())
        start = n.start_event()
        with patch('app.compiler.compile_rule', side_effect=self.partial_compile):
            ack = await n.post(start)
            self.assertEqual(ack[0], 200)
            self.assertEqual(ack[1]['decision'], 'ACK')
            self.assertEqual(await n.post(start), ack)
            status, body = await n.post(n.transfer(2, 1, 1000))
        self.assertEqual(status, 200)
        self.assertEqual(body['decision'], 'APPROVE')
        self.assertEqual(body['matched_rules'], ['P'])
        self.assertEqual(body['balance_after'], 99000)

    async def test_failed_start_with_nothing_compiled_uses_config_default(self):
        async def nothing(text, budget):
            return None
        n = Night(self.client, self.partial_rules())
        with patch('app.compiler.compile_rule', side_effect=nothing):
            self.assertEqual((await n.post(n.start_event()))[1]['decision'], 'ACK')
            status, body = await n.post(n.transfer(2, 1, 1000))
        self.assertEqual((body['decision'], body['reason_codes'], body['matched_rules'], body['balance_after']),
                         ('DECLINE', ['MULE_ACTIVITY'], [], 100000))

    async def test_update_with_nothing_compiled_keeps_previous_ruleset(self):
        async def nothing(text, budget):
            return None
        n = Night(self.client, ruleset('T-HOLD-BIG'))
        await n.post(n.start_event())
        update = n.ev(2, 'RULES_UPDATE', 1, rules=self.partial_rules())
        with patch('app.compiler.compile_rule', side_effect=nothing):
            self.assertEqual((await n.post(update))[1]['decision'], 'ACK')
            status, body = await n.post(n.transfer(3, 2, 30000))
        self.assertEqual((body['decision'], body['matched_rules'], body['balance_after']),
                         ('HOLD', ['T-HOLD-BIG'], 70000))
        self.assertEqual((await n.post(update))[1]['decision'], 'ACK')
        changed = dict(update, rules=dict(update['rules'], version='CHANGED'))
        self.assertEqual(await n.post(changed), (409, {'error': 'PAYLOAD_MISMATCH'}))

    async def test_partial_update_replaces_ruleset_with_compiled_rules(self):
        n = Night(self.client, ruleset('T-HOLD-BIG'))
        await n.post(n.start_event())
        with patch('app.compiler.compile_rule', side_effect=self.partial_compile):
            await n.post(n.ev(2, 'RULES_UPDATE', 1, rules=self.partial_rules()))
            status, body = await n.post(n.transfer(3, 2, 30000))
        self.assertEqual((body['decision'], body['matched_rules']), ('APPROVE', ['P']))

    async def test_ack_does_not_wait_but_money_event_waits_for_compilation(self):
        n = Night(self.client, ruleset())
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow_compile(rs):
            entered.set()
            await release.wait()
            return {'version': rs['version'], 'default': rs['default'], 'rules': []}, True

        with patch('app.engine.compile_ruleset', side_effect=slow_compile):
            first = await asyncio.wait_for(n.post(n.start_event()), 1)
            self.assertEqual(first[1]['decision'], 'ACK')
            self.assertEqual(await asyncio.wait_for(n.post(n.start_event()), 1), first)
            money = asyncio.create_task(n.post(n.transfer(2, 1, 10)))
            await asyncio.sleep(0.05)
            self.assertFalse(money.done(), 'money event evaluated before its ruleset compiled')
            release.set()
            self.assertEqual((await money)[1]['decision'], 'APPROVE')

    async def test_back_to_back_updates_ack_immediately_and_apply_in_order(self):
        n = Night(self.client, ruleset())
        await n.post(n.start_event())
        a = await asyncio.wait_for(n.post(n.ev(2, 'RULES_UPDATE', 1, rules=ruleset('T-HOLD-BIG'))), 2)
        b = await asyncio.wait_for(n.post(n.ev(3, 'RULES_UPDATE', 2, rules=ruleset())), 2)
        self.assertEqual((a[1]['decision'], b[1]['decision']), ('ACK', 'ACK'))
        status, body = await n.post(n.transfer(4, 3, 30000))
        self.assertEqual((body['decision'], body['matched_rules']), ('APPROVE', []))

    async def test_compile_timeout_falls_back_to_parser(self):
        async def slow_rule(text, budget):
            await asyncio.sleep(1)
        rs = {'version': 'T', 'default': {'decision': 'APPROVE', 'reason': 'NONE'},
              'rules': [{'id': 'X', 'priority': 1, 'enabled': True,
                         'text': 'If the amount is 777 Taka or more, hold it as mule activity and keep checking the rest.'},
                        {'id': 'Y', 'priority': 2, 'enabled': True, 'text': 'second valid rule'}]}
        with patch('app.compiler.compile_rule', side_effect=slow_rule):
            out, ok = await compiler.compile_ruleset(rs, budget=0.05)
        self.assertFalse(ok)
        self.assertEqual([r['id'] for r in out['rules']], ['X'])
        self.assertEqual(out['rules'][0]['when'], {'fact': 'event.amount', 'op': 'gte', 'value': 777})

    async def test_rule_budget_leaves_time_for_fallback(self):
        async def exhausted_model(text, budget):
            await asyncio.sleep(budget)
            return await self.partial_compile('first valid rule', budget)
        with patch('app.compiler.compile_rule', side_effect=exhausted_model):
            rs, ok = await compiler.compile_ruleset(self.partial_rules(), budget=0.4)
        self.assertTrue(ok)
        self.assertEqual(len(rs['rules']), 2)

    async def test_compile_exception_keeps_the_other_rules(self):
        async def crashed_rule(text, budget):
            if text == 'second valid rule':
                raise RuntimeError('translator unavailable')
            return await self.partial_compile(text, budget)
        with patch('app.compiler.compile_rule', side_effect=crashed_rule):
            rs, ok = await compiler.compile_ruleset(self.partial_rules())
        self.assertFalse(ok)
        self.assertEqual([r['id'] for r in rs['rules']], ['P'])


if __name__ == '__main__':
    unittest.main()
