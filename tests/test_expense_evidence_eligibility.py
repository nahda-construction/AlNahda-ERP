from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from apps.expense_evidence.services import eligibility_for


class ExpenseEvidenceEligibilityTests(SimpleTestCase):
    def test_rejects_non_uuid_before_reading(self):
        request = object()
        voucher_id = uuid4()
        for value in (None, str(voucher_id), voucher_id.bytes, "", 1, True, {}):
            with self.subTest(value=value), patch("apps.expense_evidence.services.read") as read:
                with self.assertRaisesRegex(TypeError, "voucher_id must be a UUID"):
                    eligibility_for(request, value)
                read.assert_not_called()

    def test_explicit_uuid_uses_the_existing_reader(self):
        request = object()
        voucher_id = uuid4()
        with patch("apps.expense_evidence.services.read", return_value={"status": "SUBMITTED"}) as read:
            self.assertIsNone(eligibility_for(request, voucher_id))
        read.assert_called_once_with(request, voucher_id)
