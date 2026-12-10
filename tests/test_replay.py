import unittest

from tests.replay import compare


class ReplayComparisonTests(unittest.TestCase):
    def test_required_missing_fact_must_be_echoed_as_null(self):
        expected = {"facts": {"f.last_memo": None}}
        self.assertEqual(compare(200, expected, 200, expected), [])
        self.assertTrue(compare(200, expected, 200, {}))

    def test_unread_facts_and_wrong_json_types_fail(self):
        self.assertTrue(compare(200, {"facts": {}}, 200, {"facts": {"account.balance": 1000}}))
        self.assertTrue(compare(200, {"facts": {"account.balance": 1}}, 200,
                                {"facts": {"account.balance": True}}))

    def test_unpublished_facts_are_ignored_and_object_key_order_does_not_matter(self):
        expected = {"actions": [{"type": "FREEZE", "account_id": "A-1"}]}
        actual = {"actions": [{"account_id": "A-1", "type": "FREEZE"}],
                  "facts": {"undefined.risk_score": None}}
        self.assertEqual(compare(200, expected, 200, actual), [])
