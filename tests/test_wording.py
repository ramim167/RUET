"""Fresh wording for the published Rule Language, independent of the seed cache."""
import unittest

from app.parser import parse_rule


class WordingTests(unittest.TestCase):
    def check_wording(self, subjects, fact, op, value):
        expected = {"fact": fact, "op": op, "value": value}
        for subject in subjects:
            with self.subTest(subject=subject):
                rule = parse_rule(f"If {subject}, hold it as mule activity and keep checking the rest.")
                self.assertIsNotNone(rule)
                self.assertEqual(rule["when"], expected)

    def test_latest_transfer_memo(self):
        self.check_wording([
            'the memo of the account’s most recent earlier transfer contains any of these, ignoring case: "rent"',
            'the account’s previous transfer’s memo contains any of these, ignoring case: "rent"',
        ], "f.last_memo", "contains_any", ["rent"])

    def test_latest_memo_across_transfers_and_cashouts(self):
        self.check_wording([
            'the memo of the most recent earlier transfer or MFS cash-out of the same account is "rent"',
        ], "f.last_out_memo", "eq", "rent")

    def test_current_memo_stays_current(self):
        self.check_wording([
            'the memo of this transfer is "previous transfer"',
        ], "event.memo", "eq", "previous transfer")

    def test_available_funds_are_the_pre_event_balance(self):
        self.check_wording([
            "the account's available funds just before this event are less than 20000",
            "the funds still available to the customer are less than 20000",
            "the customer's spendable funds are less than 20000",
        ], "account.balance", "lt", 20000)
