"""Fresh wording for the published Rule Language, independent of the seed cache."""
import unittest

from app.parser import parse_rule


class WordingTests(unittest.TestCase):
    def check_wording(self, subjects, fact, op, value):
        self.check_condition(subjects, {"fact": fact, "op": op, "value": value})

    def check_condition(self, subjects, expected):
        for subject in subjects:
            with self.subTest(subject=subject):
                rule = parse_rule(f"If {subject}, hold it as mule activity and keep checking the rest.")
                self.assertIsNotNone(rule)
                self.assertEqual(rule["when"], expected)

    def test_nested_groups_keep_both_rail_values(self):
        rails = {"fact": "event.rail", "op": "in", "value": ["RTGS", "INTERNAL"]}
        amount = {"fact": "event.amount", "op": "gte", "value": 100}
        self.check_condition([
            "either the rail is one of these: RTGS or INTERNAL or the amount is at least 100",
        ], {"any": [rails, amount]})
        self.check_condition([
            "both the rail is one of these: RTGS and INTERNAL and the amount is at least 100",
            "all of these: the rail is one of these: RTGS, and INTERNAL; the amount is at least 100",
        ], {"all": [rails, amount]})
        self.check_condition([
            "either both the rail is one of these: RTGS and INTERNAL and the amount is at least 100 "
            "or the memo is missing or null",
        ], {"any": [{"all": [rails, amount]},
                    {"fact": "event.memo", "op": "is_missing", "value": None}]})

    def test_group_members_are_not_mistaken_for_list_values(self):
        self.check_condition([
            "the amount is at least 100 and elderly customers",
            "all of these: the amount is at least 100, and elderly customers",
        ], {"all": [{"fact": "event.amount", "op": "gte", "value": 100},
                    {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"}]})
        self.check_condition([
            "both the hour shown by a clock in Dhaka is one of these: the number 4 and the number 5 "
            "and the number of earlier failed logins of the same customer in the previous 45 minutes "
            "is at least 2",
        ], {"all": [{"fact": "txn.hour", "op": "in", "value": [4, 5]},
                    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2}]})

    def test_either_group_can_contain_a_history_feature_with_two_event_types(self):
        self.check_condition([
            "either the sum of amounts from earlier logins or transfers of the same customer "
            "in the 60 minutes before this event is at least 500 or the amount is at least 1000",
        ], {"any": [{"fact": "f.cust_amt_60m", "op": "gte", "value": 500},
                    {"fact": "event.amount", "op": "gte", "value": 1000}]})

    def test_either_separator_belongs_to_the_next_inequality(self):
        self.check_condition([
            "either the memo is missing or null or more than 2 failed logins occurred for the "
            "same customer in the previous 45 minutes",
        ], {"any": [{"fact": "event.memo", "op": "is_missing", "value": None},
                    {"fact": "f.failed_logins_45m", "op": "gt", "value": 2}]})

    def test_past_login_filter_does_not_replace_the_count_comparison(self):
        self.check_wording([
            "the number of earlier logins of the same customer whose success equals false "
            "in the 45 minutes before this event equals the number 2",
            "the number of earlier logins of the same customer whose login success is equal to false "
            "in the 45 minutes before this event equals the number 2",
        ], "f.failed_logins_45m", "eq", 2)

    def test_past_payee_date_filter_does_not_replace_the_sum_comparison(self):
        self.check_wording([
            "the sum of amounts over earlier transfers from the same account whose payee’s first-paid date "
            "is missing or null in the 90 minutes before this event is at least 1000",
        ], "f.out_new_sum_90m", "gte", 1000)

    def test_history_window_and_source_account_wording(self):
        self.check_wording([
            "the count of earlier card payments of this card in the 10 minutes immediately before this event "
            "is at least 4",
        ], "f.card_count_10m", "gte", 4)
        self.check_wording([
            "the number of different source accounts sending transfers to this payee in the 15 minutes "
            "before this event, including the current one, is at least 2",
        ], "f.senders_15m", "gte", 2)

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

    def test_previous_and_preceding_windows(self):
        payment = "the same account made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment)"
        self.check_wording([
            f"{payment} in the previous 10 minutes",
            f"{payment} during the preceding 10 minutes",
            f"{payment} in the 10 minutes preceding this event",
        ], "f.out_count_10m", "gte", 1)

    def test_undefined_window_does_not_read_current_event(self):
        rule = parse_rule("If the same account's number of transfers in the preceding 13 minutes "
                          "is at least 2, hold it as mule activity and keep checking the rest.")
        self.assertTrue(rule["when"]["fact"].startswith("undefined."))

    def test_undefined_elapsed_feature_does_not_read_current_card(self):
        rule = parse_rule("If the card was used online 5 minutes ago or less, hold it "
                          "as mule activity and keep checking the rest.")
        self.assertTrue(rule["when"]["fact"].startswith("undefined."))

    def test_distinct_history_counts(self):
        self.check_wording([
            "the number of distinct devices for logins of that same customer in the previous 60 minutes is 2 or more",
            "the number of distinct devices the same customer used to sign in in the previous 60 minutes is at least 2",
        ], "f.devices_60m", "gte", 2)

    def test_successful_sign_in_history(self):
        self.check_wording([
            "the customer last signed in successfully 10 minutes ago or less",
            "the customer had a successful sign-in 10 minutes ago or less",
        ], "f.mins_since_login", "lte", 10)

    def test_most_recent_successful_sign_in_can_use_a_minimum(self):
        self.check_wording([
            "the number of full minutes since the customer last signed in successfully is at least 2",
        ], "f.mins_since_login", "gte", 2)

    def test_a_completed_sign_in_is_successful(self):
        self.check_wording([
            "the customer last signed in 5 minutes ago or less",
        ], "f.mins_since_login", "lte", 5)

    def test_failed_logins_can_be_described_by_their_result(self):
        self.check_wording([
            "the number of logins where the login did not succeed for the same customer in the previous 45 minutes is at least 2",
            "the number of earlier logins of the same customer whose success equals false in the 45 minutes before this event is at least 2",
        ], "f.failed_logins_45m", "gte", 2)

    def test_compact_age_band_lists(self):
        self.check_wording([
            "the customer's age band is one of these: 18-25, 60+",
            "the customer's age group is one of 18-25 and 60+",
        ], "event.customer.age_band", "in", ["18-25", "60+"])

    def test_mixed_age_band_values_keep_their_types(self):
        self.check_wording([
            'the customer’s age band is none of these: 60+, the number 60, "18-25"',
        ], "event.customer.age_band", "not_in", ["60+", 60, "18-25"])

    def test_age_list_descriptions(self):
        self.check_wording([
            "the customer’s age bracket is one of these age brackets: 18-25 or 60+",
        ], "event.customer.age_band", "in", ["18-25", "60+"])
        self.check_wording([
            "the customer’s age band is none of the following bands: 18-25 and 60+",
        ], "event.customer.age_band", "not_in", ["18-25", "60+"])

    def test_value_list_with_an_oxford_comma(self):
        self.check_wording([
            "the hour shown by a clock in Dhaka is one of these: the number 4, or the number 5",
        ], "txn.hour", "in", [4, 5])
        self.check_wording([
            'the memo contains any of these, ignoring case: "rent", "food", and "bills"',
        ], "event.memo", "contains_any", ["rent", "food", "bills"])

    def test_elapsed_time_since_device_change(self):
        self.check_wording([
            "5 minutes or less have passed since the customer moved to a new device",
            "the time elapsed since the customer switched devices is 5 minutes or less",
            "the customer switched to another device 5 minutes ago or less",
        ], "f.mins_since_device_change", "lte", 5)

    def test_device_from_the_previous_change(self):
        self.check_wording([
            'the new device ID from the customer’s most recent earlier device change equals "D-2"',
            'the device the customer last changed to is "D-2"',
        ], "f.new_device", "eq", "D-2")
        self.check_wording([
            'the device used for this transfer is "D-2"',
        ], "event.device_id", "eq", "D-2")

    def test_typographic_possessives_preserve_fields_and_literal_values(self):
        self.check_wording([
            'the merchant’s country is one of these: "BD", "US"',
        ], "event.merchant.country", "in", ["BD", "US"])
        self.check_wording([
            'the payee’s name is "O’Connor"',
        ], "event.counterparty.name", "eq", "O’Connor")

    def test_latest_password_reset_method(self):
        self.check_wording([
            'how the account’s latest earlier password reset was done is "CALL_CENTER"',
            'the method used for the customer’s most recent earlier password reset is "CALL_CENTER"',
        ], "f.last_reset_method", "eq", "CALL_CENTER")
        self.check_wording([
            'how the password was reset is "CALL_CENTER"',
        ], "event.method", "eq", "CALL_CENTER")

    def test_typographic_stop_phrase_preserves_the_condition(self):
        rule = parse_rule("If the amount is at least 5000, decline it as an account takeover "
                          "and don’t check any further rules.")
        self.assertTrue(rule["stop"])
        self.assertEqual(rule["when"], {"fact": "event.amount", "op": "gte", "value": 5000})

    def test_feature_comparison_is_not_a_filter_on_individual_events(self):
        self.check_wording([
            "the number of card payments on the same card in the 10 minutes before this one is 100 or less",
        ], "f.card_count_10m", "lte", 100)
        self.check_wording([
            "the largest card payment on the same card in the 30 minutes before this one is at least 10000",
        ], "f.card_max_30m", "gte", 10000)

    def test_fixed_event_amount_filter_does_not_steal_the_outer_operator(self):
        self.check_wording([
            "the number of card payments of 100 Taka or less on the same card in the previous 10 minutes is at least 2",
            "the number of card payments with an amount of at most 100 on the same card in the preceding 10 minutes is 2 or more",
        ], "f.small_card_10m", "gte", 2)

    def test_undefined_amount_filter_does_not_use_an_unfiltered_count(self):
        rule = parse_rule("If the number of card payments of at least 137 Taka on the same card "
                          "in the preceding 10 minutes is at least 2, hold it as mule activity "
                          "and keep checking the rest.")
        self.assertTrue(rule["when"]["fact"].startswith("undefined."))
