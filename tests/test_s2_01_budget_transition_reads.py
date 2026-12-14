from uuid import uuid4

from django.db import DatabaseError, transaction
from django.test import TestCase
from psycopg.types.json import Jsonb

from apps.budgets.models import BudgetResource

from .test_s2_01_budget_acceptance import BudgetFixture
from .test_s2_01_budget_postgres import run_sql


class BudgetTransitionReadsTests(BudgetFixture, TestCase):
    def setUp(self):
        self.setup_budget_fixture()

    def test_digest_against_full_jsonb_with_mixed_lines(self):
        estimates = [
            self.computed_estimate("1.0000", "2.0000", reference="مرجع\n1"),
            self.direct_estimate("0.50", reference='\\ "content": null %s'),
        ]
        line = self.resource_line(estimates)
        line["resources"].reverse()
        line["resources"][0]["description"] = 'سطر\t"\\\n %'
        draft = self.create_draft([
            line,
            self.direct_line("0.00", cost="IND", bucket="SHARED"),
            self.direct_line("1.00", cost="IND", bucket="CONTINGENCY"),
        ])
        for basis in (None, uuid4()):
            with self.subTest(basis=basis):
                original, digest = run_sql("""
                    WITH args AS (SELECT %s::uuid AS v, %s::jsonb AS refs, %s::uuid AS basis)
                    SELECT encode(sha256(convert_to(jsonb_build_object(
                               'basis', basis, 'references', refs, 'revision', 8,
                               'content', public.budget_content(v)
                           )::text, 'UTF8')), 'hex'),
                           public.budget_content_digest(v, refs, basis, 8)
                    FROM args
                """, [draft["id"], Jsonb({"note": '"content": null'}), basis])[0]
                self.assertEqual(original, digest)

    def test_equal_amount_inputs_still_check_each_resource(self):
        line = self.resource_line([
            self.computed_estimate("1.0000", "2.0000", reference=str(i)) for i in range(4)
        ])
        draft = self.create_draft([line])
        resources = list(BudgetResource.objects.filter(line__version_id=draft["id"]))
        self.assertEqual(len(resources), 4)
        validate = "SELECT public.budget_validate_content(%s, true)"
        run_sql(validate, [draft["id"]])
        # Fixture-owner edits inside savepoints exercise the final validator
        # independently of draft input validation. Each failure rolls back.
        for field, value, error in (
            ("source_ref", "  ", "BUDGET_ESTIMATE_EVIDENCE_REQUIRED"),
            ("quantity", "1.00000", "BUDGET_DECIMAL_BOUND"),
            ("unit_id", str(self.ea), "BUDGET_UNIT_MISMATCH"),
            ("unit_price", "3.00", "BUDGET_AMOUNT_MISMATCH"),
        ):
            with self.subTest(field=field), self.assertRaisesMessage(DatabaseError, error), transaction.atomic():
                resource = resources[-1]
                BudgetResource.objects.filter(pk=resource.pk).update(estimate={**resource.estimate, field: value})
                run_sql(validate, [draft["id"]])
        with self.assertRaisesMessage(DatabaseError, "BUDGET_AMOUNT_MISMATCH"), transaction.atomic():
            BudgetResource.objects.filter(pk=resources[-1].pk).update(amount="2.01")
            run_sql(validate, [draft["id"]])
