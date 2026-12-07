from decimal import Decimal
from unittest import TestCase
from uuid import UUID

from apps.statement_preview.fixtures import PROJECT, SAMPLES
from apps.statement_preview.preview import HeldStatement, preview_fixed_csv


class SyntheticStatementPreviewTests(TestCase):
    def test_fixed_samples_signed_exact_cents_and_source_order(self):
        good=preview_fixed_csv(SAMPLES["SYN-STMT-OK"],statement_id="SYN-STMT-OK",project_id=PROJECT)
        self.assertEqual([row.day for row in good.rows],["2026-01-03","2026-01-02"])
        self.assertEqual([row.row_id for row in good.rows],["SYN-ROW-02","SYN-ROW-01"])
        self.assertEqual([row.signed for row in good.rows],[Decimal("40.00"),Decimal("-10.25")])
        self.assertEqual((good.opening,good.computed,good.declared),
                         (Decimal("1000.20"),Decimal("1029.95"),Decimal("1029.95")))
        self.assertTrue(good.matches)
        mismatch=preview_fixed_csv(SAMPLES["SYN-STMT-MISMATCH"],statement_id="SYN-STMT-MISMATCH",project_id=PROJECT)
        self.assertEqual((mismatch.declared,mismatch.computed),(Decimal("1029.96"),Decimal("1029.95")))
        self.assertFalse(mismatch.matches)

    def test_malformed_or_ambiguous_fixture_is_held_without_partial_output(self):
        fixed=SAMPLES["SYN-STMT-OK"]
        variations=[
            fixed.replace("SYN-ROW-01","SYN-ROW-02"),
            fixed.replace("SYN-ROW-01","unknown"),
            fixed.replace("40.00","40.001"),
            fixed.replace("40.00","-40.00"),
            fixed.replace("40.00","0.00"),
            fixed.replace("40.00","4e1"),
            fixed.replace("DEBIT","UNKNOWN"),
            fixed.replace("2026-01-03","2026-02-01"),
            fixed.replace("2026-01-03","2026-01-3"),
            fixed.replace("2026-01-03","2026-01-32"),
            fixed.replace("2026-01-31","2025-12-01"),
            fixed.replace("10.25,EGP","10.25,USD"),
            fixed.replace("EGP","USD",1),
            fixed.replace("10.25,EGP","10.25,EGP,extra"),
            fixed.replace("10.25,EGP",'"10.25,EGP'),
            fixed.replace("SYN-STMT-OK,","SYN-STMT-MISMATCH,"),
            fixed.replace(str(PROJECT),"00000000-0000-4000-8000-000000000012"),
        ]
        for variant in variations:
            with self.subTest(variant=variant):
                with self.assertRaises(HeldStatement):
                    preview_fixed_csv(variant,statement_id="SYN-STMT-OK",project_id=PROJECT)
        with self.assertRaises(HeldStatement):
            preview_fixed_csv(fixed,statement_id="SYN-STMT-OK",
                              project_id=UUID("00000000-0000-4000-8000-000000000012"))
