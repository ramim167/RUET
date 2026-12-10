"""Natural-language coverage for every event-field row in the keyword table."""
import json
import unittest

from app.keywords import EVENT_FIELDS
from app.parser import parse_rule


FIELDS = {
    'type': ('the type of the event', 'TRANSFER'),
    'amount': ('the amount', 1000),
    'account_id': ("the customer's own account at the bank", 'A-1'),
    'customer.id': ("the customer's identifier", 'C-1'),
    'customer.segment': ('the customer segment', 'ELDERLY'),
    'customer.age_band': ('the age group', '60+'),
    'customer.account_age_days': ('the number of days since the account was opened', 30),
    'customer.last_active_days': ('the number of days since the customer was last active', 10),
    'customer.avg_monthly_out': ("the customer's average monthly outgoing amount", 30000),
    'customer.home_geo': ("the customer's usual district", 'Rajshahi'),
    'geo': ('the place where the event was made', 'Dhaka'),
    'device_id': ('the device used', 'D-1'),
    'rail': ('the rail', 'RTGS'),
    'memo': ('the memo', 'rent'),
    'counterparty.account_id': ("the payee's account", 'X-1'),
    'counterparty.bank': ("the payee's bank", 'Bank'),
    'counterparty.name': ("the payee's name", 'Payee'),
    'counterparty.first_seen': ('the date on which the customer first paid this payee', '2026-12-01'),
    'agent_id': ('the MFS agent', 'G-1'),
    'card_id': ('the card identifier', 'K-1'),
    'merchant.id': ('the merchant identifier', 'M-1'),
    'merchant.category': ("the merchant's category", 'GROCERY'),
    'merchant.country': ("the merchant's country", 'BD'),
    'entry_mode': ('how the card was used', 'ONLINE'),
    'biller_category': ('the biller category', 'ELECTRICITY'),
    'source': ('who paid the salary', 'Employer'),
    'source_country': ('the source country', 'AE'),
    'success': ('whether the login worked', False),
    'old_device_id': ('the device before the change', 'D-old'),
    'new_device_id': ('the device after the change', 'D-new'),
    'method': ('the method used to reset the password', 'SMS_OTP'),
    'beneficiary.account_id': ('the account saved as a payee', 'X-1'),
    'beneficiary.bank': ("the saved payee's bank", 'Bank'),
    'beneficiary.name': ("the saved payee's name", 'Payee'),
    'ref_seq': ('the earlier event sequence number referenced by the verdict', 2),
    'verdict': ("the analysts' verdict", 'FRAUD'),
}


class EventFieldCoverageTests(unittest.TestCase):
    def test_every_published_field_maps_to_its_keyword(self):
        self.assertEqual({'event.'+field for field in FIELDS}, EVENT_FIELDS)
        for field, (subject, value) in FIELDS.items():
            with self.subTest(field=field):
                rule = parse_rule('If '+subject+' is '+json.dumps(value)+', hold it '
                                  'as mule activity and keep checking the rest.')
                self.assertIsNotNone(rule)
                self.assertEqual(rule['when'], {'fact': 'event.'+field, 'op': 'eq', 'value': value})


if __name__ == '__main__':
    unittest.main()
