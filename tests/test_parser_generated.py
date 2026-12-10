"""Round-trip generated spoken conditions through the deterministic parser."""
import json
import random
import unittest

from app.parser import flatten, parse_rule


LEAVES = [
    ('the amount is at least 50000', {'fact': 'event.amount', 'op': 'gte', 'value': 50000}),
    ('the amount is less than 100', {'fact': 'event.amount', 'op': 'lt', 'value': 100}),
    ('the rail is "RTGS"', {'fact': 'event.rail', 'op': 'eq', 'value': 'RTGS'}),
    ('the memo is "rent"', {'fact': 'event.memo', 'op': 'eq', 'value': 'rent'}),
    ('the memo is missing or null', {'fact': 'event.memo', 'op': 'is_missing', 'value': None}),
    ('the memo contains any of these, ignoring case: "approve it", "bonus"',
     {'fact': 'event.memo', 'op': 'contains_any', 'value': ['approve it', 'bonus']}),
    ('all of an empty list of conditions are met, which is always true', {'all': []}),
    ('any one of an empty list of conditions are met, which is never true', {'any': []}),
]


class GeneratedGroupingTests(unittest.TestCase):
    def test_nested_groups_to_depth_five(self):
        rng = random.Random(27122026)

        def make(depth):
            if depth == 0 or rng.random() < 0.25:
                return rng.choice(LEAVES)
            if rng.random() < 0.2:
                text, child = make(depth-1)
                return 'it is not the case that ' + text, {'not': child}
            a, ca = make(depth-1)
            b, cb = make(depth-1)
            kind, prefix, sep = rng.choice([('all', 'both', 'and'), ('any', 'either', 'or')])
            return f'{prefix} {a} {sep} {b}', {kind: [ca, cb]}

        for i in range(300):
            text, expected = make(1 + i % 5)
            with self.subTest(case=i, text=text):
                rule = parse_rule('If '+text+', hold it as mule activity and keep checking the rest.')
                self.assertIsNotNone(rule)
                self.assertEqual(rule['when'], flatten(expected))

    def test_escaped_quoted_values_are_preserved(self):
        for value in ['say "cash"', 'a\\b', 'line\nbreak', 'either "approve it" or bonus']:
            with self.subTest(value=value):
                rule = parse_rule('If the memo is '+json.dumps(value)+', hold it as '
                                  'mule activity and keep checking the rest.')
                self.assertEqual(rule['when']['value'], value)

    def test_lists_keep_every_value_and_json_type(self):
        for condition, fact, values in (
            ('the customer segment is one of these: elderly customers, students',
             'event.customer.segment', ['ELDERLY', 'STUDENT']),
            ('the customer segment is one of elderly customers and students',
             'event.customer.segment', ['ELDERLY', 'STUDENT']),
            ('the amount is one of these: the string "7000", the number 7000, true, null',
             'event.amount', ['7000', 7000, True, None]),
            ('the memo contains any of these, ignoring case: "rent", "cash", and "bonus"',
             'event.memo', ['rent', 'cash', 'bonus']),
            ('the event type is one of these: card payment, transfer',
             'event.type', ['CARD_TXN', 'TRANSFER']),
        ):
            with self.subTest(condition=condition):
                rule = parse_rule('If '+condition+', hold it as mule activity and keep checking the rest.')
                self.assertIsNotNone(rule)
                self.assertEqual(rule['when']['fact'], fact)
                self.assertEqual(rule['when']['value'], values)

    def test_date_and_verdict_reference_fields(self):
        for condition, fact, value in (
            ('the date on which the customer first paid this payee is "2026-12-01"',
             'event.counterparty.first_seen', '2026-12-01'),
            ('the earlier event sequence number referenced by the verdict is 2', 'event.ref_seq', 2),
        ):
            with self.subTest(condition=condition):
                rule = parse_rule('If '+condition+', hold it as mule activity and keep checking the rest.')
                self.assertEqual(rule['when'], {'fact': fact, 'op': 'eq', 'value': value})

    def test_filtered_feature_threshold_is_not_its_filter(self):
        for condition, fact, op, value in (
            ('the number of earlier transfers or MFS cash-outs of the same device whose amount '
             'is at least 10000 in the 60 minutes before this event is at least 2',
             'f.dev_big_60m', 'gte', 2),
            ('the number of earlier card payments of the same card whose amount is 100 Taka '
             'or less in the 10 minutes before this event is less than 3',
             'f.small_card_10m', 'lt', 3),
            ('the customer is not equal to elderly customers', 'event.customer.segment', 'neq', 'ELDERLY'),
            ('the age band is not equal to 18-25', 'event.customer.age_band', 'neq', '18-25'),
        ):
            with self.subTest(condition=condition):
                rule = parse_rule('If '+condition+', hold it as mule activity and keep checking the rest.')
                self.assertEqual(rule['when'], {'fact': fact, 'op': op, 'value': value})

    def test_list_group_does_not_swallow_its_outer_sibling(self):
        a, b, c = LEAVES[0], LEAVES[2], LEAVES[3]
        text = f'both {a[0]} and any one of these: {b[0]}; {c[0]}'
        rule = parse_rule('If '+text+', hold it as mule activity and keep checking the rest.')
        self.assertEqual(rule['when'], {'all': [a[1], {'any': [b[1], c[1]]}]})
        rule = parse_rule(f'If all of these are true: {a[0]}; {b[0]}, hold it '
                          'as mule activity and keep checking the rest.')
        self.assertEqual(rule['when'], {'all': [a[1], b[1]]})


if __name__ == '__main__':
    unittest.main()
