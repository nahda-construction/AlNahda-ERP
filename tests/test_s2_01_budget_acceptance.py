from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.access_control.models import ProjectAccess
from apps.access_control.policies import EMPLOYEE_GROUP
from apps.budgets.inputs import InvalidBudgetInput, normalize_budget_command
from apps.budgets.models import (
    BudgetApproval, BudgetAuditEvent, BudgetCoverage, BudgetLine, BudgetRequest, BudgetResource,
    BudgetScope, BudgetUnit, BudgetVersion, CostElement,
)
from apps.budgets.policies import BudgetPermission
from apps.budgets.reads import (
    BudgetReadConflict, budget_audit, budget_page, budget_resources, compare_budget_versions,
)
from apps.budgets.services import BudgetCommandError, execute_budget_command, execute_budget_reference_command
from apps.projects.models import Party, Project, WorkNode


class BudgetInputTests(SimpleTestCase):
    def test_exact_decimal_evidence_preserves_scale_and_rejects_non_finite_input(self):
        version_id = str(uuid4())
        request = {
            "version_id": version_id,
            "expected_revision": 0,
            "line": {"method": "DIRECT", "estimate": {"source_amount": Decimal("1.2")}},
        }
        normalized = normalize_budget_command("EDIT", request)
        self.assertEqual(normalized["line"]["estimate"]["source_amount"], "1.20")
        for bad_amount in ("1.201", "-0.10", Decimal("Infinity"), Decimal("NaN"), 0.1):
            with self.subTest(amount=bad_amount), self.assertRaises(InvalidBudgetInput):
                request["line"]["estimate"]["source_amount"] = bad_amount
                normalize_budget_command("EDIT", request)

    def test_edit_mode_is_unambiguous_and_empty_draft_can_remain_empty(self):
        request = {"version_id": str(uuid4()), "expected_revision": 0, "lines": []}
        self.assertEqual(normalize_budget_command("EDIT", request)["lines"], [])
        with self.assertRaises(InvalidBudgetInput):
            normalize_budget_command("EDIT", {**request, "remove_line_id": str(uuid4())})



class BudgetFixture:
    fixtures = ["s1_03_demo"]

    def setup_budget_fixture(self):
        self.project = Project.objects.get(code="DEMO-A")
        self.other_project = Project.objects.get(code="DEMO-B")
        self.node = WorkNode.objects.get(project=self.project, code="A-ITEM")
        self.other_node = WorkNode.objects.get(project=self.other_project, code="B-ITEM")
        self.elements = {kind: str(CostElement.objects.get(code=kind).pk) for kind in (
            "MAT", "LAB", "SUB", "EQP", "LOG", "IND", "OTHER",
        )}
        self.ea = str(BudgetUnit.objects.get(code="EA").pk)
        self.hour = str(BudgetUnit.objects.get(code="H").pk)
        self.maker = self.account("maker", ProjectAccess.Role.OPERATOR, (
            BudgetPermission.PREPARE, BudgetPermission.SUBMIT, BudgetPermission.VIEW_DRAFT,
            BudgetPermission.VIEW_APPROVED,
        ))
        self.reviewer = self.account("reviewer", ProjectAccess.Role.OPERATOR, (
            BudgetPermission.REVIEW, BudgetPermission.RETURN, BudgetPermission.VIEW_DRAFT,
        ))
        self.manager = self.account("manager", ProjectAccess.Role.MANAGER, (
            BudgetPermission.APPROVE, BudgetPermission.CANCEL_FUTURE, BudgetPermission.CANCEL_DRAFT,
            BudgetPermission.VIEW_APPROVED, BudgetPermission.VIEW_SCHEDULED,
            BudgetPermission.VIEW_CANCELLED, BudgetPermission.VIEW_DRAFT,
            BudgetPermission.COMPARE, BudgetPermission.VIEW_AUDIT,
        ))

    @staticmethod
    def permission(action):
        return Permission.objects.get(
            content_type__app_label="budgets",
            content_type__model="budgetscope",
            codename=f"budget_{action.value.lower()}",
        )

    def account(self, title, role, permissions, *, project=None, internal=True, **flags):
        actor = get_user_model().objects.create_user(username=f"qa-budget-{title}", **flags)
        if internal:
            employee_group, _ = Group.objects.get_or_create(name=EMPLOYEE_GROUP)
            actor.groups.add(employee_group)
        ProjectAccess.objects.create(
            user=actor,
            project=project or self.project,
            role=role,
            granted_by=actor,
            granted_at=timezone.now(),
        )
        actor.user_permissions.add(*(self.permission(permission) for permission in permissions))
        return actor

    def command(self, operation, payload=None, *, actor=None, project=None, key=None):
        return execute_budget_command(
            actor=actor or self.maker,
            project_id=(project or self.project).pk,
            operation=operation,
            request_key=key or str(uuid4()),
            payload=payload or {},
        )

    def on_version(self, operation, version, payload=None, *, actor=None, key=None):
        return self.command(
            operation,
            {
                "version_id": str(version["id"]),
                "expected_revision": version["revision"],
                **(payload or {}),
            },
            actor=actor,
            key=key,
        )

    def direct_estimate(self, amount, *, reference="QA-QUOTE-1", **extra):
        return {
            "mode": "DOCUMENTED_NET",
            "origin": "DIRECT",
            "source_ref": reference,
            "source_date": date(2026, 11, 30).isoformat(),
            "source_scope": "Synthetic estimate for isolated acceptance",
            "source_amount": amount,
            **extra,
        }

    def computed_estimate(self, quantity, price, *, unit=None, **extra):
        estimate = self.direct_estimate("0.00", **extra)
        del estimate["source_amount"]
        return {
            **estimate,
            "origin": "COMPUTED",
            "unit_id": unit or self.hour,
            "quantity": quantity,
            "unit_price": price,
            **{key: value for key, value in extra.items() if key == "source_amount"},
        }

    def direct_line(self, amount, *, node=None, cost="LAB", bucket="DISTRIBUTED", **estimate):
        work_node = str((node or self.node).pk) if bucket == "DISTRIBUTED" else None
        return {
            "work_node_id": work_node,
            "cost_element_id": self.elements[cost],
            "bucket_kind": bucket,
            "method": "DIRECT",
            "estimate": self.direct_estimate(amount, **estimate),
        }

    def resource_line(self, estimates, *, cost="LAB", node=None):
        return {
            "work_node_id": str((node or self.node).pk),
            "cost_element_id": self.elements[cost],
            "bucket_kind": "DISTRIBUTED",
            "method": "RESOURCE",
            "resources": [
                {"position": i, "description": f"Synthetic resource {i}", "method": estimate["origin"],
                 "estimate": estimate}
                for i, estimate in enumerate(estimates, start=1)
            ],
        }

    def create_draft(self, lines=None, *, clone=None):
        payload = {"reason": "Synthetic estimate"}
        if clone:
            payload = {"cloned_from_version_id": str(clone["id"]), "reason": "Synthetic comparison"}
        draft = self.command("CREATE", payload)
        return self.on_version("EDIT", draft, {"lines": lines}) if lines is not None else draft

    def submit_and_review(self, draft):
        submitted = self.on_version("SUBMIT", draft)
        reviewed = self.on_version(
            "REVIEW", submitted, {"review_fingerprint": submitted["fingerprint"]},
            actor=self.reviewer,
        )
        return {**reviewed, "fingerprint": submitted["fingerprint"]}

    def approve(self, reviewed, *, effective_date=None, key=None):
        payload = {"review_fingerprint": reviewed["fingerprint"]}
        if effective_date:
            payload["effective_date"] = effective_date.isoformat()
        return self.on_version("APPROVE", reviewed, payload, actor=self.manager, key=key)

    def assert_invalid_edit(self, draft, line):
        with self.assertRaises(BudgetCommandError) as rejection:
            self.on_version("EDIT", draft, {"lines": [line]})
        self.assertIn(rejection.exception.status, {400, 409, 422})


class BudgetLifecycleTests(BudgetFixture, TestCase):
    def setUp(self):
        self.setup_budget_fixture()

    def test_n35_empty_draft_is_editable_but_only_a_valid_zero_line_submits(self):
        draft = self.create_draft()
        self.assertEqual(draft["status"], "DRAFT")
        with self.assertRaises(BudgetCommandError):
            self.on_version("SUBMIT", draft)
        zero = self.on_version("EDIT", draft, {"lines": [self.direct_line("0.00")]})
        self.assertEqual(zero["status"], "DRAFT")
        approved = self.approve(self.submit_and_review(zero))
        self.assertEqual((approved["id"], approved["status"]), (draft["id"], "APPROVED"))

    def test_frozen_content_requires_an_accepted_review_before_manager_approval(self):
        draft = self.create_draft([self.direct_line("120.00")])
        submitted = self.on_version("SUBMIT", draft)
        self.assertEqual(submitted["status"], "IN_REVIEW")
        with self.assertRaises(BudgetCommandError):
            self.on_version("EDIT", submitted, {"lines": [self.direct_line("121.00")]})
        with self.assertRaises(BudgetCommandError):
            self.approve(submitted)
        with self.assertRaises(BudgetCommandError):
            self.on_version("REVIEW", submitted, {"review_fingerprint": "0" * 64}, actor=self.reviewer)
        returned = self.on_version("RETURN", submitted, {"reason": "Clarify quote"}, actor=self.reviewer)
        amended = self.on_version("EDIT", returned, {"lines": [self.direct_line("123.00")]})
        reviewed = self.submit_and_review(amended)
        approved = self.approve(reviewed)
        with self.assertRaises(BudgetCommandError):
            self.on_version("EDIT", approved, {"lines": [self.direct_line("500.00")]})
        self.assertEqual(approved["status"], "APPROVED")

    def test_clone_rechecks_a_retired_unit_without_touching_approved_content(self):
        draft = self.create_draft([self.resource_line([self.computed_estimate("1.0000", "7.0000")])])
        approved = self.approve(self.submit_and_review(draft))
        BudgetUnit.objects.filter(pk=self.hour).update(active=False)
        before = BudgetVersion.objects.filter(project=self.project).count()

        with self.assertRaises(BudgetCommandError) as rejected:
            self.create_draft(clone=approved)

        self.assertEqual(rejected.exception.code, "BUDGET_UNIT_NOT_AVAILABLE")
        self.assertEqual(BudgetVersion.objects.filter(project=self.project).count(), before)
        self.assertEqual(BudgetVersion.objects.get(pk=approved["id"]).fingerprint, approved["fingerprint"])
        self.assertEqual(BudgetResource.objects.get(line__version_id=approved["id"]).amount, Decimal("7.00"))

    def test_project_membership_and_explicit_permission_are_both_required(self):
        outsider = self.account(
            "other-project", ProjectAccess.Role.MANAGER, (BudgetPermission.PREPARE,),
            project=self.other_project,
        )
        superuser = self.account(
            "superuser", ProjectAccess.Role.MANAGER, (), is_staff=True, is_superuser=True,
        )
        for actor in (outsider, superuser):
            with self.subTest(actor=actor.username), self.assertRaises(BudgetCommandError) as rejected:
                self.command("CREATE", actor=actor)
            self.assertIn(rejected.exception.status, {403, 404})
        draft = self.create_draft()
        self.assert_invalid_edit(draft, self.direct_line("1.00", node=self.other_node))

    def test_matching_retry_returns_original_response_and_rechecks_access(self):
        draft = self.create_draft()
        retry_key = str(uuid4())
        payload = {"lines": [self.direct_line("100.00")]}
        first = self.on_version("EDIT", draft, payload, key=retry_key)
        self.assertEqual(self.on_version("EDIT", draft, payload, key=retry_key), first)
        with self.assertRaises(BudgetCommandError) as rejected:
            self.on_version("EDIT", draft, {"lines": [self.direct_line("101.00")]}, key=retry_key)
        self.assertEqual(rejected.exception.status, 409)

        ProjectAccess.objects.filter(user=self.maker, project=self.project).update(
            active=False, revoked_at=timezone.now(),
        )
        with self.assertRaises(BudgetCommandError) as denied:
            self.on_version("EDIT", draft, payload, key=retry_key)
        self.assertIn(denied.exception.status, {403, 404})

    def test_reviewer_revocation_blocks_new_acceptance_but_preserves_valid_history(self):
        reviewed = self.submit_and_review(self.create_draft([self.direct_line("100.00")]))
        self.reviewer.user_permissions.remove(self.permission(BudgetPermission.REVIEW))
        with self.assertRaises(BudgetCommandError) as denied:
            self.on_version(
                "REVIEW", reviewed, {"review_fingerprint": "0" * 64}, actor=self.reviewer,
            )
        self.assertIn(denied.exception.status, {403, 404})
        self.assertEqual(self.approve(reviewed)["status"], "APPROVED")

    def test_future_approval_blocks_second_future_until_explicit_cancellation(self):
        cairo = ZoneInfo("Africa/Cairo")
        tomorrow = datetime.now(cairo).date() + timedelta(days=1)
        first = self.approve(
            self.submit_and_review(self.create_draft([self.direct_line("100.00")])),
            effective_date=tomorrow,
        )
        next_review = self.submit_and_review(self.create_draft([self.direct_line("200.00")]))
        with self.assertRaises(BudgetCommandError):
            self.approve(next_review, effective_date=tomorrow + timedelta(days=1))
        self.assertEqual(
            self.on_version("CANCEL_FUTURE", first, {"reason": "Synthetic cancellation"},
                            actor=self.manager)["status"],
            "CANCELLED",
        )
        current = self.approve(next_review)
        self.assertEqual(current["status"], "APPROVED")
        self.assertEqual(str(BudgetScope.objects.get(project=self.project).original_version_id), str(first["id"]))
        page = budget_page(self.manager, self.project.pk)
        self.assertEqual(page["baseline"]["first_effective"], str(current["id"]))
        self.assertEqual(page["baseline"]["original"], str(first["id"]))

    def test_historic_cutoff_does_not_restore_access_to_currently_cancelled_version(self):
        tomorrow = datetime.now(ZoneInfo("Africa/Cairo")).date() + timedelta(days=1)
        scheduled = self.approve(
            self.submit_and_review(self.create_draft([self.direct_line("50.00")])),
            effective_date=tomorrow,
        )
        cutoff = timezone.now()
        scheduled_only = self.account(
            "scheduled-only", ProjectAccess.Role.VIEWER,
            (BudgetPermission.VIEW_SCHEDULED, BudgetPermission.VIEW_AUDIT),
        )
        shown = budget_page(scheduled_only, self.project.pk, scheduled["id"], at=cutoff)
        self.assertEqual(shown["version"]["temporal_status"], "SCHEDULED")
        self.assertTrue(budget_audit(scheduled_only, self.project.pk, scheduled["id"])["items"])
        self.on_version("CANCEL_FUTURE", scheduled, {"reason": "Cancelled quote"}, actor=self.manager)
        with self.assertRaises(Http404):
            budget_page(scheduled_only, self.project.pk, scheduled["id"], at=cutoff)
        with self.assertRaises(Http404):
            budget_audit(scheduled_only, self.project.pk, scheduled["id"])
        shown = budget_page(self.manager, self.project.pk, scheduled["id"], at=cutoff)
        self.assertEqual(shown["version"]["temporal_status"], "SCHEDULED")
        with self.assertRaises(ValidationError):
            budget_page(self.manager, self.project.pk, scheduled["id"], at=cutoff + timedelta(days=1))

    def test_unset_current_and_approved_zero_are_not_equivalent(self):
        self.assertIsNone(budget_page(self.manager, self.project.pk)["version"])
        approved = self.approve(self.submit_and_review(self.create_draft([self.direct_line("0.00")])))
        current = budget_page(self.manager, self.project.pk)
        self.assertEqual(current["version"]["id"], str(approved["id"]))
        self.assertEqual(current["totals"]["economic_budget_total"], Decimal("0.00"))

    def test_draft_reads_do_not_follow_approved_read_permission_or_project_alias(self):
        created = self.create_draft([self.direct_line("1.00")])
        approved_reader = self.account("approved-reader", ProjectAccess.Role.VIEWER,
                                       (BudgetPermission.VIEW_APPROVED,))
        for actor, project in ((approved_reader, self.project), (self.maker, self.other_project)):
            with self.subTest(actor=actor.username, project=project.code):
                with self.assertRaises((PermissionDenied, Http404)):
                    budget_page(actor, project.pk, created["id"])
        own = budget_page(self.maker, self.project.pk, created["id"])
        self.assertEqual(own["version"]["id"], str(created["id"]))
        self.assertEqual(own["totals"]["economic_budget_total"], Decimal("1.00"))

    def test_cloning_and_replaying_a_clone_require_current_source_visibility(self):
        approved = self.approve(self.submit_and_review(self.create_draft([self.direct_line("10.00")])))
        clone_command = {
            "cloned_from_version_id": str(approved["id"]),
            "reason": "Create a protected synthetic copy",
        }
        hidden_source_reader = self.account(
            "draft-only-editor", ProjectAccess.Role.OPERATOR,
            (BudgetPermission.PREPARE, BudgetPermission.VIEW_DRAFT),
        )
        with self.assertRaises(BudgetCommandError) as denied:
            self.command("CREATE", clone_command, actor=hidden_source_reader)
        self.assertIn(denied.exception.status, {403, 404})
        key = str(uuid4())
        created = self.command("CREATE", clone_command, key=key)
        self.assertEqual(created["status"], "DRAFT")
        self.maker.user_permissions.remove(self.permission(BudgetPermission.VIEW_APPROVED))
        with self.assertRaises(BudgetCommandError) as replay_denied:
            self.command("CREATE", clone_command, key=key)
        self.assertIn(replay_denied.exception.status, {403, 404})

    def test_hidden_basis_and_clone_reference_are_redacted_from_receipts_and_audit(self):
        existing_draft = self.create_draft()
        approved = self.approve(self.submit_and_review(self.create_draft([self.direct_line("10.00")])))
        approved_id = str(approved["id"])
        limited = self.account(
            "limited-audit", ProjectAccess.Role.OPERATOR,
            (BudgetPermission.PREPARE, BudgetPermission.VIEW_DRAFT, BudgetPermission.VIEW_AUDIT),
        )
        key = str(uuid4())
        receipt = self.command("CREATE", actor=limited, key=key)
        self.assertIsNone(receipt["based_on_effective_version_id"])
        self.assertEqual(self.command("CREATE", actor=limited, key=key), receipt)
        self.assertEqual(
            str(BudgetVersion.objects.get(pk=receipt["id"]).based_on_effective_version_id), approved_id,
        )

        cloned = self.create_draft(clone=approved)
        clone_event = budget_audit(self.manager, self.project.pk, cloned["id"])["items"][0]
        self.assertEqual(clone_event["details"]["cloned_from_version_id"], approved_id)
        limited_event = budget_audit(limited, self.project.pk, cloned["id"])["items"][0]
        self.assertNotIn("cloned_from_version_id", limited_event["details"])
        self.assertEqual(limited_event["operation"], "CREATE")

        rebased = self.on_version(
            "REBASE", existing_draft, {"expected_basis": approved_id, "reason": "Refresh synthetic basis"},
        )
        manager_events = budget_audit(self.manager, self.project.pk, rebased["id"])["items"]
        limited_events = budget_audit(limited, self.project.pk, rebased["id"])["items"]
        self.assertEqual(manager_events[-1]["details"]["expected_basis"], approved_id)
        self.assertNotIn("expected_basis", limited_events[-1]["details"])
        self.assertEqual(limited_events[-1]["operation"], "REBASE")

    def test_edit_after_competing_approval_requires_explicit_rebase(self):
        draft = self.create_draft([self.direct_line("30.00")])
        approved = self.approve(self.submit_and_review(
            self.create_draft([self.direct_line("15.00")]),
        ))
        with self.assertRaises(BudgetCommandError):
            self.on_version("SUBMIT", draft)
        rebased = self.on_version(
            "REBASE", draft, {"expected_basis": str(approved["id"]), "reason": "Observed new basis"},
        )
        self.assertGreater(rebased["revision"], draft["revision"])
        self.assertEqual(self.approve(self.submit_and_review(rebased))["status"], "APPROVED")

    def test_history_changes_at_exact_committed_effective_instant(self):
        first = self.approve(self.submit_and_review(self.create_draft([self.direct_line("10.00")])))
        second = self.approve(self.submit_and_review(
            self.create_draft([self.direct_line("20.00")], clone=first),
        ))
        first_approval = BudgetApproval.objects.get(version_id=first["id"])
        second_approval = BudgetApproval.objects.get(version_id=second["id"])
        self.assertEqual(first_approval.effective_at, first_approval.decision_at)
        self.assertEqual(second_approval.effective_at, second_approval.decision_at)
        cutoff = second_approval.effective_at
        before = budget_page(self.manager, self.project.pk, at=cutoff - timedelta(microseconds=1))
        at = budget_page(self.manager, self.project.pk, at=cutoff)
        self.assertEqual(before["version"]["id"], str(first["id"]))
        self.assertEqual(at["version"]["id"], str(second["id"]))
        self.assertEqual(at["baseline"]["original"], str(first["id"]))

    def test_comparison_keeps_historical_amounts_and_requires_access_to_both_sides(self):
        first = self.approve(self.submit_and_review(self.create_draft([self.direct_line("0.00")])))
        next_draft = self.create_draft([self.direct_line("30.00")], clone=first)
        second = self.approve(self.submit_and_review(next_draft))
        result = compare_budget_versions(self.manager, self.project.pk, first["id"], second["id"])
        self.assertEqual(result["left"]["id"], str(first["id"]))
        self.assertEqual(result["right"]["id"], str(second["id"]))
        self.assertEqual(result["totals"]["left"]["economic_budget_total"], Decimal("0.00"))
        self.assertEqual(result["totals"]["right"]["economic_budget_total"], Decimal("30.00"))
        outsider = self.account("read-other-project", ProjectAccess.Role.VIEWER,
                                (BudgetPermission.VIEW_APPROVED, BudgetPermission.COMPARE),
                                project=self.other_project)
        with self.assertRaises((PermissionDenied, Http404)):
            compare_budget_versions(outsider, self.project.pk, first["id"], second["id"])


    def test_unchanged_draft_clone_keeps_same_structural_reference_as_approved_source(self):
        approved = self.approve(self.submit_and_review(self.create_draft([self.direct_line("120.00")])))
        cloned = self.create_draft(clone=approved)
        comparison = compare_budget_versions(self.manager, self.project.pk, approved["id"], cloned["id"])
        self.assertEqual(comparison["total"], 1)
        self.assertEqual(comparison["items"][0]["difference"], Decimal("0.00"))
        self.assertFalse(comparison["items"][0]["structure_changed"])

    def test_later_pages_require_current_revisions_for_both_mutable_versions(self):
        left = self.create_draft([self.direct_line("10.00")])
        right = self.create_draft([self.direct_line("20.00", cost="EQP")])
        versions = (self.manager, self.project.pk, left["id"], right["id"])
        first = compare_budget_versions(*versions, page_size=1)
        self.assertEqual((first["total"], len(first["items"])), (2, 1))
        token = {"left_revision": first["left"]["revision"], "right_revision": first["right"]["revision"]}
        with self.assertRaises(BudgetReadConflict):
            compare_budget_versions(*versions, page=2, page_size=1)
        with self.assertRaises(BudgetReadConflict):
            compare_budget_versions(*versions, page=2, page_size=1, left_revision=token["left_revision"])
        second = compare_budget_versions(*versions, page=2, page_size=1, **token)
        self.assertEqual(len(second["items"]), 1)
        self.assertNotEqual(first["items"][0], second["items"][0])
        self.on_version("EDIT", right, {"lines": [self.direct_line("25.00", cost="EQP")]})
        with self.assertRaises(BudgetReadConflict):
            compare_budget_versions(*versions, page=2, page_size=1, **token)


class BudgetEconomicsTests(BudgetFixture, TestCase):
    def setUp(self):
        self.setup_budget_fixture()

    def test_original_limits_still_apply_before_final_net_is_stored(self):
        draft = self.create_draft()
        invalid_estimates = (
            self.computed_estimate("1.00001", "1.0000"),
            self.computed_estimate("1.0000", "0.00001"),
            self.computed_estimate("1000000.0001", "0.0000"),
            self.computed_estimate("0.0000", "1000000.0001"),
            self.computed_estimate("0.1000", "1.0000", unit=self.ea),
            self.computed_estimate("1000000.0000", "1000000.0000"),
            self.computed_estimate("NaN", "1.0000"),
            self.computed_estimate("0.0000", "-1.0000"),
        )
        for estimate in invalid_estimates:
            with self.subTest(estimate=estimate):
                self.assert_invalid_edit(draft, self.resource_line([estimate]))
        self.assert_invalid_edit(draft, self.direct_line("10000000.01"))
        self.assert_invalid_edit(draft, self.direct_line("0.001"))
        valid = self.on_version("EDIT", draft, {"lines": [self.direct_line("10000000.00")]})
        self.assertGreater(valid["revision"], draft["revision"])

    def test_counted_amount_cannot_disagree_with_source(self):
        draft = self.create_draft()
        for amount, claimed in (("290.00", "289.99"), ("0.00", "0.01")):
            with self.subTest(amount=amount):
                self.assert_invalid_edit(draft, self.direct_line(amount, expected_amount=claimed))
        good = self.on_version(
            "EDIT", draft,
            {"lines": [self.direct_line("290.00", expected_amount=format(Decimal("290.00"), ".2f"))]},
        )
        self.assertGreater(good["revision"], draft["revision"])

    @staticmethod
    def adjustment(amount, included_amount, name):
        return {
            "status": "KNOWN",
            "amount": amount,
            "included_amount": included_amount,
            "source_ref": f"QA-QUOTE-ADJ-{name}",
            "classification_ref": f"QA-REVIEW-{name}",
        }

    def test_partial_tax_recovery_yields_same_net_for_exclusive_and_inclusive_quote(self):
        first = self.direct_line(
            "1000.00", cost="MAT", mode="ADJUSTED_SOURCE",
            adjustments={
                "nonrecoverable_tax": self.adjustment("40.00", "0.00", "EXCL-TAX"),
            },
        )
        second = self.direct_line(
            "1140.00", cost="EQP", mode="ADJUSTED_SOURCE",
            adjustments={
                "recoverable_tax": self.adjustment("100.00", "100.00", "REC-TAX"),
                "nonrecoverable_tax": self.adjustment("40.00", "40.00", "INCL-TAX"),
            },
        )
        adjusted = self.resource_line([
            self.computed_estimate(
                "3.0000", "100.0000", mode="ADJUSTED_SOURCE",
                adjustments={"discount": self.adjustment("10.00", "0.00", "DISCOUNT")},
                expected_amount="290.00",
            ),
            self.computed_estimate("1.0000", "1.0050", expected_amount="1.01"),
        ])
        draft = self.create_draft([first, second, adjusted])
        page = budget_page(self.maker, self.project.pk, draft["id"])
        self.assertEqual(page["totals"]["economic_budget_total"], Decimal("2371.01"))

    def test_single_resource_shortcut_uses_the_same_rounding_and_is_atomic(self):
        draft = self.create_draft()
        estimates = self.resource_line([self.computed_estimate("1.0000", "1.0050")])
        resource = estimates.pop("resources")[0]
        shortcut = {
            **estimates, "description": resource["description"], "estimate": resource["estimate"],
        }
        saved = self.on_version("EDIT", draft, {"lines": [shortcut]})
        stored = BudgetResource.objects.get(line__version_id=draft["id"])
        self.assertEqual(stored.amount, Decimal("1.01"))
        self.assert_invalid_edit(saved, {
            **shortcut, "estimate": self.computed_estimate("0.5000", "1.0000", unit=self.ea),
        })
        self.assert_invalid_edit(saved, {
            **shortcut, "estimate": self.computed_estimate("1.00001", "1.0000"),
        })
        self.assertEqual(BudgetResource.objects.get(line__version_id=draft["id"]).pk, stored.pk)

    def test_deactivating_reference_preserves_approved_version_and_rejects_new_use(self):
        approved = self.approve(self.submit_and_review(self.create_draft([self.direct_line("20.00")])))
        before = budget_page(self.manager, self.project.pk, approved["id"])
        editor = self.account(
            "reference-editor", ProjectAccess.Role.OPERATOR, (BudgetPermission.MANAGE_COST_REFERENCE,),
        )
        element = CostElement.objects.get(code="LAB")
        execute_budget_reference_command(editor, "COST_ELEMENT", {
            "id": str(element.pk),
            "code": element.code,
            "meaning": element.meaning,
            "active": False,
            "reason": "Test reference retirement",
        })
        element.refresh_from_db()
        self.assertFalse(element.active)
        after = budget_page(self.manager, self.project.pk, approved["id"])
        self.assertEqual(after["items"], before["items"])
        self.assertEqual(after["totals"], before["totals"])
        draft = self.create_draft()
        self.assert_invalid_edit(draft, self.direct_line("10.00"))

    def test_approved_line_detail_returns_frozen_node_element_unit_and_party_references(self):
        owner = self.project.owner_party
        estimate = self.computed_estimate(
            "1.0000", "20.0000", dimensions={
                "ownership": {"status": "KNOWN", "party_id": str(owner.id), "evidence_ref": "QA-OWNERSHIP"},
            },
        )
        approved = self.approve(self.submit_and_review(self.create_draft([self.resource_line([estimate])])))
        line = BudgetLine.objects.get(version_id=approved["id"])
        node_name, owner_name = self.node.name, owner.name
        element = CostElement.objects.get(pk=line.cost_element_id)
        unit = BudgetUnit.objects.get(pk=self.hour)
        element_version, unit_version = element.reference_version, unit.reference_version

        WorkNode.objects.filter(pk=self.node.pk).update(name="Live synthetic node name")
        Party.objects.filter(pk=owner.pk).update(name="Live synthetic party name")
        editor = self.account(
            "snapshot-editor", ProjectAccess.Role.OPERATOR, (BudgetPermission.MANAGE_COST_REFERENCE,),
        )
        for kind, item in (("COST_ELEMENT", element), ("UNIT", unit)):
            execute_budget_reference_command(editor, kind, {
                "id": str(item.pk), "code": item.code, "meaning": item.meaning,
                "description": "Live synthetic reference description", "reason": "Check frozen history",
            })
        detail = budget_resources(self.manager, self.project.pk, approved["id"], line.id)
        self.assertEqual(detail["line"]["snapshot"]["nodes"][0]["name"], node_name)
        self.assertEqual(detail["line"]["snapshot"]["cost_element"]["reference_version"], element_version)
        self.assertEqual(detail["items"][0]["snapshot"]["units"][self.hour]["reference_version"], unit_version)
        self.assertEqual(detail["items"][0]["snapshot"]["parties"][str(owner.id)]["name"], owner_name)
        self.assertEqual(detail["items"][0]["amount"], Decimal("20.00"))

    def test_coverage_detail_preserves_supplier_unit_rule_and_its_evidence(self):
        bag = BudgetUnit.objects.get(code="BAG")
        company = Party.objects.get(identity_kind=Party.Kind.COMPANY)
        party_fact = {"status": "KNOWN", "party_id": str(company.pk), "evidence_ref": "QA-SUPPLIER-SPEC"}
        line = self.direct_line("150.00", cost="MAT")
        line["coverage"] = [{
            "component_key": "QA-BAG-SCOPE", "share_key": "COMPANY", "category": "MATERIAL",
            "contribution": "COMPANY_SEPARATE", "plan_ref": "QA-BAG-PLAN", "material_key": "QA-CEMENT",
            "unit_id": str(bag.pk), "quantity": "1.5000", "required_quantity": "1.5000",
            "resource_fractional": True, "unit_spec_ref": "QA-SUPPLIER-BAG-25KG",
            "dimensions": {"supply": party_fact, "ownership": party_fact},
        }]
        draft = self.create_draft([line])
        draft_line = budget_page(self.maker, self.project.pk, draft["id"])["items"][0]
        draft_coverage = budget_resources(self.maker, self.project.pk, draft["id"], draft_line["id"])["coverage"][0]
        self.assertIs(draft_coverage["resource_fractional"], True)
        self.assertEqual(draft_coverage["unit_spec_ref"], "QA-SUPPLIER-BAG-25KG")

        approved = self.approve(self.submit_and_review(draft))
        history = budget_resources(self.manager, self.project.pk, approved["id"], draft_line["id"])["coverage"][0]
        self.assertIs(history["resource_fractional"], True)
        self.assertEqual(history["unit_spec_ref"], "QA-SUPPLIER-BAG-25KG")
        self.assertIsNone(history["snapshot"]["units"][str(bag.pk)]["fractional"])

    def test_summary_keeps_distributed_shared_and_reserve_separate(self):
        draft = self.create_draft([
            self.direct_line("100000.00", cost="LAB"),
            self.direct_line("10000.00", cost="IND", bucket="SHARED"),
            self.direct_line("6000.00", cost="OTHER", bucket="CONTINGENCY"),
        ])
        approved = self.approve(self.submit_and_review(draft))
        page = budget_page(self.manager, self.project.pk, approved["id"])
        expected = {
            "distributed_total": Decimal("100000.00"),
            "shared_unallocated_total": Decimal("10000.00"),
            "contingency_total": Decimal("6000.00"),
            "economic_budget_total": Decimal("116000.00"),
            "base_cost_total": Decimal("110000.00"),
        }
        self.assertEqual({key: page["totals"][key] for key in expected}, expected)

    def test_transfer_from_shared_cost_preserves_total_and_approved_history(self):
        approved = self.approve(self.submit_and_review(self.create_draft([
            self.direct_line("100000.00", cost="LAB"),
            self.direct_line("10000.00", cost="IND", bucket="SHARED"),
            self.direct_line("6000.00", cost="OTHER", bucket="CONTINGENCY"),
        ])))
        clone = self.create_draft(clone=approved)
        ids = {
            line.bucket_kind: str(line.id) for line in BudgetLine.objects.filter(version_id=clone["id"])
        }
        transfer = {
            "source_line_id": ids["SHARED"],
            "destination_line_ids": [ids["DISTRIBUTED"]],
            "reason": "Allocate synthetic estimated overhead",
            "lines": [
                {**self.direct_line("104000.00", cost="LAB"), "id": ids["DISTRIBUTED"]},
                {**self.direct_line("6000.00", cost="IND", bucket="SHARED"), "id": ids["SHARED"]},
                {**self.direct_line("6000.00", cost="OTHER", bucket="CONTINGENCY"), "id": ids["CONTINGENCY"]},
            ],
        }
        unbalanced = {**transfer, "lines": [
            {**self.direct_line("104000.01", cost="LAB"), "id": ids["DISTRIBUTED"]},
            *transfer["lines"][1:],
        ]}
        with self.assertRaises(BudgetCommandError):
            self.on_version("TRANSFER", clone, unbalanced)
        moved = self.on_version("TRANSFER", clone, transfer)
        result = self.approve(self.submit_and_review(moved))
        old = budget_page(self.manager, self.project.pk, approved["id"])["totals"]
        new = budget_page(self.manager, self.project.pk, result["id"])["totals"]
        self.assertEqual(old["distributed_total"], Decimal("100000.00"))
        self.assertEqual(new["distributed_total"], Decimal("104000.00"))
        self.assertEqual(new["shared_unallocated_total"], Decimal("6000.00"))
        for total in ("economic_budget_total", "base_cost_total", "contingency_total"):
            self.assertEqual(old[total], new[total])

    def test_valid_constituent_lines_cannot_push_edition_past_its_own_limit(self):
        nodes = WorkNode.objects.bulk_create([
            WorkNode(project=self.project, parent=self.node.parent, parent_type=WorkNode.NodeType.SCOPE,
                     node_type=WorkNode.NodeType.ITEM, code=f"LIMIT-{i}", name=f"Limit fixture {i}")
            for i in range(11)
        ])
        max_lines = [
            self.resource_line([self.direct_estimate("10000000.00") for _ in range(5)], node=node)
            for node in nodes[:10]
        ]
        at_limit = self.create_draft(max_lines)
        self.assertEqual(
            budget_page(self.maker, self.project.pk, at_limit["id"])["totals"]["economic_budget_total"],
            Decimal("500000000.00"),
        )
        with self.assertRaises(BudgetCommandError) as denied:
            self.on_version("EDIT", at_limit, {"line": self.direct_line("0.01", node=nodes[-1])})
        self.assertEqual(denied.exception.code, "BUDGET_VERSION_LIMIT")
        snapshot = budget_page(self.maker, self.project.pk, at_limit["id"])
        self.assertEqual((snapshot["total"], snapshot["version"]["revision"]), (10, at_limit["revision"]))

    def test_same_accessory_cannot_be_settled_and_counted_as_independent_logistics(self):
        shipment = self.adjustment("30.00", "0.00", "FREIGHT")
        materials = self.direct_line("1000.00", cost="MAT", mode="ADJUSTED_SOURCE",
                                     adjustments={"accessories": shipment})
        duplicate = self.direct_line("30.00", cost="LOG", reference=shipment["source_ref"])
        draft = self.create_draft([materials, duplicate])
        with self.assertRaises(BudgetCommandError) as denied:
            self.on_version("SUBMIT", draft)
        self.assertEqual(denied.exception.code, "BUDGET_ACCESSORY_COUNTED_TWICE")
        revised = self.on_version("EDIT", draft, {"lines": [materials]})
        approved = self.approve(self.submit_and_review(revised))
        page = budget_page(self.manager, self.project.pk, approved["id"])
        self.assertEqual(page["totals"]["economic_budget_total"], Decimal("1030.00"))

    def test_same_accessory_cannot_be_counted_in_two_resources_of_one_logistics_line(self):
        shipment = self.adjustment("30.00", "0.00", "LOG-FREIGHT")
        adjusted = self.direct_estimate("100.00", mode="ADJUSTED_SOURCE", adjustments={"accessories": shipment})
        duplicate = self.direct_estimate("30.00", reference=shipment["source_ref"])
        line = self.resource_line([adjusted, duplicate], cost="LOG")
        line["component_key"] = "QA-SHIPPING-LINE"
        draft = self.create_draft([line])
        with self.assertRaises(BudgetCommandError) as denied:
            self.on_version("SUBMIT", draft)
        self.assertEqual(denied.exception.code, "BUDGET_ACCESSORY_COUNTED_TWICE")

        valid = self.resource_line([adjusted, self.direct_estimate("10.00", reference="QA-OTHER-LEG")], cost="LOG")
        valid["component_key"] = line["component_key"]
        revised = self.on_version("EDIT", draft, {"lines": [valid]})
        approved = self.approve(self.submit_and_review(revised))
        totals = budget_page(self.manager, self.project.pk, approved["id"])["totals"]
        self.assertEqual(totals["economic_budget_total"], Decimal("140.00"))

    def test_same_cost_element_cannot_overlap_an_ancestor_but_distinct_elements_roll_up(self):
        child = WorkNode.objects.create(
            project=self.project, parent=self.node, parent_type=WorkNode.NodeType.ITEM,
            node_type=WorkNode.NodeType.ACTIVITY_1, code="OVERLAP-CHILD", name="Synthetic activity",
        )
        parent_cost = self.direct_line("70.00", cost="LAB")
        draft = self.create_draft([parent_cost, self.resource_line([self.direct_estimate("30.00")], node=child)])
        with self.assertRaises(BudgetCommandError) as denied:
            self.on_version("SUBMIT", draft)
        self.assertEqual(denied.exception.code, "BUDGET_HIERARCHY_OVERLAP")
        revised = self.on_version("EDIT", draft, {"lines": [
            parent_cost, self.resource_line([self.direct_estimate("30.00")], cost="EQP", node=child),
        ]})
        approved = self.approve(self.submit_and_review(revised))
        comparison = compare_budget_versions(self.manager, self.project.pk, approved["id"], approved["id"],
                                             group_by="ITEM")
        self.assertEqual(comparison["total"], 2)
        self.assertEqual({row["work_node_id"] for row in comparison["items"]}, {str(self.node.pk)})
        self.assertEqual(comparison["totals"]["left"]["economic_budget_total"], Decimal("100.00"))

    def test_contingency_and_line_bounds_are_independent_of_resource_bounds(self):
        draft = self.create_draft()
        exceeds_line = self.resource_line(
            [self.direct_estimate("10000000.00") for _ in range(5)] +
            [self.direct_estimate("0.01")],
        )
        self.assert_invalid_edit(draft, exceeds_line)

    def test_mixed_contractor_company_and_owner_cover_the_same_material_scope_once(self):
        company = Party.objects.get(identity_kind=Party.Kind.COMPANY)
        owner = self.project.owner_party
        contractor = self.other_project.owner_party
        parties = [contractor, company, owner]
        self.assertEqual(len({party.pk for party in parties}), 3)

        def share(key, contribution, quantity, party, resource_id=None):
            data = {
                "component_key": "QA-MATERIAL-PLAN",
                "share_key": key,
                "category": "MATERIAL",
                "contribution": contribution,
                "plan_ref": "QA-PLAN-LINE-1",
                "material_key": "QA-DEMOMAT",
                "unit_id": self.ea,
                "required_quantity": "100.0000",
                "quantity": quantity,
                "dimensions": {
                    "supply": {"status": "KNOWN", "party_id": str(party.pk), "evidence_ref": f"QA-{key}-SUPPLY"},
                    "ownership": {"status": "KNOWN", "party_id": str(party.pk),
                                  "evidence_ref": f"QA-{key}-OWNERSHIP"},
                },
            }
            if resource_id:
                data["resource_id"] = resource_id
            return data

        subcontract = self.direct_line("19500.00", cost="SUB")
        subcontract["coverage"] = [share("INSTALLER", "CONTRACTOR_INCLUDED", "40.0000", contractor)]
        material = self.resource_line(
            [self.computed_estimate("30.0000", "180.0000", unit=self.ea) for _ in (company, owner)],
            cost="MAT",
        )
        ids = [str(uuid4()), str(uuid4())]
        for resource, resource_id in zip(material["resources"], ids, strict=True):
            resource["id"] = resource_id
        material["coverage"] = [
            share("COMPANY", "COMPANY_SEPARATE", "30.0000", company, ids[0]),
            share("OWNER", "OWNER_SEPARATE", "30.0000", owner, ids[1]),
        ]
        direct_costs = [
            self.direct_line("2100.00", cost="EQP"),
            self.direct_line("2400.00", cost="LAB"),
            self.direct_line("1000.00", cost="LOG"),
        ]
        draft = self.create_draft()
        good_lines = [subcontract, material, *direct_costs]
        for invalid_share in (
            {**material["coverage"][1], "share_key": "COMPANY"},
            {**material["coverage"][1], "quantity": "31.0000"},
            {**material["coverage"][1], "unit_id": self.hour},
        ):
            with self.subTest(share=invalid_share):
                try:
                    draft = self.on_version(
                        "EDIT", draft,
                        {"lines": [
                            subcontract,
                            {**material, "coverage": [material["coverage"][0], invalid_share]},
                            *direct_costs,
                        ]},
                    )
                except BudgetCommandError as rejected:
                    self.assertIn(rejected.status, {400, 409, 422})
                else:
                    with self.assertRaises(BudgetCommandError):
                        self.on_version("SUBMIT", draft)
        amended = self.on_version("EDIT", draft, {"lines": good_lines})
        approved = self.approve(self.submit_and_review(amended))
        page = budget_page(self.manager, self.project.pk, approved["id"])
        self.assertEqual(page["totals"]["economic_budget_total"], Decimal("35800.00"))

        copied = self.create_draft(clone=approved)
        copied_shares = list(BudgetCoverage.objects.filter(
            line__version_id=copied["id"], resource__isnull=False,
        ).order_by("share_key"))
        self.assertEqual([share.share_key for share in copied_shares], ["COMPANY", "OWNER"])
        self.assertTrue({str(share.resource_id) for share in copied_shares}.isdisjoint(ids))
        self.assertTrue(all(share.resource.line_id == share.line_id for share in copied_shares))
        self.assertEqual([share.quantity for share in copied_shares], [Decimal("30.0000")] * 2)
        accepted_copy = self.approve(self.submit_and_review(copied))
        result = budget_page(self.manager, self.project.pk, accepted_copy["id"])
        self.assertEqual(result["totals"]["economic_budget_total"], Decimal("35800.00"))



@override_settings(
    ERP_INTERNAL_HOSTS=("staff.test",),
    ERP_OWNER_HOSTS=("owner.test",),
    ALLOWED_HOSTS=["staff.test", "owner.test"],
)
class BudgetInternalHTTPTests(BudgetFixture, TestCase):
    def setUp(self):
        self.setup_budget_fixture()
        self.client = Client(HTTP_HOST="staff.test")
        self.base = f"/api/v1/budgets/{self.project.pk}/"

    def test_edit_requires_matching_coverage_resource_and_position(self):
        self.client.force_login(self.maker)
        line = self.resource_line([self.direct_estimate("10.00"), self.direct_estimate("20.00")], cost="MAT")
        line["id"] = str(uuid4())
        first, second = (str(uuid4()), str(uuid4()))
        line["resources"][0]["id"] = first
        line["resources"][1]["id"] = second
        share = {
            "component_key": "QA-MATERIAL", "share_key": "COMPANY", "plan_ref": "QA-PLAN",
            "category": "MATERIAL", "material_key": "QA-CEMENT", "contribution": "COMPANY_SEPARATE",
            "quantity": "1.0000", "required_quantity": "1.0000", "unit_id": self.ea,
        }
        line["coverage"] = [dict(share, resource_id=first, resource_position=1)]
        draft = self.create_draft([line])
        key = str(uuid4())

        def snapshot():
            return [list(model.objects.order_by("pk").values()) for model in (
                BudgetVersion, BudgetLine, BudgetResource, BudgetCoverage, BudgetAuditEvent, BudgetRequest,
            )]

        def edit(**reference):
            data = {
                "version_id": draft["id"], "expected_revision": draft["revision"],
                "line": dict(line, coverage=[dict(share, **reference)]),
            }
            return self.client.post(
                self.base + "commands/", {"operation": "EDIT", "data": data},
                content_type="application/json", HTTP_IDEMPOTENCY_KEY=key,
            )

        before = snapshot()
        for reference in (
            {"resource_position": 3},
            {"resource_position": 1, "resource_id": str(uuid4())},
            {"resource_position": 1, "resource_id": second},
        ):
            with self.subTest(reference=reference):
                response = edit(**reference)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["code"], "validation_error")
                self.assertEqual(response.json()["field_errors"], {
                    "coverage": ["مرجع المورد لا يطابق السطر أو موضع المورد المحدد."],
                })
                self.assertEqual(snapshot(), before)

        valid = dict(resource_position=2, resource_id=second)
        saved = edit(**valid)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["revision"], draft["revision"] + 1)
        self.assertEqual(str(BudgetCoverage.objects.get(line_id=line["id"]).resource_id), second)
        self.assertEqual(BudgetAuditEvent.objects.count(), len(before[-2]) + 1)
        self.assertEqual(BudgetRequest.objects.count(), len(before[-1]) + 1)
        after = snapshot()
        self.assertEqual(edit(**valid).json(), saved.json())
        self.assertEqual(snapshot(), after)

    def test_internal_entry_authentication_and_owner_host_hiding(self):
        self.assertEqual(self.client.get(self.base).status_code, 401)
        self.client.force_login(self.manager)
        allowed = self.client.get(self.base)
        self.assertEqual(allowed.status_code, 200)
        self.assertIsNone(allowed.json()["version"])
        denied = self.client.get(self.base, HTTP_HOST="owner.test")
        self.assertEqual(denied.status_code, 404)
        self.assertNotIn("version", denied.json() if denied.headers.get("Content-Type") == "application/json" else {})

    def test_internal_command_has_same_project_authorization_and_replay(self):
        self.client.force_login(self.maker)
        key = str(uuid4())
        path = self.base + "commands/"
        body = {"operation": "CREATE", "data": {}}
        first = self.client.post(path, data=body, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)
        replay = self.client.post(path, data=body, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual((first.status_code, replay.status_code), (200, 200))
        self.assertEqual(replay.json(), first.json())
        self.assertEqual(self.client.post(
            f"/api/v1/budgets/{self.other_project.pk}/commands/",
            data=body, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key,
        ).status_code, 403)

    def test_budget_routes_use_internal_openapi_and_are_hidden_on_owner_host(self):
        schema_path = "/api/v1/budgets/openapi.json"
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(schema_path).status_code, 403)
        self.manager.user_permissions.add(Permission.objects.get(
            content_type__app_label="access_control", codename="view_internal_api_docs",
        ))
        schema = self.client.get(schema_path)
        self.assertEqual(schema.status_code, 200)
        self.assertEqual(schema.headers["Cache-Control"], "private, no-store")
        routes = schema.json()["paths"]
        prefix = "/api/v1/budgets/{project_id}/"
        for route, verb in (
            (prefix, "get"),
            (prefix + "commands/", "post"),
            (prefix + "compare/", "get"),
            (prefix + "versions/{version_id}/lines/{line_id}/", "get"),
            (prefix + "audit/{version_id}/", "get"),
        ):
            self.assertTrue(routes[route][verb]["security"], route)
        owner = {"HTTP_HOST": "owner.test", "HTTP_X_FORWARDED_HOST": "staff.test"}
        self.assertEqual(self.client.get(schema_path, **owner).status_code, 404)
        self.assertEqual(self.client.get(self.base, **owner).status_code, 404)
        self.assertEqual(self.client.post(
            self.base + "commands/", {"operation": "CREATE", "data": {}},
            content_type="application/json", HTTP_IDEMPOTENCY_KEY=str(uuid4()), **owner,
        ).status_code, 404)

    def test_staff_session_does_not_bypass_csrf_protection(self):
        client = Client(enforce_csrf_checks=True, HTTP_HOST="staff.test")
        client.force_login(self.maker)
        response = client.post(
            self.base + "commands/",
            data={"operation": "CREATE", "data": {}},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        self.assertEqual(response.status_code, 403)
