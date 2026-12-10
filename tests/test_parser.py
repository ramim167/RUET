"""Regression tests for the spoken rule parser; no model or cache required."""
import unittest

from app.parser import EVENT_TYPE_NAMES, parse_rule


class QuotedValuesTests(unittest.TestCase):
    def test_quoted_words_do_not_control_the_rule(self):
        for value in ('approve it', 'decline it as an account takeover',
                      "don't check any further rules", 'freeze the account',
                      'if both the amount and the rail', '', 'পুরস্কার and bonus'):
            with self.subTest(value=value):
                text = (f'If the memo contains any of these, ignoring case: "{value}", '
                        'hold it as a social engineering scam and keep checking the rest.')
                rule = parse_rule(text)
                self.assertIsNotNone(rule)
                self.assertEqual(rule['when'], {
                    'fact': 'event.memo', 'op': 'contains_any', 'value': [value]})
                self.assertEqual(rule['then'], {
                    'decision': 'HOLD', 'reason': 'SOCIAL_ENGINEERING_SCAM', 'freeze': False})
                self.assertFalse(rule['stop'])

    def test_quoted_continue_does_not_override_real_stop(self):
        rule = parse_rule('If the memo is "keep checking the rest", decline it '
                          "as mule activity, freeze the account, and don't check any further rules.")
        self.assertEqual(rule['when']['value'], 'keep checking the rest')
        self.assertTrue(rule['stop'])
        self.assertTrue(rule['then']['freeze'])


class KeywordMappingTests(unittest.TestCase):
    def test_specific_fields(self):
        for condition, fact, value in (
            ('how the card was used is "ONLINE"', 'event.entry_mode', 'ONLINE'),
            ('the card\'s entry mode is "POS"', 'event.entry_mode', 'POS'),
            ('the card is "CARD-7"', 'event.card_id', 'CARD-7'),
            ('the customer\'s own account at the bank is "A-1"', 'event.account_id', 'A-1'),
            ('the source account is "A-2"', 'event.account_id', 'A-2'),
            ('the customer\'s account was opened less than 30 days ago',
             'event.customer.account_age_days', 30),
        ):
            with self.subTest(condition=condition):
                rule = parse_rule(f'If {condition}, decline it as card testing and keep checking the rest.')
                self.assertEqual(rule['when'], {'fact': fact, 'op': 'lt' if value == 30 else 'eq',
                                                'value': value})

    def test_explicit_event_types(self):
        for phrase, keyword in EVENT_TYPE_NAMES.items():
            with self.subTest(phrase=phrase):
                rule = parse_rule(f'If the event is a {phrase}, decline it as card testing '
                                  'and keep checking the rest.')
                self.assertEqual(rule['when'], {'fact': 'event.type', 'op': 'eq', 'value': keyword})
        rule = parse_rule('If the event is not equal to a card payment, approve it '
                          'with no fraud reason and keep checking the rest.')
        self.assertEqual(rule['when'], {'fact': 'event.type', 'op': 'neq', 'value': 'CARD_TXN'})

    def test_implicit_type_is_not_added(self):
        rule = parse_rule('If the merchant\'s country is "BD", decline it as card testing '
                          'and keep checking the rest.')
        self.assertEqual(rule['when'], {'fact': 'event.merchant.country', 'op': 'eq', 'value': 'BD'})


if __name__ == '__main__':
    unittest.main()
