"""Regression tests for the spoken rule parser; no model or cache required."""
import unittest

from app.parser import parse_rule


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


if __name__ == '__main__':
    unittest.main()
