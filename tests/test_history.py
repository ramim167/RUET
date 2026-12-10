"""Compare indexed features against the complete-history reference evaluator."""
import random
import unittest

from app.evaluator import MISSING, compute_feature, jeq, json_key
from app.history import EventHistory
from app.keywords import FEATURES


class HistoryIndexTests(unittest.TestCase):
    def test_all_features_match_full_scan_over_generated_history(self):
        rng = random.Random(10122026)
        raw, indexed = [], EventHistory()
        types = ['TRANSFER', 'MFS_CASHOUT', 'CARD_TXN', 'BILL_PAY', 'LOGIN',
                 'DEVICE_CHANGE', 'SIM_SWAP', 'PASSWORD_RESET', 'BENEFICIARY_ADD']
        for seq in range(1, 601):
            event = {'seq': seq, 'type': rng.choice(types), 'account_id': f'A-{rng.randrange(5)}',
                     'customer': {'id': f'C-{rng.randrange(5)}'}, 'card_id': f'K-{rng.randrange(3)}',
                     'device_id': f'D-{rng.randrange(4)}', 'amount': rng.choice([1, 100, 9999, 10000, 50000]),
                     'agent_id': f'G-{rng.randrange(3)}', 'success': rng.choice([True, False]),
                     'counterparty': {'account_id': f'X-{rng.randrange(3)}', 'first_seen': None},
                     'memo': rng.choice(['rent', None, 'bonus']), 'method': 'SMS_OTP',
                     'new_device_id': 'D-new'}
            if seq % 11 == 0:
                event.pop('device_id')
            item = (seq*30, event)
            raw.append(item)
            indexed.append(item)
            if seq % 20:
                continue
            current = dict(event, seq=seq+1)
            for name in FEATURES:
                with self.subTest(seq=seq, feature=name):
                    expected = compute_feature(name, current, seq*30+1, raw)
                    actual = compute_feature(name, current, seq*30+1, indexed)
                    if expected is MISSING:
                        self.assertIs(actual, MISSING)
                    else:
                        self.assertEqual(actual, expected)

    def test_boundaries_and_latest_sequence_order(self):
        hist = EventHistory()
        for seq, t, memo in [(1, 0, 'old'), (2, 600, 'first'), (3, 600, None)]:
            hist.append((t, {'seq': seq, 'type': 'TRANSFER', 'account_id': 'A', 'amount': 1, 'memo': memo}))
        current = {'seq': 4, 'type': 'TRANSFER', 'account_id': 'A', 'amount': 1}
        self.assertEqual(compute_feature('f.out_count_10m', current, 600, hist), 3)
        self.assertEqual(compute_feature('f.out_count_10m', current, 601, hist), 2)
        self.assertIs(compute_feature('f.last_memo', current, 601, hist), MISSING)

    def test_json_key_types_are_strict_recursively(self):
        self.assertNotEqual(json_key(True), json_key(1))
        self.assertNotEqual(json_key([True]), json_key([1]))
        self.assertFalse(jeq({'a': [True]}, {'a': [1]}))
        self.assertEqual(json_key({'a': 1, 'b': 'x'}), json_key({'b': 'x', 'a': 1}))


if __name__ == '__main__':
    unittest.main()
