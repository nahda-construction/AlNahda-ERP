"""Acceptance of the independently runnable, synthetic accounting draft slice."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from queue import Queue
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import ProtectedError
from django.http import Http404
from django.test import Client, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from psycopg import sql
from psycopg.types.json import Jsonb

from apps.access_control.models import ProjectAccess
from apps.access_control.policies import Action, EMPLOYEE_GROUP, can_access_accounting_scope
from apps.access_control.services import revoke_project_access
from apps.accounting import models, services
from apps.projects.models import Party, Project, WorkNode


DAY = date(2026, 12, 2)
TEST_REFUSALS = (ValidationError, PermissionDenied, Http404)


class AccountingDraftAcceptanceTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]

    def setUp(self):
        self.assertEqual(connection.pg_version // 10000, 18)
        self.company = Party.objects.get(code="DEMO-COMPANY")
        self.project = Project.objects.get(code="DEMO-A")
        self.other_project = Project.objects.get(code="DEMO-B")
        self.vendor = Party.objects.create(code="S-X", name="Synthetic supplier", identity_kind="EXTERNAL")
        models.SupplierEnrollment.objects.create(company=self.company, party=self.vendor)
        self.preparer = self.employee("acc-preparer", "OPERATOR", "acc_prepare")
        self.approver = self.employee("acc-approver", "MANAGER", "acc_review")
        self.publisher = self.employee("acc-publisher", "MANAGER", "acc_post")
        self.outside = self.employee("acc-outsider", "OPERATOR", "acc_prepare", project=self.other_project)
        self.direct = self.account("T-510", "Direct service", "EXPENSE", "DEBIT")
        self.control = self.account("T-210", "Supplier control", "LIABILITY", "CREDIT", control_kind="SUPPLIER")
        self.center = self.center_for("P-A", "PROJECT", self.project)
        self.other_center = self.center_for("P-B", "PROJECT", self.other_project)
        self.node = WorkNode.objects.create(
            project=self.project,
            parent=WorkNode.objects.get(project=self.project, code="A-SCOPE"),
            parent_type="SCOPE", node_type="ITEM", code="ACC-LEAF", name="Synthetic execution item",
        )
        self.window = models.AnalysisWindow.objects.create(
            company=self.company, starts_on=DAY, ends_on=date(2026, 12, 3),
        )

    def employee(self, name, role, *codenames, project=None):
        user = get_user_model().objects.create_user(username=name)
        employee_group, _ = Group.objects.get_or_create(name=EMPLOYEE_GROUP)
        user.groups.add(employee_group)
        user.user_permissions.add(*(self.permission(codename) for codename in ("acc_view", *codenames)))
        ProjectAccess.objects.create(
            user=user, project=project or self.project, role=role,
            granted_by=user, granted_at=timezone.now(),
        )
        return user

    @staticmethod
    def permission(codename):
        content_type = ContentType.objects.get_for_model(ProjectAccess)
        # TransactionTestCase flushes permission rows inserted by data migrations.
        return Permission.objects.get_or_create(
            content_type=content_type, codename=codename, defaults={"name": codename},
        )[0]

    def account(self, code, name, kind, nature, *, parent=None, posting=True, control_kind="", active=True):
        return models.Account.objects.create(
            company=self.company, code=code, name=name, parent=parent, kind=kind,
            nature=nature, posting=posting, control_kind=control_kind, active=active,
        )

    def center_for(self, code, kind, project=None):
        return models.CostCenter.objects.create(
            company=self.company, code=code, name=code, kind=kind, project=project,
        )

    def lines(self, amount="1000.00"):
        return [
            {
                "account_id": str(self.direct.pk), "amount": amount, "side": "DEBIT",
                "project_id": str(self.project.pk), "center_id": str(self.center.pk),
                "work_node_id": str(self.node.pk), "cost_element": "SERVICE",
            },
            {
                "account_id": str(self.control.pk), "amount": amount, "side": "CREDIT",
                "project_id": str(self.project.pk), "vendor_id": str(self.vendor.pk),
                "payable_reference": "SYNTHETIC-CONTROL-01",
            },
        ]

    def parameters(self, **changes):
        return {
            "company_id": self.company.pk,
            "project_id": self.project.pk,
            "voucher_reference": f"ACC-SYNTHETIC-{uuid4().hex}",
            "document_date": DAY,
            "entry_date": DAY,
            "service_date": DAY,
            "accepted_on": DAY,
            "evidence_reference": "ACCEPTED-SYNTHETIC-SERVICE",
            "recognition_reason": "Recognized on service acceptance in the synthetic example",
            "rule_version": "S2-ACC-01",
            "supplier_id": self.vendor.pk,
            "payable_reference": "SYNTHETIC-CONTROL-01",
            "lines": self.lines(),
        } | changes

    def prepare(self, *, actor=None, **changes):
        return services.prepare(actor or self.preparer, **self.parameters(**changes))

    def submit(self, draft, *, actor=None):
        return services.submit(actor or self.preparer, draft.pk, expected_revision=draft.revision)

    def review(self, draft, *, actor=None, approve=True, reason=""):
        return services.review(
            actor or self.approver, draft.pk, expected_revision=draft.revision, approve=approve, reason=reason,
        )

    def assert_no_draft(self, **changes):
        before = models.JournalDraft.objects.count()
        with self.assertRaises(TEST_REFUSALS):
            with transaction.atomic():
                draft = self.prepare(**changes)
                self.submit(draft)
                self.fail("Input reached review despite invalid draft data.")
        self.assertEqual(models.JournalDraft.objects.count(), before)

    def test_ver01_chart_hierarchy_blocks_cycles_duplicate_codes_and_false_company(self):
        grouping = self.account("T-500", "Cost group", "EXPENSE", "DEBIT", posting=False)
        child = self.account("T-511", "Cost detail", "EXPENSE", "DEBIT", parent=grouping)
        for parent in (child, grouping):
            with self.subTest(parent=parent.code):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    models.Account.objects.filter(pk=grouping.pk).update(parent=parent)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.account("T-500", "Duplicate", "EXPENSE", "DEBIT", posting=False)
        with self.assertRaises(IntegrityError), transaction.atomic():
            models.Account.objects.create(
                company=self.vendor, code="T-NOT-COMPANY", name="Invalid owner",
                kind="EXPENSE", nature="DEBIT",
            )

    def test_ver01_blocks_aggregating_and_disabled_accounts_and_keeps_historical_name(self):
        grouped = self.account("T-500", "Cost group", "EXPENSE", "DEBIT", posting=False)
        lines = self.lines()
        lines[0]["account_id"] = str(grouped.pk)
        self.assert_no_draft(lines=lines)
        for field in ("active", "posting"):
            with self.subTest(account_flag=field):
                models.Account.objects.filter(pk=self.direct.pk).update(**{field: False})
                self.assert_no_draft()
                models.Account.objects.filter(pk=self.direct.pk).update(**{field: True})
        draft = self.submit(self.prepare())
        reviewed = self.review(draft)
        self.assertEqual(reviewed.status, "APPROVED")
        models.Account.objects.filter(pk=self.direct.pk).update(name="Current account title")
        historical = models.JournalLine.objects.get(revision__journal=draft, position=1)
        self.assertEqual((historical.account_code, historical.account_name), ("T-510", "Direct service"))
        with self.assertRaises(ProtectedError):
            self.direct.delete()

    def test_ver02_dimensions_reject_missing_wrong_project_mislabeled_vendor_and_counterpart_dimensions(self):
        wrong_node = WorkNode.objects.get(project=self.other_project, code="B-ITEM")
        wrong_vendor = Party.objects.create(code="S-Y", name="Other synthetic supplier", identity_kind="EXTERNAL")
        models.SupplierEnrollment.objects.create(company=self.company, party=wrong_vendor)
        changes = [
            (0, {"cost_element": ""}),
            (0, {"center_id": str(self.other_center.pk)}),
            (0, {"work_node_id": str(wrong_node.pk)}),
            (0, {"vendor_id": str(self.vendor.pk)}),
            (1, {"vendor_id": str(self.company.pk)}),
            (1, {"vendor_id": str(wrong_vendor.pk)}),
            (1, {"payable_reference": ""}),
            (1, {"center_id": str(self.center.pk), "work_node_id": str(self.node.pk)}),
            (1, {"project_id": str(self.other_project.pk)}),
        ]
        for index, overrides in changes:
            with self.subTest(index=index, overrides=overrides):
                lines = self.lines()
                lines[index].update(overrides)
                self.assert_no_draft(lines=lines)

    def test_ver02_project_read_and_other_project_write_are_denied(self):
        draft = self.prepare()
        self.assertEqual(services.journal_for(self.preparer, draft.pk).pk, draft.pk)
        self.assertFalse(services.journals_for(self.outside).filter(pk=draft.pk).exists())
        with self.assertRaises(TEST_REFUSALS):
            services.journal_for(self.outside, draft.pk)
        with self.assertRaises(TEST_REFUSALS):
            services.prepare(self.outside, **self.parameters())

    def test_ver02_internal_arabic_view_respects_csrf_project_scope_and_no_unauthorized_publication(self):
        operator = Client(enforce_csrf_checks=True)
        operator.force_login(self.preparer)
        create = reverse("accounting:new")
        self.assertContains(operator.get(create, HTTP_HOST="localhost"), "رقم السند الاصطناعي")
        csrf = operator.cookies["csrftoken"].value
        values = self.parameters()
        arguments = {
            key: values[key].isoformat() if type(values[key]) is date else str(values[key])
            for key in (
                "voucher_reference", "document_date", "entry_date", "service_date", "accepted_on",
                "evidence_reference", "recognition_reason", "rule_version", "payable_reference",
            )
        }
        arguments.update(project=str(self.project.pk), supplier=str(self.vendor.pk))
        line_fields = {
            f"lines-{index}-{key.removesuffix('_id')}": value
            for index, line in enumerate(self.lines()) for key, value in line.items()
        }
        line_fields.update({"lines-TOTAL_FORMS": "2", "lines-INITIAL_FORMS": "0",
                            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000"})
        arguments["line_data"] = json.dumps(line_fields)
        created = operator.post(create, arguments, HTTP_HOST="localhost", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(created.status_code, 302)
        draft = models.JournalDraft.objects.get(voucher_reference=values["voucher_reference"])
        details = reverse("accounting:detail", args=[draft.pk])
        action = reverse("accounting:action", args=[draft.pk])
        self.assertEqual(created.url, details)
        rendered = operator.get(details, HTTP_HOST="localhost")
        self.assertContains(rendered, 'lang="ar" dir="rtl"')
        self.assertContains(rendered, "Direct service")
        self.assertContains(rendered, self.center.code)
        self.assertEqual(operator.get(details, HTTP_HOST="owner.localhost").status_code, 404)
        data = {"operation": "SUBMIT", "expected_revision": draft.revision}
        self.assertEqual(operator.post(action, data, HTTP_HOST="localhost").status_code, 403)
        csrf = operator.cookies["csrftoken"].value
        self.assertEqual(
            operator.post(action, data, HTTP_HOST="localhost", HTTP_X_CSRFTOKEN=csrf).status_code, 302,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.status, "SUBMITTED")

        outsider = Client()
        outsider.force_login(self.outside)
        self.assertIn(outsider.get(details, HTTP_HOST="localhost").status_code, (403, 404))
        approver = Client(enforce_csrf_checks=True)
        approver.force_login(self.approver)
        self.assertContains(approver.get(details, HTTP_HOST="localhost"), "اعتماد المراجعة")
        csrf = approver.cookies["csrftoken"].value
        self.assertEqual(
            approver.post(action, data | {"operation": "APPROVE"},
                          HTTP_HOST="localhost", HTTP_X_CSRFTOKEN=csrf).status_code, 302,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.status, "APPROVED")
        denied = approver.post(
            action, data | {"operation": "POST", "request_key": str(uuid4())},
            HTTP_HOST="localhost", HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertIn(denied.status_code, (403, 404))
        draft.refresh_from_db()
        self.assertEqual(draft.status, "APPROVED")
        self.assertFalse(models.LedgerPosting.objects.filter(journal=draft).exists())

    def test_ver02_company_wide_shared_center_is_explicit_and_no_project_is_inherited(self):
        shared = self.center_for("COMMON", "SHARED")
        administrative = self.center_for("OFFICE", "DEPARTMENT")
        for center, code in ((shared, "T-530"), (administrative, "T-520")):
            account = self.account(code, code, "EXPENSE", "DEBIT")
            lines = [
                {
                    "account_id": str(account.pk), "amount": "125.00", "side": "DEBIT",
                    "center_id": str(center.pk),
                },
                {key: value for key, value in self.lines("125.00")[1].items() if key != "project_id"},
            ]
            with self.subTest(center=center.kind):
                with self.assertRaises(TEST_REFUSALS):
                    self.prepare(project_id=None, lines=lines)
                permission = self.permission("acc_company")
                self.preparer.user_permissions.add(permission)
                try:
                    draft = self.submit(self.prepare(project_id=None, lines=lines))
                    self.assertIsNone(draft.project_id)
                    entries = list(models.JournalLine.objects.filter(revision__journal=draft).order_by("position"))
                    self.assertEqual([entry.center_id for entry in entries], [center.pk, None])
                    self.assertEqual([entry.project_id for entry in entries], [None, None])
                    self.assertEqual([entry.work_node_id for entry in entries], [None, None])
                    self.assertEqual([entry.amount for entry in entries], [Decimal("125.00")] * 2)
                    self.assertFalse(services.journals_for(self.outside).filter(pk=draft.pk).exists())
                finally:
                    self.preparer.user_permissions.remove(permission)

    def test_ver03_withdrawal_and_rejection_preserve_audit_on_each_fixed_revision(self):
        voucher = "ACC-AUDIT-SYNTHETIC"
        submitted = self.submit(self.prepare(voucher_reference=voucher))
        rejected = self.review(submitted, approve=False, reason="Synthetic missing support")
        self.assertEqual(rejected.status, "REJECTED")
        current = self.prepare(
            voucher_reference=voucher, draft_id=submitted.pk, expected_revision=rejected.revision,
            lines=self.lines("1000.01"),
        )
        submitted_again = self.submit(current)
        withdrawn = services.withdraw(
            self.preparer, submitted_again.pk, expected_revision=submitted_again.revision,
            reason="Synthetic corrected support needed",
        )
        self.assertEqual(withdrawn.status, "WITHDRAWN")
        audit = list(models.JournalAudit.objects.filter(journal=submitted)
                     .order_by("occurred_at", "id").values_list("event", "reason"))
        self.assertIn(("REJECTED", "Synthetic missing support"), audit)
        self.assertIn(("WITHDRAWN", "Synthetic corrected support needed"), audit)
        self.assertEqual(models.JournalRevision.objects.filter(journal=submitted).count(), 2)

    def test_ver03_separation_and_review_only_for_unchanged_revision(self):
        voucher = "ACC-ROLE-SYNTHETIC"
        created = self.prepare(voucher_reference=voucher)
        saved = self.prepare(
            voucher_reference=voucher, draft_id=created.pk, expected_revision=created.revision,
            lines=self.lines("1000.01"),
        )
        self.assertGreater(saved.revision, created.revision)
        submitted = self.submit(saved)
        with self.assertRaises(TEST_REFUSALS):
            self.review(submitted, actor=self.publisher)
        with self.assertRaises(TEST_REFUSALS):
            services.review(self.approver, created.pk, expected_revision=created.revision, approve=True)
        with self.assertRaises(TEST_REFUSALS):
            self.prepare(
                voucher_reference=voucher, draft_id=created.pk, expected_revision=saved.revision,
                lines=self.lines("1000.02"),
            )
        reviewed = self.review(submitted)
        self.assertEqual(reviewed.status, "APPROVED")
        self.assertEqual(reviewed.approved_by_id, self.approver.pk)
        frozen = models.JournalRevision.objects.get(journal=created, number=reviewed.revision)
        self.assertEqual(len(frozen.fingerprint), 64)
        self.assertEqual(reviewed.approved_fingerprint, frozen.fingerprint)
        self.assertEqual(
            list(models.JournalLine.objects.filter(revision=frozen).order_by("position").values_list("amount", flat=True)),
            [Decimal("1000.01"), Decimal("1000.01")],
        )

    def post(self, draft, *, actor=None, key=None, expected_revision=None):
        return services.post(
            actor or self.publisher, draft.pk, request_key=key or uuid4(),
            expected_revision=draft.revision if expected_revision is None else expected_revision,
        )

    def ledger_shape(self):
        return tuple(model.objects.count() for model in (
            models.LedgerPosting, models.LedgerLine, models.SupplierMovement, models.PostingReceipt,
        ))

    def test_db04_two_person_combined_requires_dual_permission_and_posts_as_one_unit(self):
        manager = self.employee("acc-dual-manager", "MANAGER", "acc_review", "acc_post")
        self.preparer.user_permissions.add(self.permission("acc_review"), self.permission("acc_post"))
        ProjectAccess.objects.create(
            user=self.preparer, project=self.project, role="MANAGER",
            granted_by=self.preparer, granted_at=timezone.now(),
        )
        target = self.submit(self.prepare())
        initial_audit = set(target.audit_events.values_list("pk", flat=True))
        for actor, can_review, can_post in (
            (self.approver, True, False), (self.publisher, False, True), (self.preparer, True, True),
        ):
            with self.subTest(actor=actor.username):
                self.assertEqual(can_access_accounting_scope(actor, Action.ACC_REVIEW, self.project.pk), can_review)
                self.assertEqual(can_access_accounting_scope(actor, Action.ACC_POST, self.project.pk), can_post)
                with self.assertRaises(TEST_REFUSALS):
                    services.approve_and_post(actor, target.pk, expected_revision=target.revision, request_key=uuid4())
                target.refresh_from_db()
                self.assertEqual(target.status, "SUBMITTED")
                self.assertIsNone(target.approved_by_id)
                self.assertEqual(target.approved_fingerprint, "")
                self.assertEqual(set(target.audit_events.values_list("pk", flat=True)), initial_audit)
                self.assertEqual(self.ledger_shape(), (0, 0, 0, 0))

        client = Client(enforce_csrf_checks=True)
        client.force_login(manager)
        action = reverse("accounting:action", args=[target.pk])
        detail = reverse("accounting:detail", args=[target.pk])
        self.assertContains(client.get(detail, HTTP_HOST="localhost"), "اعتماد وترحيل")
        payload = {"operation": "APPROVE_AND_POST", "expected_revision": target.revision, "request_key": str(uuid4())}
        self.assertEqual(client.post(action, payload, HTTP_HOST="localhost").status_code, 403)
        csrf = client.cookies["csrftoken"].value
        self.assertEqual(client.post(action, payload, HTTP_HOST="localhost", HTTP_X_CSRFTOKEN=csrf).status_code, 302)
        target.refresh_from_db()
        self.assertEqual(target.status, "POSTED")
        posting = models.LedgerPosting.objects.get(journal=target)
        self.assertEqual((target.approved_by_id, posting.posted_by_id), (manager.pk, manager.pk))
        events = target.audit_events.filter(event__in=("APPROVED", "POSTED"))
        self.assertEqual(set(events.values_list("event", "actor_id")), {
            ("APPROVED", manager.pk), ("POSTED", manager.pk),
        })
        self.assertTrue(events.get(event="APPROVED").approval_witnessed)
        self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))
        self.assertEqual(services.approve_and_post(
            manager, target.pk, expected_revision=target.revision, request_key=payload["request_key"],
        ).posting_id, posting.pk)
        self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))
        with self.assertRaises(TEST_REFUSALS):
            self.post(target, actor=manager, key=payload["request_key"])
        self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))

    def test_db04_three_role_post_uses_historical_approval_and_current_publisher_scope(self):
        target = self.review(self.submit(self.prepare()))
        witness = self.committed_approval_evidence(target)
        self.approver.user_permissions.add(self.permission("acc_post"))
        with self.assertRaises(TEST_REFUSALS):
            self.post(target, actor=self.approver)
        self.approver.user_permissions.remove(self.permission("acc_review"))

        self.publisher.user_permissions.remove(self.permission("acc_post"))
        with self.assertRaises(TEST_REFUSALS):
            self.post(target)
        self.publisher.user_permissions.add(self.permission("acc_post"))
        key = uuid4()
        posted = self.post(target, key=key)
        target.refresh_from_db()
        self.assertEqual(target.status, "POSTED")
        self.assertEqual(target.approved_by_id, self.approver.pk)
        self.assertEqual(posted.posting.posted_by_id, self.publisher.pk)
        self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))
        event = target.audit_events.get(event="APPROVED")
        self.assertEqual((event.revision_id, event.pk, event.actor_id, event.occurred_at),
                         (witness[0], witness[3], witness[4], witness[5]))
        self.assertEqual(services.receipt_for(self.publisher, posted.pk).pk, posted.pk)
        self.assertEqual(self.post(target, key=key).pk, posted.pk)
        with self.assertRaises(TEST_REFUSALS):
            services.receipt_for(self.outside, posted.pk)
        self.publisher.user_permissions.remove(self.permission("acc_post"))
        with self.assertRaises(TEST_REFUSALS):
            self.post(target, key=key)
        self.assertEqual(services.receipt_for(self.publisher, posted.pk).pk, posted.pk)
        self.publisher.user_permissions.remove(self.permission("acc_view"))
        with self.assertRaises(TEST_REFUSALS):
            services.receipt_for(self.publisher, posted.pk)
        target.refresh_from_db()
        self.assertEqual(target.status, "POSTED")
        self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))

    def test_ver03_self_approval_denied_despite_explicit_approval_membership(self):
        self.preparer.user_permissions.add(self.permission("acc_review"))
        ProjectAccess.objects.create(
            user=self.preparer, project=self.project, role="MANAGER",
            granted_by=self.preparer, granted_at=timezone.now(),
        )
        draft = self.submit(self.prepare())
        with self.assertRaises(TEST_REFUSALS):
            self.review(draft, actor=self.preparer)
        draft.refresh_from_db()
        self.assertEqual(draft.status, "SUBMITTED")

    def test_ver03_missing_recognition_and_sealed_window_cannot_approve(self):
        self.assert_no_draft(recognition_reason="")
        submitted = self.submit(self.prepare())
        type(self.window).objects.filter(pk=self.window.pk).update(closed=True)
        with self.assertRaises(TEST_REFUSALS):
            self.review(submitted)
        submitted.refresh_from_db()
        self.assertEqual(submitted.status, "SUBMITTED")

    def test_ver03_immediately_revoked_direct_group_and_account_access_are_denied(self):
        permission = self.permission("acc_review")
        direct = self.submit(self.prepare())
        self.approver.user_permissions.remove(permission)
        with self.assertRaises(TEST_REFUSALS):
            self.review(direct)

        reviewers = Group.objects.create(name="Synthetic accounting reviewers")
        reviewers.permissions.add(permission)
        self.approver.groups.add(reviewers)
        candidate = self.submit(self.prepare())
        self.assertEqual(self.review(candidate).status, "APPROVED")

        self.approver.groups.remove(reviewers)
        with self.assertRaises(TEST_REFUSALS):
            self.review(direct)

        self.approver.groups.add(reviewers)
        get_user_model().objects.filter(pk=self.approver.pk).update(is_active=False)
        with self.assertRaises(TEST_REFUSALS):
            self.review(direct)

        direct.refresh_from_db()
        self.assertEqual(direct.status, "SUBMITTED")

    def review_authority(self, method, stage):
        reviewer = self.employee(f"acc-{stage}-{method}", "MANAGER", "acc_review")
        permission = self.permission("acc_review")
        if method == "direct_grant":
            return reviewer, lambda: reviewer.user_permissions.remove(permission)
        if method in {"group_grant", "group_membership"}:
            reviewer.user_permissions.remove(permission)
            group = Group.objects.create(name=f"Synthetic reviewers {stage}-{method}")
            group.permissions.add(permission)
            reviewer.groups.add(group)
            if method == "group_grant":
                return reviewer, lambda: group.permissions.remove(permission)
            return reviewer, lambda: reviewer.groups.remove(group)
        if method == "project_member":
            self.approver.user_permissions.add(self.permission("manage_project_access"))
            membership = ProjectAccess.objects.get(user=reviewer, project=self.project, role="MANAGER")
            return reviewer, lambda: revoke_project_access(actor=self.approver, membership_id=membership.pk)
        if method == "inactive_account":
            return reviewer, lambda: get_user_model().objects.filter(pk=reviewer.pk).update(is_active=False)
        raise AssertionError(f"Unknown authority case: {method}")

    def committed_approval_evidence(self, journal):
        journal.refresh_from_db()
        self.assertEqual(journal.status, "APPROVED")
        revision = models.JournalRevision.objects.get(journal=journal, number=journal.revision)
        audit = journal.audit_events.get(event="APPROVED", revision=revision)
        self.assertEqual(journal.approved_by_id, audit.actor_id)
        self.assertTrue(timezone.is_aware(audit.occurred_at))
        self.assertTrue(audit.approval_witnessed)
        self.assertEqual(journal.approved_fingerprint, revision.fingerprint)
        self.assertEqual(len(revision.fingerprint), 64)
        return revision.pk, revision.number, revision.fingerprint, audit.pk, audit.actor_id, audit.occurred_at, audit.reason

    def test_db04_committed_approval_survives_subsequent_authority_revocation(self):
        for method in ("direct_grant", "group_grant", "group_membership", "project_member", "inactive_account"):
            with self.subTest(method=method):
                reviewer, revoke = self.review_authority(method, "after")
                target = self.submit(self.prepare())
                fresh = self.submit(self.prepare())
                self.review(target, actor=reviewer, reason="Synthetic approval authorized at the time")
                evidence = self.committed_approval_evidence(target)
                self.assertEqual(evidence[4], reviewer.pk)
                with transaction.atomic():
                    revoke()
                with self.assertRaises(TEST_REFUSALS):
                    self.review(fresh, actor=reviewer)
                self.assertEqual(self.committed_approval_evidence(target), evidence)
                viewer = Client()
                viewer.force_login(self.publisher)
                displayed = viewer.get(reverse("accounting:detail", args=[target.pk]), HTTP_HOST="localhost")
                self.assertContains(displayed, evidence[2])
                self.assertContains(displayed, reviewer.username)
                self.assertEqual(displayed.context["approval"].occurred_at, evidence[5])
                receipt = self.post(target)
                self.assertEqual(receipt.posting.revision_id, evidence[0])
                self.assertEqual(receipt.posting.posted_by_id, self.publisher.pk)
                original_event = target.audit_events.get(event="APPROVED")
                self.assertEqual((original_event.pk, original_event.actor_id, original_event.occurred_at),
                                 (evidence[3], evidence[4], evidence[5]))
                fresh.refresh_from_db()
                self.assertEqual(fresh.status, "SUBMITTED")
                self.assertFalse(fresh.audit_events.filter(event="APPROVED").exists())

    def test_ver03_revocation_committed_before_review_never_creates_approval_evidence(self):
        for method in ("direct_grant", "group_grant", "group_membership", "project_member", "inactive_account"):
            with self.subTest(method=method):
                reviewer, revoke = self.review_authority(method, "before")
                target = self.submit(self.prepare())
                audit_ids = set(target.audit_events.values_list("pk", flat=True))
                with transaction.atomic():
                    revoke()
                with self.assertRaises(TEST_REFUSALS):
                    self.review(target, actor=reviewer)
                target.refresh_from_db()
                self.assertEqual(target.status, "SUBMITTED")
                self.assertIsNone(target.approved_by_id)
                self.assertEqual(target.approved_fingerprint, "")
                self.assertEqual(set(target.audit_events.values_list("pk", flat=True)), audit_ids)

    def test_db04_withdrawn_or_revised_content_cannot_reuse_historical_approval(self):
        voucher = "ACC-HISTORICAL-APPROVAL"
        target = self.submit(self.prepare(voucher_reference=voucher))
        reviewed = self.review(target, reason="Synthetic original approval")
        old_revision, old_number, old_hash, old_audit, old_actor, old_time, old_reason = (
            self.committed_approval_evidence(reviewed)
        )
        self.approver.user_permissions.remove(self.permission("acc_review"))
        with self.assertRaises(TEST_REFUSALS):
            self.prepare(
                voucher_reference=voucher, draft_id=target.pk, expected_revision=old_number,
                lines=self.lines("1000.01"),
            )
        withdrawn = services.withdraw(
            self.preparer, target.pk, expected_revision=old_number, reason="Synthetic source evidence changed",
        )
        self.assertEqual(withdrawn.status, "WITHDRAWN")
        self.assertIsNone(withdrawn.approved_by_id)
        self.assertEqual(withdrawn.approved_fingerprint, "")
        self.assertEqual(withdrawn.audit_events.get(event="WITHDRAWN").actor_id, self.preparer.pk)
        with self.assertRaises(TEST_REFUSALS):
            self.post(withdrawn)

        changed = self.prepare(
            voucher_reference=voucher, draft_id=target.pk, expected_revision=withdrawn.revision,
            lines=self.lines("1000.01"),
        )
        self.assertGreater(changed.revision, old_number)
        self.assertEqual(changed.approved_fingerprint, "")
        pending = self.submit(changed)
        replacement = self.employee("acc-replacement", "MANAGER", "acc_review")
        with self.assertRaises(TEST_REFUSALS):
            services.review(replacement, pending.pk, expected_revision=old_number, approve=True)
        self.assertEqual(
            models.JournalDraft.objects.get(pk=pending.pk).status, "SUBMITTED",
        )
        fresh_approval = self.review(pending, actor=replacement, reason="Synthetic new version approved")
        evidence = self.committed_approval_evidence(fresh_approval)
        self.assertNotEqual(evidence[2], old_hash)
        self.assertEqual(evidence[4], replacement.pk)
        old_event = models.JournalAudit.objects.get(pk=old_audit)
        self.assertEqual((old_event.revision_id, old_event.actor_id, old_event.occurred_at, old_event.reason),
                         (old_revision, old_actor, old_time, old_reason))
        self.assertEqual(models.JournalRevision.objects.get(pk=old_revision).fingerprint, old_hash)
        with self.assertRaises(TEST_REFUSALS):
            self.post(fresh_approval, expected_revision=old_number)
        self.assertEqual(self.ledger_shape(), (0, 0, 0, 0))
        self.assertEqual(self.post(fresh_approval).posting.revision_id, evidence[0])

    def test_ver03_approval_evidence_has_one_event_and_matches_approver_and_revision(self):
        target = self.review(self.submit(self.prepare()))
        original = self.committed_approval_evidence(target)
        current_revision_id = original[0]
        for actor_id, expected_state in ((self.publisher.pk, "23514"), (self.approver.pk, "23505")):
            with self.subTest(actor_id=actor_id):
                with self.assertRaises(IntegrityError) as error, transaction.atomic():
                    models.JournalAudit.objects.create(
                        journal=target, revision_id=current_revision_id, actor_id=actor_id,
                        event="APPROVED", reason="Synthetic invalid duplicate", occurred_at=timezone.now(),
                    )
                self.assertEqual(error.exception.__cause__.sqlstate, expected_state)
        self.assertEqual(self.committed_approval_evidence(target), original)

    def test_db04_committed_review_keeps_direct_or_group_witness_until_audit_commit(self):
        audit_gate = 3013680001
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE FUNCTION public.test_acc_pause_after_approval() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    PERFORM pg_advisory_xact_lock(3013680001::bigint);
                    RETURN NEW;
                END $$;
                CREATE TRIGGER test_acc_pause_after_approval AFTER INSERT ON public.accounting_journalaudit
                FOR EACH ROW WHEN (NEW.event = 'APPROVED')
                EXECUTE FUNCTION public.test_acc_pause_after_approval();
            """)

        def separate_connection(operation, backends):
            connections.close_all()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    backends.put(cursor.fetchone()[0])
                return operation()
            finally:
                connections.close_all()

        try:
            for method in ("direct_grant", "group_grant", "group_membership"):
                with self.subTest(method=method):
                    reviewer, revoke = self.review_authority(method, "during")
                    target = self.submit(self.prepare())
                    review_backends, revoke_backends = Queue(), Queue()
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        with transaction.atomic(), connection.cursor() as cursor:
                            cursor.execute("SELECT pg_backend_pid(), pg_advisory_xact_lock(%s::bigint)", [audit_gate])
                            gate_holder = cursor.fetchone()[0]
                            approving = pool.submit(
                                separate_connection, lambda: self.review(target, actor=reviewer), review_backends,
                            )
                            approving_pid = review_backends.get(timeout=10)
                            self.assertNotEqual(gate_holder, approving_pid)
                            self.wait_for_blocker(cursor, waiting=approving_pid, blocker=gate_holder, future=approving)
                            revoking = pool.submit(separate_connection, revoke, revoke_backends)
                            revoking_pid = revoke_backends.get(timeout=10)
                            self.assertNotIn(revoking_pid, (gate_holder, approving_pid))
                            self.wait_for_blocker(cursor, waiting=revoking_pid, blocker=approving_pid, future=revoking)
                        self.assertEqual(approving.result(timeout=15).status, "APPROVED")
                        revoking.result(timeout=15)
                    self.assertEqual(self.committed_approval_evidence(target)[4], reviewer.pk)
                    fresh = self.submit(self.prepare())
                    with self.assertRaises(TEST_REFUSALS):
                        self.review(fresh, actor=reviewer)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER test_acc_pause_after_approval ON public.accounting_journalaudit")
                cursor.execute("DROP FUNCTION public.test_acc_pause_after_approval()")

    def wait_for_blocker(self, cursor, *, waiting, blocker, future):
        deadline = monotonic() + 10
        while True:
            cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [blocker, waiting])
            if cursor.fetchone()[0]:
                return
            if future.done() or monotonic() >= deadline:
                self.fail("The expected PostgreSQL lock dependency between separate connections was not observed.")
            sleep(0.02)

    def test_ver03_direct_permission_revoked_before_shared_guard_wakes_review(self):
        submitted = self.submit(self.prepare())
        review_permission = self.permission("acc_review")
        backends = Queue()

        def approve():
            connections.close_all()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    backends.put(cursor.fetchone()[0])
                return self.review(submitted)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                self.approver.user_permissions.remove(review_permission)
                cursor.execute("SELECT pg_backend_pid()")
                holding = cursor.fetchone()[0]
                review = pool.submit(approve)
                waiting = backends.get(timeout=10)
                self.assertNotEqual(waiting, holding)
                self.wait_for_blocker(cursor, waiting=waiting, blocker=holding, future=review)
            with self.assertRaises(PermissionDenied):
                review.result(timeout=15)

        submitted.refresh_from_db()
        self.assertEqual(submitted.status, "SUBMITTED")
        self.assertFalse(models.JournalAudit.objects.filter(journal=submitted, event="APPROVED").exists())

    def test_ver04_audit_failure_rolls_back_approval_and_draft_bundle(self):
        submitted = self.submit(self.prepare())
        audit_before = set(models.JournalAudit.objects.values_list("pk", flat=True))
        drafts_before = set(models.JournalDraft.objects.values_list("pk", flat=True))
        revisions_before = set(models.JournalRevision.objects.values_list("pk", flat=True))
        lines_before = set(models.JournalLine.objects.values_list("pk", flat=True))
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE FUNCTION public.test_acc_fail_audit() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'synthetic accounting audit failure' USING ERRCODE='P0001';
                END $$;
                CREATE TRIGGER test_acc_fail_audit BEFORE INSERT ON public.accounting_journalaudit
                FOR EACH ROW EXECUTE FUNCTION public.test_acc_fail_audit();
            """)
        try:
            for operation in (lambda: self.review(submitted), self.prepare):
                with self.assertRaises(DatabaseError) as error, transaction.atomic():
                    operation()
                self.assertEqual(error.exception.__cause__.sqlstate, "P0001")
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER test_acc_fail_audit ON public.accounting_journalaudit")
                cursor.execute("DROP FUNCTION public.test_acc_fail_audit()")
        submitted.refresh_from_db()
        self.assertEqual(submitted.status, "SUBMITTED")
        self.assertEqual(set(models.JournalDraft.objects.values_list("pk", flat=True)), drafts_before)
        self.assertEqual(set(models.JournalRevision.objects.values_list("pk", flat=True)), revisions_before)
        self.assertEqual(set(models.JournalLine.objects.values_list("pk", flat=True)), lines_before)
        self.assertEqual(set(models.JournalAudit.objects.values_list("pk", flat=True)), audit_before)

    def test_ver04_rejects_cent_imbalance_without_persisting_any_test_entry(self):
        lines = self.lines()
        lines[1]["amount"] = "999.99"
        self.assert_no_draft(lines=lines)

    def test_db05_preposting_cairo_civil_window_includes_start_excludes_end_and_rejects_overlap(self):
        first_day = self.review(self.submit(self.prepare(entry_date=DAY)))
        self.assertEqual(first_day.status, "APPROVED")
        self.assertEqual(list(first_day.audit_events.values_list("event", flat=True)).count("APPROVED"), 1)
        for entry_date in (date(2026, 12, 1), date(2026, 12, 3)):
            with self.subTest(entry_date=entry_date):
                candidate = self.prepare(
                    document_date=entry_date, service_date=entry_date,
                    accepted_on=entry_date, entry_date=entry_date,
                )
                with self.assertRaises(TEST_REFUSALS):
                    self.submit(candidate)
                candidate.refresh_from_db()
                self.assertEqual(candidate.status, "DRAFT")

        models.AnalysisWindow.objects.create(
            company=self.company, starts_on=date(2026, 12, 1), ends_on=date(2026, 12, 4),
        )
        overlap = self.prepare(entry_date=DAY)
        with self.assertRaises(TEST_REFUSALS):
            self.submit(overlap)
        overlap.refresh_from_db()
        self.assertEqual(overlap.status, "DRAFT")
        self.assertFalse(models.JournalDraft.objects.filter(status="POSTED").exists())

    def test_db05_rejects_subcent_and_bounds_both_sides_exactly(self):
        for bad in ("0", "0.001", "1000000000000.01", "NaN", "Infinity"):
            with self.subTest(amount=bad):
                self.assert_no_draft(lines=self.lines(bad))
        minimum = self.submit(self.prepare(lines=self.lines("0.01")))
        self.assertEqual(minimum.status, "SUBMITTED")
        self.assert_no_draft(lines=self.lines()[:1])
        valid = self.submit(self.prepare(lines=self.lines("1000000000000.00")))
        self.assertEqual(valid.status, "SUBMITTED")
        maximum = [line for _ in range(100) for line in self.lines("1000000000000.00")]
        self.assertEqual(self.submit(self.prepare(lines=maximum)).status, "SUBMITTED")
        self.assert_no_draft(lines=maximum + self.lines("0.01"))

    def test_db05_line_count_1000_and_1001(self):
        last_valid = [line for _ in range(500) for line in self.lines("0.02")]
        self.assertEqual(self.submit(self.prepare(lines=last_valid)).status, "SUBMITTED")
        first_invalid = [dict(line) for line in last_valid]
        first_invalid[0]["amount"] = "0.01"
        first_invalid.append(dict(first_invalid[0]))
        self.assertEqual(len(first_invalid), 1001)  # Still balanced.
        self.assert_no_draft(lines=first_invalid)

    def test_db04_two_connections_racing_same_synthetic_voucher_create_one_draft(self):
        voucher = "ACC-RACE-SYNTHETIC"
        rendezvous = Barrier(2, timeout=8)

        def contender():
            connections.close_all()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    backend_id = cursor.fetchone()[0]
                rendezvous.wait()
                try:
                    result = self.prepare(voucher_reference=voucher)
                except TEST_REFUSALS:
                    result = None
                return backend_id, result
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(contender) for _ in range(2)]
            results = [future.result(timeout=20) for future in futures]
        self.assertEqual(len({backend for backend, _ in results}), 2)
        self.assertEqual(models.JournalDraft.objects.filter(voucher_reference=voucher).count(), 1)

    def test_db03_downgrade_with_pre_post_audit_fails_without_removing_history(self):
        draft = self.submit(self.prepare())
        registered = set(models.JournalAudit.objects.filter(journal=draft).values_list("id", flat=True))
        self.assertTrue(registered)
        with self.assertRaises(DatabaseError), transaction.atomic():
            MigrationExecutor(connection).migrate([("accounting", None)])
        self.assertEqual(
            set(models.JournalAudit.objects.filter(journal=draft).values_list("id", flat=True)), registered,
        )
        self.assertTrue(models.JournalDraft.objects.filter(pk=draft.pk).exists())

    def test_empty_protected_cutoff_blocks_service_migration_rollback(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.acc_create_cutoff(%s)", [self.window.pk])
            cutoff = cursor.fetchone()[0]
        self.assertFalse(models.JournalDraft.objects.exists())
        before = set(connection.introspection.table_names())
        with self.assertRaisesMessage(DatabaseError, "Protected accounting history"), transaction.atomic():
            MigrationExecutor(connection).migrate([("accounting", None)])
        self.assertEqual(set(connection.introspection.table_names()), before)
        self.assertTrue(models.AnalysisCutoff.objects.filter(pk=cutoff).exists())

    def test_db01_runtime_role_may_post_only_via_protected_entry_and_no_direct_write(self):
        role_name = f"acc_qa_{uuid4().hex}"
        role = sql.Identifier(role_name)
        grant_path = Path(__file__).resolve().parents[1] / "ops/postgres/s2_acc_01_runtime_grants.sql"
        _, marker, policy = grant_path.read_text(encoding="utf-8").partition("DO ")
        self.assertTrue(marker)
        policy, marker, _ = policy.rpartition("COMMIT;")
        self.assertTrue(marker)

        # Re-run the shipped SQL grant block on a role distinct from the migration owner.
        # Rolling back the block also removes the synthetic role and its grants.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(role))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
            cursor.execute(sql.SQL("""
                GRANT SELECT ON public.auth_user, public.auth_group, public.auth_permission,
                    public.auth_user_groups, public.auth_user_user_permissions,
                    public.auth_group_permissions, public.projects_project, public.projects_worknode,
                    public.projects_party, public.access_control_projectaccess,
                    public.django_content_type TO {}
            """).format(role))
            cursor.execute("SELECT set_config('erp.runtime_role', %s, true)", [role_name])
            cursor.execute("DO " + policy)
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            cursor.execute("SELECT current_user, session_user")
            effective, owner = cursor.fetchone()
            self.assertEqual(effective, role_name)
            self.assertNotEqual(effective, owner)
            mapped = (
                models.Account, models.CostCenter, models.JournalDraft, models.JournalRevision,
                models.JournalLine, models.JournalAudit, models.SupplierEnrollment, models.AnalysisWindow,
                models.LedgerPosting, models.LedgerLine, models.SupplierMovement, models.PostingReceipt,
                models.AnalysisCutoff, models.CutoffPosting, models.CutoffPayable,
                models.PostingDependency, models.ReversalIntent,
            )
            tables = {model._meta.db_table: "id" for model in mapped}
            tables["accounting_directory_guard"] = "company_id"
            for table_name, stable_key in tables.items():
                relation = sql.Identifier("public", table_name)
                key = sql.Identifier(stable_key)
                statements = (
                    sql.SQL("INSERT INTO {} DEFAULT VALUES").format(relation),
                    sql.SQL("UPDATE {} SET {} = {}").format(relation, key, key),
                    sql.SQL("DELETE FROM {}").format(relation),
                )
                for statement in statements:
                    with self.subTest(table=table_name, statement=statement):
                        with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                            cursor.execute(statement)
                        self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            for setup_table in (
                models.AnalysisWindow._meta.db_table, models.PostingDependency._meta.db_table,
                "accounting_directory_guard",
            ):
                relation = sql.Identifier("public", setup_table)
                with self.subTest(setup_table=setup_table):
                    with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                        cursor.execute(sql.SQL("SELECT * FROM {} LIMIT 1").format(relation))
                    self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                cursor.execute(
                    "SELECT public.acc_prepare(%s, %s, %s, %s, 0, 'ACC-OTHER-PROJECT', '{}'::jsonb, '[]'::jsonb)",
                    [uuid4(), self.company.pk, self.project.pk, self.outside.pk],
                )
            self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            values = self.parameters()
            header = {
                key: str(values[key])
                for key in (
                    "document_date", "entry_date", "service_date", "accepted_on", "evidence_reference",
                    "recognition_reason", "rule_version", "supplier_id", "payable_reference",
                )
            }
            bad_voucher = "ACC-UNREPRESENTABLE-DATE"
            with self.assertRaises(DatabaseError) as unsupported, transaction.atomic():
                cursor.execute(
                    "SELECT public.acc_prepare(%s, %s, %s, %s, 0, %s, %s, %s)",
                    [uuid4(), self.company.pk, self.project.pk, self.preparer.pk, bad_voucher,
                     Jsonb(header | {"document_date": "infinity"}), Jsonb(self.lines())],
                )
            self.assertEqual(unsupported.exception.__cause__.sqlstate, "22023")
            self.assertFalse(models.JournalDraft.objects.filter(voucher_reference=bad_voucher).exists())
            prepared = self.prepare()
            self.assertEqual(prepared.status, "DRAFT")
            submitted = self.submit(prepared)
            self.assertEqual(submitted.status, "SUBMITTED")
            reviewed = self.review(submitted)
            receipt = self.post(reviewed)
            self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))
            self.assertEqual(services.receipt_for(self.publisher, receipt.pk).pk, receipt.pk)
            for function, parameters in (
                ("acc_create_cutoff", [self.window.pk]),
                ("acc_close_company_window", [self.window.pk]),
                ("acc_register_posting_dependency", [receipt.posting_id, "PAYMENT", "SYNTHETIC-DENIED-SETUP"]),
            ):
                with self.subTest(function=function):
                    with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                        self.setup_function(function, *parameters)
                    self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            transaction.set_rollback(True)

    def test_db04_idempotency_key_content_and_concurrent_post_only_produce_one_bundle(self):
        approved = self.review(self.submit(self.prepare()))
        other = self.review(self.submit(self.prepare(lines=self.lines("1000.01"))))
        keys = [uuid4(), uuid4()]
        rendezvous = Barrier(2, timeout=10)

        def post_concurrently(key):
            connections.close_all()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    backend = cursor.fetchone()[0]
                rendezvous.wait()
                try:
                    return backend, self.post(approved, key=key)
                except TEST_REFUSALS:
                    return backend, None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(post_concurrently, key) for key in keys]
            results = [future.result(timeout=20) for future in futures]
        self.assertEqual(len({backend for backend, _ in results}), 2)
        receipts = [result for _, result in results if result is not None]
        self.assertTrue(receipts)
        self.assertEqual(len({receipt.pk for receipt in receipts}), 1)
        receipt = receipts[0]
        self.assertEqual(self.post(approved, key=receipt.key).pk, receipt.pk)
        with self.assertRaises(TEST_REFUSALS):
            self.post(other, key=receipt.key)
        self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))
        self.assertEqual(approved.audit_events.filter(event="POSTED").count(), 1)
        self.assertFalse(other.audit_events.filter(event="POSTED").exists())

    def test_db04_false_bundle_failure_rolls_back_combined_approval_posting_and_all_dependents(self):
        manager = self.employee("acc-atomic-manager", "MANAGER", "acc_review", "acc_post")
        submitted = self.submit(self.prepare())
        initial_audit = set(submitted.audit_events.values_list("pk", flat=True))
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE FUNCTION public.test_acc_abort_financial_bundle() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'Synthetic posting target failure' USING ERRCODE='P0001';
                END $$;
            """)
        try:
            for model in (models.JournalAudit, models.SupplierMovement, models.PostingReceipt):
                with self.subTest(model=model.__name__):
                    table = sql.Identifier("public", model._meta.db_table)
                    when = sql.SQL("WHEN (NEW.event = 'POSTED')") if model is models.JournalAudit else sql.SQL("")
                    with connection.cursor() as cursor:
                        cursor.execute(sql.SQL("""
                            CREATE TRIGGER test_acc_abort_posting BEFORE INSERT ON {} FOR EACH ROW {}
                            EXECUTE FUNCTION public.test_acc_abort_financial_bundle()
                        """).format(table, when))
                    try:
                        with self.assertRaises(DatabaseError) as failure:
                            services.approve_and_post(
                                manager, submitted.pk, expected_revision=submitted.revision, request_key=uuid4(),
                            )
                        self.assertEqual(failure.exception.__cause__.sqlstate, "P0001")
                        submitted.refresh_from_db()
                        self.assertEqual(submitted.status, "SUBMITTED")
                        self.assertIsNone(submitted.approved_by_id)
                        self.assertEqual(submitted.approved_fingerprint, "")
                        self.assertEqual(set(submitted.audit_events.values_list("pk", flat=True)), initial_audit)
                        self.assertEqual(self.ledger_shape(), (0, 0, 0, 0))
                    finally:
                        with connection.cursor() as cursor:
                            cursor.execute(sql.SQL("DROP TRIGGER test_acc_abort_posting ON {}").format(table))
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP FUNCTION public.test_acc_abort_financial_bundle()")

    def test_ver04_deferred_constraint_rejects_one_cent_defect_at_commit_behind_valid_draft(self):
        approved = self.review(self.submit(self.prepare()))
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE FUNCTION public.test_acc_distort_debit() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    NEW.amount := NEW.amount - 0.01;
                    RETURN NEW;
                END $$;
                CREATE TRIGGER test_acc_distort_debit BEFORE INSERT ON public.accounting_ledgerline
                FOR EACH ROW WHEN (NEW.side = 'DEBIT') EXECUTE FUNCTION public.test_acc_distort_debit();
            """)
        try:
            with self.assertRaises(IntegrityError) as deferred:
                with transaction.atomic():
                    receipt = self.post(approved)
                    self.assertTrue(models.PostingReceipt.objects.filter(pk=receipt.pk).exists())
                    self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))
            self.assertEqual(deferred.exception.__cause__.sqlstate, "23514")
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER test_acc_distort_debit ON public.accounting_ledgerline")
                cursor.execute("DROP FUNCTION public.test_acc_distort_debit()")
        approved.refresh_from_db()
        self.assertEqual(approved.status, "APPROVED")
        self.assertEqual(self.ledger_shape(), (0, 0, 0, 0))
        self.assertFalse(approved.audit_events.filter(event="POSTED").exists())

    def reversal_for(self, posted, *, actor=None, voucher=None):
        return services.prepare_reversal(
            actor or self.preparer, posted.posting_id, entry_date=DAY, reason="Synthetic full reversal",
            voucher_reference=voucher or f"ACC-REV-{uuid4().hex}",
        )

    def test_ver05_full_reversal_uses_exact_original_lines_and_supplier_direction_once(self):
        direct = self.post(self.review(self.submit(self.prepare())))
        original = direct.posting
        original_lines = {
            line.position: (line.side, line.amount, line.account_id, line.currency, line.source_line_id)
            for line in models.LedgerLine.objects.filter(posting=original)
        }
        reversal_draft = self.reversal_for(direct)
        reversal_reviewed = self.review(self.submit(reversal_draft))
        key = uuid4()
        reversal = self.post(reversal_reviewed, key=key)
        self.assertEqual(reversal.posting.reversal_of_id, original.pk)
        self.assertEqual(reversal.posting.journal.project_id, original.journal.project_id)
        self.assertEqual(self.post(reversal_reviewed, key=key).pk, reversal.pk)
        self.assertEqual(self.ledger_shape(), (2, 4, 2, 2))
        historical_fields = ("project_id", "center_id", "work_node_id", "vendor_id", "cost_element", "payable_reference")
        for line in models.LedgerLine.objects.filter(posting=reversal.posting).select_related("source_line"):
            side, amount, account_id, currency, source_id = original_lines[line.position]
            self.assertEqual(line.side, {"DEBIT": "CREDIT", "CREDIT": "DEBIT"}[side])
            self.assertEqual((line.amount, line.account_id, line.currency), (amount, account_id, currency))
            source = models.JournalLine.objects.get(pk=source_id)
            self.assertEqual(tuple(getattr(line.source_line, field) for field in historical_fields),
                             tuple(getattr(source, field) for field in historical_fields))
        reloaded = {
            line.position: (line.side, line.amount, line.account_id, line.currency, line.source_line_id)
            for line in models.LedgerLine.objects.filter(posting=original)
        }
        self.assertEqual(reloaded, original_lines)
        old_movement = models.SupplierMovement.objects.get(ledger_line__posting=original)
        new_movement = models.SupplierMovement.objects.get(ledger_line__posting=reversal.posting)
        self.assertEqual(old_movement.signed_amount, -new_movement.signed_amount)
        self.assertEqual((old_movement.supplier_id, old_movement.payable_reference),
                         (new_movement.supplier_id, new_movement.payable_reference))
        with self.assertRaises(TEST_REFUSALS):
            another = self.reversal_for(direct)
            self.post(self.review(self.submit(another)))
        self.assertEqual(self.ledger_shape(), (2, 4, 2, 2))

    def test_ver05_closed_period_and_disabled_account_leave_post_and_reversal_unchanged(self):
        original = self.post(self.review(self.submit(self.prepare())))
        next_approved = self.review(self.submit(self.prepare(lines=self.lines("30.00"))))
        expected = self.ledger_shape()
        models.Account.objects.filter(pk=self.direct.pk).update(active=False)
        with self.assertRaises(TEST_REFUSALS):
            self.post(self.review(self.submit(self.reversal_for(original))))
        models.Account.objects.filter(pk=self.direct.pk).update(active=True)
        self.setup_function("acc_close_company_window", self.window.pk)
        with self.assertRaises(TEST_REFUSALS):
            self.post(next_approved)
        with self.assertRaises(TEST_REFUSALS):
            self.post(self.review(self.submit(self.reversal_for(original))))
        with self.assertRaises(IntegrityError) as closed, transaction.atomic():
            models.AnalysisWindow.objects.filter(pk=self.window.pk).update(closed=False)
        self.assertEqual(closed.exception.__cause__.sqlstate, "23514")
        next_approved.refresh_from_db()
        self.assertEqual(next_approved.status, "APPROVED")
        self.assertEqual(self.ledger_shape(), expected)

    def test_db03_reverse_migrations_after_posted_history_fail_before_any_tables_are_removed(self):
        posted = self.post(self.review(self.submit(self.prepare())))
        expected = self.ledger_shape()
        tables = set(connection.introspection.table_names())
        with self.assertRaises(DatabaseError), transaction.atomic():
            MigrationExecutor(connection).migrate([("accounting", None)])
        self.assertEqual(set(connection.introspection.table_names()), tables)
        self.assertEqual(self.ledger_shape(), expected)
        self.assertTrue(models.PostingReceipt.objects.filter(pk=posted.pk).exists())

    def setup_function(self, name, *arguments):
        with connection.cursor() as cursor:
            call = sql.SQL("SELECT {}({})").format(
                sql.Identifier("public", name), sql.SQL(", ").join(sql.Placeholder() * len(arguments)),
            )
            cursor.execute(call, arguments)
            return cursor.fetchone()[0]

    def start_waiting(self, pool, cursor, operation):
        backend = Queue()

        def run():
            connections.close_all()
            try:
                with connection.cursor() as worker:
                    worker.execute("SELECT pg_backend_pid()")
                    backend.put(worker.fetchone()[0])
                return operation()
            finally:
                connections.close_all()

        cursor.execute("SELECT pg_backend_pid()")
        blocker = cursor.fetchone()[0]
        future = pool.submit(run)
        waiting = backend.get(timeout=10)
        self.assertNotEqual(waiting, blocker)
        self.wait_for_blocker(cursor, waiting=waiting, blocker=blocker, future=future)
        return future

    def test_db04_window_close_and_post_serialize_in_both_orders(self):
        approved = self.review(self.submit(self.prepare()))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                result = self.post(approved)
                closing = self.start_waiting(
                    pool, cursor, lambda: self.setup_function("acc_close_company_window", self.window.pk),
                )
            closing.result(timeout=15)
        self.assertTrue(models.AnalysisWindow.objects.get(pk=self.window.pk).closed)
        self.assertTrue(models.PostingReceipt.objects.filter(pk=result.pk).exists())

        next_day = date(2026, 12, 3)
        next_window = models.AnalysisWindow.objects.create(
            company=self.company, starts_on=next_day, ends_on=date(2026, 12, 4),
        )
        late = self.review(self.submit(self.prepare(
            entry_date=next_day, document_date=next_day, service_date=next_day, accepted_on=next_day,
        )))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                self.setup_function("acc_close_company_window", next_window.pk)
                posting = self.start_waiting(pool, cursor, lambda: self.post(late))
            with self.assertRaises(TEST_REFUSALS):
                posting.result(timeout=15)
        late.refresh_from_db()
        self.assertEqual(late.status, "APPROVED")
        self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))

    def test_db04_reversal_and_dependency_registration_have_one_winner_in_either_order(self):
        for dependency_first in (True, False):
            with self.subTest(dependency_first=dependency_first):
                published = self.post(self.review(self.submit(self.prepare())))
                reversal = self.review(self.submit(self.reversal_for(published)))

                def dependency():
                    return self.setup_function(
                        "acc_register_posting_dependency", published.posting_id, "PAYMENT", "SYNTHETIC-400",
                    )

                with ThreadPoolExecutor(max_workers=1) as pool:
                    with transaction.atomic(), connection.cursor() as cursor:
                        first = dependency() if dependency_first else self.post(reversal).pk
                        second = self.start_waiting(
                            pool, cursor, (lambda: self.post(reversal)) if dependency_first else dependency,
                        )
                    if dependency_first:
                        with self.assertRaises(TEST_REFUSALS):
                            second.result(timeout=15)
                    else:
                        with self.assertRaises(DatabaseError) as denied:
                            second.result(timeout=15)
                        self.assertEqual(denied.exception.__cause__.sqlstate, "22023")
                self.assertEqual(
                    list(models.PostingDependency.objects.filter(posting=published.posting).values_list("pk", flat=True)),
                    [first] if dependency_first else [],
                )
                self.assertEqual(
                    models.LedgerPosting.objects.filter(reversal_of=published.posting).count(),
                    0 if dependency_first else 1,
                )
                if not dependency_first:
                    with self.assertRaises(DatabaseError) as raw, transaction.atomic():
                        models.PostingDependency.objects.create(
                            posting=published.posting, kind="ALLOCATION", evidence_reference="RAW-AFTER-REVERSAL",
                        )
                    self.assertEqual(raw.exception.__cause__.sqlstate, "22023")

    def test_db05_cutoff_materialization_tracks_commits_and_excludes_later_or_aborted_postings(self):
        first = self.review(self.submit(self.prepare()))
        second = self.review(self.submit(self.prepare()))
        third = self.review(self.submit(self.prepare()))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                posted = self.post(first)
                capturing = self.start_waiting(
                    pool, cursor, lambda: self.setup_function("acc_create_cutoff", self.window.pk),
                )
            cutoff_first = models.AnalysisCutoff.objects.get(pk=capturing.result(timeout=15))

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                cutoff_before_second = models.AnalysisCutoff.objects.get(
                    pk=self.setup_function("acc_create_cutoff", self.window.pk),
                )
                waiting = self.start_waiting(pool, cursor, lambda: self.post(second))
            posted_later = waiting.result(timeout=15)

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                aborted = self.post(third)
                capturing = self.start_waiting(
                    pool, cursor, lambda: self.setup_function("acc_create_cutoff", self.window.pk),
                )
                transaction.set_rollback(True)
            cutoff_last = models.AnalysisCutoff.objects.get(pk=capturing.result(timeout=15))

        for cutoff in (cutoff_first, cutoff_before_second):
            self.assertEqual(list(cutoff.posting_memberships.values_list("posting_id", flat=True)), [posted.posting_id])
            self.assertEqual(cutoff.payable_memberships.count(), 1)
        self.assertEqual(set(cutoff_last.posting_memberships.values_list("posting_id", flat=True)),
                         {posted.posting_id, posted_later.posting_id})
        self.assertEqual(cutoff_last.payable_memberships.count(), 2)
        self.assertFalse(models.PostingReceipt.objects.filter(pk=aborted.pk).exists())
        third.refresh_from_db()
        self.assertEqual(third.status, "APPROVED")
        # Even the owner cannot alter a sealed cutoff through ordinary SQL.
        with self.assertRaises(IntegrityError) as protected, transaction.atomic():
            cutoff_first.posting_memberships.update(posting_id=posted_later.posting_id)
        self.assertEqual(protected.exception.__cause__.sqlstate, "23514")
        later_movement = models.SupplierMovement.objects.get(ledger_line__posting_id=posted_later.posting_id)
        for membership, identity in (
            (cutoff_first.posting_memberships, {"posting_id": posted_later.posting_id}),
            (cutoff_first.payable_memberships, {"movement_id": later_movement.pk}),
        ):
            with self.assertRaises(IntegrityError) as sealed, transaction.atomic():
                membership.create(**identity)
            self.assertEqual(sealed.exception.__cause__.sqlstate, "23514")

        cutoff_count = models.AnalysisCutoff.objects.count()
        # A false snapshot with full GL membership but no AP membership must
        # fail deferred validation too, even if manually sealed.
        with self.assertRaises(IntegrityError) as incomplete:
            with transaction.atomic():
                fake = models.AnalysisCutoff.objects.create(
                    window=self.window, company=self.company, starts_on=self.window.starts_on,
                    ends_on=self.window.ends_on, captured_at=timezone.now(),
                )
                for posting_id in cutoff_last.posting_memberships.values_list("posting_id", flat=True):
                    fake.posting_memberships.create(posting_id=posting_id)
                models.AnalysisCutoff.objects.filter(pk=fake.pk).update(sealed=True)
                self.assertTrue(models.AnalysisCutoff.objects.filter(pk=fake.pk, sealed=True).exists())
        self.assertEqual(incomplete.exception.__cause__.sqlstate, "23514")
        self.assertEqual(models.AnalysisCutoff.objects.count(), cutoff_count)

    def test_ver06_trial_balance_and_two_independent_supplier_records_at_one_cutoff(self):
        from apps.accounting.reporting import report_at_cutoff

        self.preparer.user_permissions.add(self.permission("acc_company"))
        previous_day = date(2026, 12, 1)
        models.AnalysisWindow.objects.create(company=self.company, starts_on=previous_day, ends_on=DAY)
        opening = self.submit(self.prepare(
            entry_date=previous_day, document_date=previous_day, service_date=previous_day,
            accepted_on=previous_day, lines=self.lines("1000.00"),
        ))
        self.post(self.review(opening))
        current = self.post(self.review(self.submit(self.prepare(lines=self.lines("1000.00")))))
        before = self.setup_function("acc_create_cutoff", self.window.pk)
        first = report_at_cutoff(self.preparer, before)
        account_rows = {row.account_code: row for row in first.trial_balance}
        self.assertEqual(set(account_rows), {"T-210", "T-510"})
        self.assertEqual((first.total_debit, first.total_credit), (Decimal("1000.00"), Decimal("1000.00")))
        self.assertEqual(account_rows["T-510"].closing_balance, Decimal("2000.00"))
        self.assertEqual(account_rows["T-210"].closing_balance, Decimal("-2000.00"))
        self.assertTrue(first.matches)
        self.assertEqual(len(first.reconciliation), 1)
        supplier = first.reconciliation[0]
        self.assertEqual(supplier.supplier_id, self.vendor.pk)
        self.assertEqual((supplier.ledger.opening, supplier.ledger.movement, supplier.ledger.balance),
                         (Decimal("1000.00"), Decimal("1000.00"), Decimal("2000.00")))
        self.assertEqual(supplier.ledger, supplier.subledger)

        self.post(self.review(self.submit(self.reversal_for(current))))
        after = self.setup_function("acc_create_cutoff", self.window.pk)
        latest = report_at_cutoff(self.preparer, after)
        self.assertEqual((latest.total_debit, latest.total_credit), (Decimal("2000.00"), Decimal("2000.00")))
        self.assertTrue(latest.matches)
        self.assertEqual(latest.reconciliation[0].ledger.movement, Decimal("0.00"))
        self.assertEqual(latest.reconciliation[0].subledger.balance, Decimal("1000.00"))
        again = report_at_cutoff(self.preparer, before)
        self.assertEqual((again.posting_count, again.trial_balance, again.reconciliation),
                         (first.posting_count, first.trial_balance, first.reconciliation))

    def test_ver06_cutoff_excludes_already_committed_next_window_posting(self):
        from apps.accounting.reporting import report_at_cutoff

        self.preparer.user_permissions.add(self.permission("acc_company"))
        current = self.post(self.review(self.submit(self.prepare(lines=self.lines("100.00")))))
        next_day = self.window.ends_on
        models.AnalysisWindow.objects.create(
            company=self.company, starts_on=next_day, ends_on=next_day + timedelta(days=1),
        )
        next_posted = self.post(self.review(self.submit(self.prepare(
            entry_date=next_day, document_date=next_day, service_date=next_day,
            accepted_on=next_day, lines=self.lines("25.00"),
        ))))
        self.assertTrue(models.LedgerPosting.objects.filter(pk=next_posted.posting_id, entry_date=next_day).exists())
        self.assertCountEqual(
            models.LedgerLine.objects.filter(posting_id=next_posted.posting_id).values_list("side", "amount", "currency"),
            [("DEBIT", Decimal("25.00"), "EGP"), ("CREDIT", Decimal("25.00"), "EGP")],
        )
        cutoff = models.AnalysisCutoff.objects.get(pk=self.setup_function("acc_create_cutoff", self.window.pk))
        self.assertEqual(list(cutoff.posting_memberships.values_list("posting_id", flat=True)), [current.posting_id])
        report = report_at_cutoff(self.preparer, cutoff.pk)
        self.assertEqual((report.total_debit, report.total_credit), (Decimal("100.00"), Decimal("100.00")))
        self.assertTrue(report.matches)

    def test_ver02_cutoff_detects_independent_cent_and_supplier_reference_errors_even_at_equal_total(self):
        from apps.accounting.reporting import report_at_cutoff

        self.preparer.user_permissions.add(self.permission("acc_company"))
        alternate = Party.objects.create(code="S-OTHER", name="Second synthetic AP supplier", identity_kind="EXTERNAL")
        models.SupplierEnrollment.objects.create(company=self.company, party=alternate)
        amount = Decimal("1000.00")
        one = self.post(self.review(self.submit(self.prepare(lines=self.lines(str(amount))))))
        other_reference = "SYNTHETIC-CONTROL-02"
        other_lines = self.lines(str(amount))
        other_lines[1].update(vendor_id=str(alternate.pk), payable_reference=other_reference)
        two = self.post(self.review(self.submit(self.prepare(
            supplier_id=alternate.pk, payable_reference=other_reference, lines=other_lines,
        ))))
        original_cut = self.setup_function("acc_create_cutoff", self.window.pk)
        original = report_at_cutoff(self.preparer, original_cut)
        self.assertTrue(original.matches)

        one_movement = models.SupplierMovement.objects.get(ledger_line__posting=one.posting)
        two_movement = models.SupplierMovement.objects.get(ledger_line__posting=two.posting)
        # A privileged test fixture plants independent records. Normal stale
        # writes are rejected and unauthorised staff never have this capability.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
            models.SupplierMovement.objects.filter(pk=one_movement.pk).update(signed_amount=amount - Decimal("0.01"))
        cent_cut = self.setup_function("acc_create_cutoff", self.window.pk)
        cent = report_at_cutoff(self.preparer, cent_cut)
        self.assertFalse(cent.matches)
        self.assertEqual([row.balance_difference for row in cent.reconciliation if not row.matches], [Decimal("0.01")])

        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
            models.SupplierMovement.objects.filter(pk=one_movement.pk).update(
                signed_amount=amount, supplier=alternate,
            )
            models.SupplierMovement.objects.filter(pk=two_movement.pk).update(supplier=self.vendor)
        swapped_cut = self.setup_function("acc_create_cutoff", self.window.pk)
        swapped = report_at_cutoff(self.preparer, swapped_cut)
        self.assertFalse(swapped.matches)
        self.assertEqual(sum((row.ledger.balance for row in swapped.reconciliation), Decimal("0")), amount * 2)
        self.assertEqual(sum((row.subledger.balance for row in swapped.reconciliation), Decimal("0")), amount * 2)
        self.assertEqual(len([row for row in swapped.reconciliation if not row.matches]), 4)
        self.assertEqual(models.SupplierMovement.objects.get(pk=one_movement.pk).supplier_id, alternate.pk)
        self.assertEqual(models.SupplierMovement.objects.get(pk=two_movement.pk).supplier_id, self.vendor.pk)

    def test_ver02_project_reports_do_not_expose_supplier_or_company_trial_balance_outside_scope(self):
        from apps.accounting.reporting import report_at_cutoff

        self.preparer.user_permissions.add(self.permission("acc_company"))
        self.post(self.review(self.submit(self.prepare())))
        alternate = Party.objects.create(code="S-PROJECT-B", name="Private synthetic supplier", identity_kind="EXTERNAL")
        models.SupplierEnrollment.objects.create(company=self.company, party=alternate)
        outside_node = WorkNode.objects.get(project=self.other_project, code="B-ITEM")
        preparer = self.employee("acc-preparer-b", "OPERATOR", "acc_prepare", project=self.other_project)
        reviewer = self.employee("acc-approver-b", "MANAGER", "acc_review", project=self.other_project)
        publisher = self.employee("acc-publisher-b", "MANAGER", "acc_post", project=self.other_project)
        lines = self.lines("750.00")
        for line in lines:
            line.update(project_id=str(self.other_project.pk))
        lines[0].update(center_id=str(self.other_center.pk), work_node_id=str(outside_node.pk))
        lines[1].update(vendor_id=str(alternate.pk))
        draft = self.prepare(actor=preparer, project_id=self.other_project.pk, supplier_id=alternate.pk, lines=lines)
        approved = self.review(self.submit(draft, actor=preparer), actor=reviewer)
        self.post(approved, actor=publisher)
        cutoff = self.setup_function("acc_create_cutoff", self.window.pk)

        with self.assertRaises(TEST_REFUSALS):
            report_at_cutoff(self.preparer, cutoff)
        with self.assertRaises(TEST_REFUSALS):
            report_at_cutoff(self.preparer, cutoff, project_id=self.other_project.pk)
        visible = report_at_cutoff(self.preparer, cutoff, project_id=self.project.pk)
        self.assertEqual(visible.posting_count, 1)
        self.assertFalse(visible.trial_balance)
        self.assertEqual({row.supplier_id for row in visible.reconciliation}, {self.vendor.pk})
        self.assertEqual(visible.total_debit, Decimal("1000.00"))

    def test_db05_balanced_maximum_line_count_and_side_amount_commit_in_posted_ledger(self):
        max_side = Decimal("100000000000000.00")
        line_amount = "200000000000.00"
        allowed = [line for _ in range(500) for line in self.lines(line_amount)]
        posted = self.post(self.review(self.submit(self.prepare(lines=allowed))))
        self.assertEqual(self.ledger_shape(), (1, 1000, 500, 1))
        lines = models.LedgerLine.objects.filter(posting=posted.posting)
        for side in ("DEBIT", "CREDIT"):
            self.assertEqual(sum(lines.filter(side=side).values_list("amount", flat=True)), max_side)

    def test_ver05_posted_sources_ledger_audit_and_receipt_reject_direct_rewrites(self):
        receipt = self.post(self.review(self.submit(self.prepare())))
        posting = receipt.posting
        source = models.LedgerLine.objects.filter(posting=posting).order_by("position").first().source_line
        for queryset, changes in (
            (models.JournalDraft.objects.filter(pk=posting.journal_id), {"status": "APPROVED"}),
            (models.JournalRevision.objects.filter(pk=posting.revision_id), {"recognition_reason": "Rewritten"}),
            (models.JournalLine.objects.filter(pk=source.pk), {"amount": Decimal("1.00")}),
            (models.LedgerLine.objects.filter(posting=posting), {"amount": Decimal("1.00")}),
            (models.SupplierMovement.objects.filter(ledger_line__posting=posting), {"signed_amount": Decimal("1.00")}),
            (models.PostingReceipt.objects.filter(pk=receipt.pk), {"key": uuid4()}),
            (models.JournalAudit.objects.filter(journal_id=posting.journal_id), {"reason": "Rewritten"}),
        ):
            with self.subTest(model=queryset.model):
                with self.assertRaises(IntegrityError) as changed, transaction.atomic():
                    queryset.update(**changes)
                self.assertEqual(changed.exception.__cause__.sqlstate, "23514")
        self.assertEqual(self.ledger_shape(), (1, 2, 1, 1))

    def test_db04_current_publisher_revocation_and_post_use_same_serialization_in_both_orders(self):
        post_permission = self.permission("acc_post")
        for revoke_first in (True, False):
            with self.subTest(revoke_first=revoke_first):
                publisher = self.employee(f"acc-racing-publisher-{revoke_first}", "MANAGER", "acc_post")
                approved = self.review(self.submit(self.prepare()))
                key = uuid4()

                def revoke():
                    publisher.user_permissions.remove(post_permission)

                def post():
                    return self.post(approved, actor=publisher, key=key)

                with ThreadPoolExecutor(max_workers=1) as pool:
                    with transaction.atomic(), connection.cursor() as cursor:
                        result = revoke() if revoke_first else post()
                        waiting = self.start_waiting(pool, cursor, post if revoke_first else revoke)
                    if revoke_first:
                        with self.assertRaises(PermissionDenied):
                            waiting.result(timeout=15)
                    else:
                        waiting.result(timeout=15)
                approved.refresh_from_db()
                self.assertEqual(approved.status, "APPROVED" if revoke_first else "POSTED")
                effects = models.LedgerPosting.objects.filter(journal=approved)
                self.assertEqual(effects.count(), 0 if revoke_first else 1)
                if not revoke_first:
                    self.assertTrue(models.PostingReceipt.objects.filter(pk=result.pk).exists())
                    with self.assertRaises(PermissionDenied):
                        post()

    def test_ver03_unwitnessed_legacy_approval_keeps_its_history_but_cannot_post(self):
        approved = self.review(self.submit(self.prepare()))
        existing = approved.audit_events.get(event="APPROVED")
        identity = (existing.actor_id, existing.revision_id, existing.occurred_at)
        # The fixture emulates a legitimate audit carried forward from before
        # the evidence marker. The current workflow never downgrades an approval.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
            models.JournalAudit.objects.filter(pk=existing.pk).update(approval_witnessed=False)
        with self.assertRaises(TEST_REFUSALS):
            self.post(approved)
        approved.refresh_from_db()
        existing.refresh_from_db()
        self.assertEqual(approved.status, "APPROVED")
        self.assertEqual((existing.actor_id, existing.revision_id, existing.occurred_at), identity)
        self.assertEqual(self.ledger_shape(), (0, 0, 0, 0))

    def test_ver02_staff_receipt_and_cutoff_follow_current_scope_and_never_use_owner_host(self):
        approved = self.review(self.submit(self.prepare()))
        receipt = self.post(approved)
        cutoff = self.setup_function("acc_create_cutoff", self.window.pk)
        receipt_url = reverse("accounting:receipt", args=[receipt.pk])
        cutoff_url = reverse("accounting:cutoff_detail", args=[cutoff])
        internal = Client()
        internal.force_login(self.preparer)
        self.assertContains(internal.get(receipt_url, HTTP_HOST="localhost"), str(receipt.pk))
        rendered = internal.get(cutoff_url, {"project": self.project.pk}, HTTP_HOST="localhost")
        self.assertContains(rendered, "حركة المشروع")
        self.assertNotContains(rendered, "ميزان المراجعة للشركة")
        listing = internal.get(reverse("accounting:cutoffs"), {"project": self.project.pk}, HTTP_HOST="localhost")
        for page in (listing, rendered):
            self.assertContains(page, "الفترة المحاسبية: من")
            self.assertContains(page, "وقت أخذ اللقطة:")
            self.assertContains(page, "أخذ اللقطة لا يقفل الفترة المحاسبية.")
            self.assertNotContains(page, "حالة الفترة")
        for path in (cutoff_url, receipt_url):
            self.assertEqual(internal.get(path, HTTP_HOST="owner.localhost").status_code, 404)
        stranger = Client()
        stranger.force_login(self.outside)
        self.assertIn(stranger.get(receipt_url, HTTP_HOST="localhost").status_code, (403, 404))
        self.assertIn(stranger.get(cutoff_url, {"project": self.project.pk}, HTTP_HOST="localhost").status_code,
                      (403, 404))

    def test_receipt_links_only_to_posted_full_reversal_in_the_readers_scope(self):
        original = self.post(self.review(self.submit(self.prepare())))
        original_url = reverse("accounting:receipt", args=[original.pk])
        reader = Client()
        reader.force_login(self.employee("acc-receipt-reader", "OPERATOR"))
        label = "إيصال ترحيل العكس الكامل"
        original_row = models.LedgerPosting.objects.values().get(pk=original.posting_id)
        original_receipt_row = models.PostingReceipt.objects.values().get(pk=original.pk)
        self.assertNotContains(reader.get(original_url, HTTP_HOST="localhost"), label)

        pending = self.reversal_for(original)
        self.assertNotContains(reader.get(original_url, HTTP_HOST="localhost"), label)
        reversal = self.post(self.review(self.submit(pending)))
        reversal_url = reverse("accounting:receipt", args=[reversal.pk])
        shape = self.ledger_shape()
        page = reader.get(original_url, HTTP_HOST="localhost")
        self.assertContains(page, label, count=1)
        self.assertContains(page, f'<a href="{reversal_url}"><bdi>{reversal.pk}</bdi></a>', html=True)
        target = reader.get(reversal_url, HTTP_HOST="localhost")
        self.assertContains(target, str(reversal.pk))
        self.assertNotContains(target, label)

        outsider = Client()
        outsider.force_login(self.outside)
        for path in (original_url, reversal_url):
            denied = outsider.get(path, HTTP_HOST="localhost")
            self.assertIn(denied.status_code, (403, 404))
            self.assertNotIn(str(reversal.pk).encode(), denied.content)

        self.assertEqual(models.LedgerPosting.objects.values().get(pk=original.posting_id), original_row)
        self.assertEqual(models.PostingReceipt.objects.values().get(pk=original.pk), original_receipt_row)
        self.assertEqual(self.ledger_shape(), shape)

    def test_project_only_reader_can_open_only_authorized_cutoff_scope_from_landing(self):
        route = reverse("accounting:cutoffs")
        eligible = Client()
        eligible.force_login(self.preparer)
        primary = f"{route}?project={self.project.pk}"

        before = self.ledger_shape()
        landing = eligible.get(route, HTTP_HOST="localhost")
        self.assertContains(landing, "اختر مشروعًا لعرض لقطاته المحاسبية.")
        self.assertContains(landing, f'id="only-project-cutoffs" href="{primary}"')
        self.assertNotContains(landing, "لا توجد لقطات متاحة في هذا النطاق.")
        self.assertNotContains(landing, str(self.other_project.pk))

        selected = eligible.get(primary, HTTP_HOST="localhost")
        self.assertContains(selected, "لا توجد لقطات متاحة في هذا النطاق.")
        self.assertNotContains(selected, "only-project-cutoffs")
        self.assertEqual(eligible.get(primary, HTTP_HOST="owner.localhost").status_code, 404)

        unentitled = self.employee("acc-cutoff-viewless", "VIEWER")
        unentitled.user_permissions.remove(self.permission("acc_view"))
        denied = Client()
        denied.force_login(unentitled)
        self.assertNotContains(denied.get(route, HTTP_HOST="localhost"), primary, status_code=403)

        outside = Client()
        outside.force_login(self.outside)
        self.assertNotContains(outside.get(route, HTTP_HOST="localhost"), str(self.project.pk))
        self.assertEqual(outside.get(primary, HTTP_HOST="localhost").status_code, 404)

        ProjectAccess.objects.create(user=self.preparer, project=self.other_project, role="OPERATOR",
                                     granted_by=self.preparer, granted_at=timezone.now())
        multiple = eligible.get(route, HTTP_HOST="localhost")
        self.assertContains(multiple, "اختر مشروعًا لعرض لقطاته المحاسبية.")
        self.assertNotContains(multiple, "only-project-cutoffs")
        self.assertEqual(self.ledger_shape(), before)

    def test_db04_post_and_scope_state_use_one_order_when_project_archives_or_company_disables(self):
        for target, field, enabled, disabled in (
            (self.project, "status", "ACTIVE", "ARCHIVED"),
            (self.company, "active", True, False),
        ):
            for restrict_first in (True, False):
                with self.subTest(scope=type(target).__name__, restrict_first=restrict_first):
                    approved = self.review(self.submit(self.prepare()))
                    queryset = type(target).objects.filter(pk=target.pk)

                    def restrict():
                        return queryset.update(**{field: disabled})

                    with ThreadPoolExecutor(max_workers=1) as pool:
                        with transaction.atomic(), connection.cursor() as cursor:
                            if restrict_first:
                                self.assertEqual(restrict(), 1)
                                waiting = self.start_waiting(pool, cursor, lambda: self.post(approved))
                            else:
                                receipt = self.post(approved)
                                waiting = self.start_waiting(pool, cursor, restrict)
                        if restrict_first:
                            with self.assertRaises(PermissionDenied):
                                waiting.result(timeout=15)
                        else:
                            self.assertEqual(waiting.result(timeout=15), 1)
                            self.assertTrue(models.PostingReceipt.objects.filter(pk=receipt.pk).exists())

                    approved.refresh_from_db()
                    self.assertEqual(queryset.values_list(field, flat=True).get(), disabled)
                    self.assertEqual(approved.status, "APPROVED" if restrict_first else "POSTED")
                    self.assertEqual(models.LedgerPosting.objects.filter(journal=approved).count(),
                                     0 if restrict_first else 1)
                    queryset.update(**{field: enabled})
