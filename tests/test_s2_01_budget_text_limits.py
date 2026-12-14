from copy import deepcopy
from uuid import uuid4

from django.test import Client, TestCase, override_settings

from apps.access_control.models import ProjectAccess
from apps.budgets.inputs import InvalidBudgetInput, normalize_budget_command
from apps.budgets.models import (
    BudgetAuditEvent, BudgetCoverage, BudgetLine, BudgetRequest, BudgetResource,
    BudgetUnit, BudgetVersion, CostElement,
)
from apps.budgets.policies import BudgetPermission

from .test_s2_01_budget_acceptance import BudgetFixture


@override_settings(
    ERP_INTERNAL_HOSTS=("staff.test",), ERP_OWNER_HOSTS=("owner.test",),
    ALLOWED_HOSTS=["staff.test", "owner.test"],
)
class BudgetTextTests(BudgetFixture, TestCase):
    def setUp(self):
        self.setup_budget_fixture()
        self.client = Client(HTTP_HOST="staff.test")
        self.client.force_login(self.maker)

    def snapshot(self):
        return {
            model: list(model.objects.order_by("pk").values())
            for model in (BudgetVersion, BudgetLine, BudgetResource, BudgetCoverage,
                          CostElement, BudgetUnit, BudgetAuditEvent, BudgetRequest)
        }

    def assert_limit(self, response, path, limit, before):
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertEqual(body["code"], "validation_error")
        message, = body["field_errors"][path]
        self.assertIn(f"{limit} حرفًا", message)
        self.assertEqual(self.snapshot(), before)

    def test_line_resources_and_coverage_lengths_are_atomic(self):
        draft = self.create_draft([self.direct_line("1.00")])
        key = str(uuid4())
        text = "ب" * 119 + " "
        line = self.resource_line([self.direct_estimate("20.00")], cost="MAT")
        line["component_key"] = text
        line["resources"][0]["description"] = text * 2
        line["coverage"] = [{
            "resource_position": 1, "component_key": text, "share_key": text,
            "category": "MATERIAL", "contribution": "COMPANY_SEPARATE",
            "material_key": text, "plan_ref": text * 2, "unit_id": self.ea,
            "quantity": "1.0000", "required_quantity": "1.0000",
        }]

        def edit(item):
            data = {"version_id": draft["id"], "expected_revision": draft["revision"], "lines": [item]}
            return self.client.post(
                f"/api/v1/budgets/{self.project.pk}/commands/", {"operation": "EDIT", "data": data},
                content_type="application/json", HTTP_IDEMPOTENCY_KEY=key,
            )

        before = self.snapshot()
        for group, field, limit in (
            ("", "component_key", 120), ("", "bucket_kind", 12), ("", "method", 8),
            ("resources", "description", 240), ("resources", "method", 8),
            ("coverage", "component_key", 120), ("coverage", "share_key", 120),
            ("coverage", "material_key", 120), ("coverage", "plan_ref", 240),
            ("coverage", "category", 12), ("coverage", "contribution", 24),
        ):
            with self.subTest(group=group, field=field):
                bad = deepcopy(line)
                row = bad[group][0] if group else bad
                path = "lines[0]" + (f".{group}[0]" if group else "") + "." + field
                row[field] = "م" * (limit + 1)
                self.assert_limit(edit(bad), path, limit, before)
                if field in ("bucket_kind", "method", "category", "contribution"):
                    row[field] = "X" * limit
                    self.assertEqual(edit(bad).status_code, 422)
                    self.assertEqual(self.snapshot(), before)

        saved = edit(line)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(BudgetLine.objects.get().component_key, text)
        self.assertEqual(BudgetResource.objects.get().description, text * 2)
        coverage = BudgetCoverage.objects.get()
        for field in ("component_key", "share_key", "material_key", "plan_ref"):
            self.assertEqual(getattr(coverage, field), line["coverage"][0][field])
        after = self.snapshot()
        for model in (BudgetRequest, BudgetAuditEvent):
            self.assertEqual(len(after[model]), len(before[model]) + 1)
        self.assertEqual(edit(line).json(), saved.json())
        self.assertEqual(self.snapshot(), after)

    def test_shorthand_and_transfer_validate_only_the_stored_description(self):
        common = {"version_id": str(uuid4()), "expected_revision": 1}
        text = "س" * 240
        estimate = self.computed_estimate("1.0000", "2.0000", source_scope=text + "س")
        line = {"method": "RESOURCE", "estimate": estimate}
        with self.assertRaises(InvalidBudgetInput) as error:
            normalize_budget_command("EDIT", dict(common, line=line))
        self.assertIn("line.resources[0].description", error.exception.field_errors)
        transfer = dict(common, reason="نقل", source_line_id=str(uuid4()),
                        destination_line_ids=[str(uuid4())], lines=[line])
        with self.assertRaises(InvalidBudgetInput) as error:
            normalize_budget_command("TRANSFER", transfer)
        self.assertIn("lines[0].resources[0].description", error.exception.field_errors)
        line["description"] = text
        resource = normalize_budget_command("TRANSFER", transfer)["lines"][0]["resources"][0]
        self.assertEqual(resource["description"], text)
        self.assertEqual(resource["estimate"], estimate)

    def test_reference_json_requires_reference_permission(self):
        before = self.snapshot()
        response = self.client.post(
            "/api/v1/budgets/references/UNIT/", {"code": "LAB", "meaning": "وحدة"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_reference_lengths_and_unbounded_notes(self):
        editor = self.account("reference-editor", ProjectAccess.Role.OPERATOR,
                              (BudgetPermission.MANAGE_COST_REFERENCE,))
        self.client.force_login(editor)
        for kind, model in (("UNIT", BudgetUnit), ("COST_ELEMENT", CostElement)):
            with self.subTest(kind=kind):
                url = f"/api/v1/budgets/references/{kind}/"
                data = {"code": "A" * 24, "meaning": "م" * 240, "description": "و" * 500, "reason": "س" * 500}
                for _ in range(2):
                    before = self.snapshot()
                    for field, limit in (("code", 24), ("meaning", 240)):
                        bad = {**data, field: data[field] + "X"}
                        self.assert_limit(self.client.post(url, bad, content_type="application/json"),
                                          "reference." + field, limit, before)
                    saved = self.client.post(url, data, content_type="application/json")
                    self.assertEqual(saved.status_code, 200)
                    data["id"] = saved.json()["id"]
                    record = model.objects.get(pk=data["id"])
                    self.assertEqual(record.meaning, data["meaning"])
                    self.assertEqual(record.description, data["description"])
                    self.assertEqual(BudgetAuditEvent.objects.count(), len(before[BudgetAuditEvent]) + 1)
                    data["description"] += "أ"
                changed = dict(data, meaning="بديل")
                self.assertEqual(self.client.post(url, changed, content_type="application/json").status_code, 409)
