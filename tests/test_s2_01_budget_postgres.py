from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from psycopg import sql
from psycopg.types.json import Jsonb

from apps.budgets.models import (
    BudgetApproval,
    BudgetAuditEvent,
    BudgetLine,
    BudgetRequest,
    BudgetScope,
    BudgetUnit,
    BudgetVersion,
    CostElement,
)
from apps.budgets.policies import BudgetPermission
from apps.budgets.reads import budget_page
from apps.budgets.services import BudgetCommandError

from .test_s2_01_budget_acceptance import BudgetFixture


# Test only, copied from ops/postgres/s2_01_budget_runtime_grants.sql at c0694c1b4349d8d2927a0a42bbd7d550d3c65138.
# SHA-256 fe880c281604b57438f9ceaed90fb62747d352f6de9c6cf231776df8f7ed2b7e
GRANTS = Path(__file__).resolve().parent / "fixtures" / "s2_01_budget_runtime_grants.sql"


def run_sql(statement, params=None):
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.fetchall() if cursor.description else None


class BudgetRuntimeGrantsTests(BudgetFixture, TestCase):
    def setUp(self):
        self.setup_budget_fixture()
        self.runtime_name = f"s201_runtime_{uuid4().hex}"
        self.runtime_role = sql.Identifier(self.runtime_name)
        run_sql(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(self.runtime_role))
        run_sql(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(self.runtime_role))

    def apply_grants(self):
        grant_script = GRANTS.read_text()
        wrapper = "SELECT set_config('erp.runtime_role', :'runtime_role', true);"
        before, marker, statements = grant_script.partition(wrapper)
        self.assertEqual(marker, wrapper)
        self.assertIn("BEGIN;", before)
        statements, commit, after = statements.rpartition("COMMIT;")
        self.assertEqual(commit, "COMMIT;")
        self.assertFalse(after.strip())
        block, opening, body = statements.partition("DO $budget_grants$")
        self.assertEqual(opening, "DO $budget_grants$")
        self.assertNotIn("DO ", block)
        run_sql("SELECT set_config('erp.runtime_role', %s, true)", [self.runtime_name])
        run_sql(opening + body)

    @contextmanager
    def runtime(self):
        with transaction.atomic():
            run_sql(sql.SQL("SET LOCAL ROLE {}").format(self.runtime_role))
            self.assertEqual(run_sql("SELECT current_user"), [(self.runtime_name,)])
            try:
                yield
            finally:
                run_sql("RESET ROLE")

    def assert_denied(self, statement):
        with self.assertRaises(DatabaseError) as rejected, transaction.atomic():
            run_sql(statement)
        self.assertEqual(rejected.exception.__cause__.sqlstate, "42501")

    def test_cairo_civil_day_begins_at_first_valid_instant_after_spring_gap(self):
        civil_start = run_sql("SELECT public.budget_cairo_start('2027-04-30'::date)")[0][0]
        self.assertEqual(civil_start, datetime(2027, 4, 29, 22, tzinfo=UTC))
        wall_time = civil_start.astimezone(ZoneInfo("Africa/Cairo"))
        self.assertEqual(wall_time.strftime("%Y-%m-%d %H:%M"), "2027-04-30 01:00")

    def test_runtime_can_lock_and_read_but_cannot_mutate_budget_tables(self):
        draft = self.create_draft([self.direct_line("20.00")])
        scope_id = BudgetScope.objects.get(project=self.project).pk
        self.apply_grants()
        with self.runtime():
            self.assertTrue(run_sql("SELECT public.budget_scope_read_lock(%s)", [scope_id])[0][0])
            self.assertTrue(BudgetVersion.objects.filter(pk=draft["id"]).exists())
            self.assertTrue(BudgetAuditEvent.objects.filter(version_id=draft["id"]).exists())
            for model in (BudgetScope, BudgetVersion, BudgetLine, BudgetAuditEvent, BudgetRequest):
                with self.subTest(model=model._meta.label):
                    table = sql.Identifier("public", model._meta.db_table)
                    self.assert_denied(sql.SQL("UPDATE {} SET id = id WHERE false").format(table))
                    self.assert_denied(sql.SQL("DELETE FROM {} WHERE false").format(table))
                    self.assert_denied(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(table))
                    self.assert_denied(sql.SQL("TRUNCATE {}").format(table))
            self.assert_denied("SELECT public.budget_content_digest(NULL, NULL, NULL, NULL)")
            self.assert_denied("SELECT * FROM public.budget_content_rows(NULL)")

    def test_budget_fingerprint_preserves_postgres_jsonb_bytes(self):
        line = self.direct_line("10.00")
        line["estimate"]["source_scope"] = 'أدلة "التقدير" \\سطر'
        draft = self.create_draft([line])
        for version in (draft["id"], uuid4()):
            with self.subTest(version=version):
                old, new = run_sql("""
                    WITH input AS (
                        SELECT %s::uuid AS id, %s::jsonb AS refs, %s::uuid AS basis, 3 AS revision
                    )
                    SELECT encode(sha256(convert_to(jsonb_build_object(
                               'content', public.budget_content(id), 'references', refs,
                               'basis', basis, 'revision', revision
                           )::text, 'UTF8')), 'hex'),
                           public.budget_content_digest(id, refs, basis, revision)
                    FROM input
                """, [version, Jsonb({"note": '"content": null\nمرجع'}), uuid4()])[0]
                self.assertEqual(old, new)

    def test_protected_path_rejects_wrong_claimed_cost_even_within_ceiling(self):
        draft = self.create_draft([self.direct_line("10.00")])
        self.apply_grants()
        version = BudgetVersion.objects.get(pk=draft["id"])
        count = BudgetAuditEvent.objects.filter(version=version).count()
        payload = {
            "version_id": str(version.pk),
            "expected_revision": version.revision,
            "lines": [self.direct_line("290.00", expected_amount="289.99")],
        }
        with self.runtime():
            with self.assertRaises(DatabaseError) as rejected, transaction.atomic():
                run_sql(
                    "SELECT public.budget_write(%s::uuid, %s::bigint, %s, %s, %s, %s::jsonb)",
                    [self.project.pk, self.maker.pk, "EDIT", "runtime-invalid", "1" * 64, Jsonb(payload)],
                )
            # An internal validator must reject the payload after reaching the permitted
            # routine. A permission failure here would not prove that money is rederived.
            cause = rejected.exception.__cause__
            self.assertEqual(cause.sqlstate, "P0001")
            self.assertEqual(cause.diag.message_primary, "BUDGET_AMOUNT_MISMATCH")
        version.refresh_from_db()
        self.assertEqual(version.revision, draft["revision"])
        self.assertEqual(str(version.lines.get().amount), "10.00")
        self.assertEqual(BudgetAuditEvent.objects.filter(version=version).count(), count)


class BudgetAuditAtomicityTests(BudgetFixture, TestCase):
    def setUp(self):
        self.setup_budget_fixture()

    def test_audit_failure_leaves_no_approval_receipt_or_effective_version(self):
        reviewed = self.submit_and_review(self.create_draft([self.direct_line("100.00")]))
        key = str(uuid4())
        run_sql("""
            CREATE FUNCTION public.qa_reject_budget_approval_audit() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.operation = 'APPROVE' THEN
                    RAISE EXCEPTION 'BUDGET_INJECTED_AUDIT_FAILURE';
                END IF;
                RETURN NEW;
            END
            $$;
            CREATE TRIGGER qa_reject_budget_approval_audit
            BEFORE INSERT ON public.budgets_budgetauditevent
            FOR EACH ROW EXECUTE FUNCTION public.qa_reject_budget_approval_audit();
        """)
        with self.assertRaises(BudgetCommandError) as rejected:
            self.approve(reviewed, key=key)
        self.assertEqual(rejected.exception.code, "BUDGET_INJECTED_AUDIT_FAILURE")
        self.assertFalse(BudgetApproval.objects.filter(version_id=reviewed["id"]).exists())
        self.assertFalse(BudgetAuditEvent.objects.filter(request_key=key).exists())
        self.assertFalse(BudgetRequest.objects.filter(request_key=key).exists())
        self.assertEqual(BudgetVersion.objects.get(pk=reviewed["id"]).status, "IN_REVIEW")
        self.assertIsNone(budget_page(self.manager, self.project.pk)["version"])
        run_sql("""
            DROP TRIGGER qa_reject_budget_approval_audit ON public.budgets_budgetauditevent;
            DROP FUNCTION public.qa_reject_budget_approval_audit();
        """)
        self.assertEqual(self.approve(reviewed, key=key)["status"], "APPROVED")


class BudgetConcurrencyTests(BudgetFixture, TransactionTestCase):
    def setUp(self):
        # TransactionTestCase truncates tables between scenarios. Recreate only
        # the reference catalog entries required by these synthetic scenarios.
        for code, label in (
            ("MAT", "Materials"), ("LAB", "Direct labor"), ("SUB", "Subcontracts"),
            ("EQP", "Equipment"), ("LOG", "Logistics"), ("IND", "Indirect"), ("OTHER", "Other"),
        ):
            CostElement.objects.get_or_create(code=code, defaults={"meaning": label})
        for code, label, fractional in (("EA", "Piece", False), ("H", "Hour", True)):
            BudgetUnit.objects.get_or_create(
                code=code, defaults={"meaning": label, "fractional": fractional},
            )
        self.setup_budget_fixture()

    @staticmethod
    def pid():
        return run_sql("SELECT pg_backend_pid()")[0][0]

    def assert_blocked_by(self, waiting_pid, locking_pid):
        self.assertNotEqual(waiting_pid, locking_pid)
        deadline = monotonic() + 1.4
        while monotonic() < deadline:
            if locking_pid in run_sql("SELECT pg_blocking_pids(%s)", [waiting_pid])[0][0]:
                return
            sleep(0.01)
        self.fail(f"PostgreSQL did not report backend {waiting_pid} blocked by {locking_pid}")

    def test_simultaneous_retry_creates_a_single_budget_version_and_audit_event(self):
        key = str(uuid4())
        pids = Queue()

        def create():
            try:
                pids.put(self.pid())
                return self.command("CREATE", key=key)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            # Contend on an existing scope to isolate receipt serialization from
            # the account/projection fixtures used to set up the project.
            self.create_draft()
            with transaction.atomic():
                scope = BudgetScope.objects.select_for_update().get(project=self.project)
                before = scope.versions.count()
                futures = [pool.submit(create) for _ in range(2)]
                workers = {pids.get(timeout=3) for _ in futures}
                self.assertEqual(len(workers | {self.pid()}), 3)
                locking_pid = self.pid()
                deadline = monotonic() + 1.4
                while monotonic() < deadline:
                    if any(locking_pid in run_sql("SELECT pg_blocking_pids(%s)", [pid])[0][0]
                           for pid in workers):
                        break
                    sleep(0.01)
                else:
                    self.fail("Neither PostgreSQL worker waited on the scope lock")
            first, second = [future.result(timeout=5) for future in futures]
        self.assertEqual(first, second)
        self.assertEqual(BudgetVersion.objects.filter(scope=scope).count(), before + 1)
        self.assertEqual(BudgetAuditEvent.objects.filter(scope=scope, request_key=key).count(), 1)
        self.assertEqual(BudgetRequest.objects.filter(scope=scope, request_key=key).count(), 1)

    def test_reader_waits_for_approval_transaction_and_observes_only_committed_release(self):
        draft = self.create_draft([self.direct_line("100.00")])
        reviewed = self.submit_and_review(draft)
        pids = Queue()

        def read():
            try:
                pids.put(self.pid())
                return budget_page(self.manager, self.project.pk)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                approved = self.approve(reviewed)
                reader = pool.submit(read)
                self.assert_blocked_by(pids.get(timeout=3), self.pid())
                self.assertFalse(reader.done())
            page = reader.result(timeout=5)
        self.assertEqual(page["version"]["id"], str(approved["id"]))

    def test_reader_reloads_permissions_after_waiting_for_scope_lock(self):
        self.approve(self.submit_and_review(self.create_draft([self.direct_line("100.00")])))
        pids = Queue()

        def read():
            try:
                pids.put(self.pid())
                return budget_page(self.manager, self.project.pk)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                BudgetScope.objects.select_for_update().get(project=self.project)
                reader = pool.submit(read)
                self.assert_blocked_by(pids.get(timeout=3), self.pid())
                self.manager.user_permissions.remove(self.permission(BudgetPermission.VIEW_APPROVED))
            with self.assertRaises(PermissionDenied):
                reader.result(timeout=5)

    def test_writer_waiting_before_deadline_cannot_cancel_after_effective_boundary(self):
        tomorrow = datetime.now(ZoneInfo("Africa/Cairo")).date() + timedelta(days=1)
        scheduled = self.approve(
            self.submit_and_review(self.create_draft([self.direct_line("100.00")])),
            effective_date=tomorrow,
        )
        pids = Queue()

        def cancel():
            try:
                pids.put(self.pid())
                return self.on_version(
                    "CANCEL_FUTURE", scheduled, {"reason": "Synthetic notice"},
                    actor=self.manager,
                )
            finally:
                connections.close_all()

        # Only the cutoff fixture uses the test migration role. The tested
        # cancellation and subsequent read use their normal service entries.
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                BudgetScope.objects.select_for_update().get(project=self.project)
                boundary = run_sql(
                    """UPDATE public.budgets_budgetapproval
                       SET effective_at = clock_timestamp() + interval '1.5 seconds'
                       WHERE version_id = %s RETURNING effective_at""",
                    [scheduled["id"]],
                )[0][0]
                waiting = pool.submit(cancel)
                self.assert_blocked_by(pids.get(timeout=3), self.pid())
                self.assertLess(run_sql("SELECT clock_timestamp()")[0][0], boundary)
                run_sql("SELECT pg_sleep_until(%s)", [boundary])
            with self.assertRaises(BudgetCommandError) as rejected:
                waiting.result(timeout=5)
        self.assertEqual(rejected.exception.code, "BUDGET_STATUS_CONFLICT")
        page = budget_page(self.manager, self.project.pk)
        self.assertEqual(page["version"]["id"], str(scheduled["id"]))

    def test_outer_rollback_retracts_approval_receipt_audit_and_current_version(self):
        draft = self.create_draft([self.direct_line("100.00")])
        reviewed = self.submit_and_review(draft)
        key = str(uuid4())
        with transaction.atomic():
            self.approve(reviewed, key=key)
            transaction.set_rollback(True)
        self.assertEqual(BudgetVersion.objects.get(pk=draft["id"]).status, "IN_REVIEW")
        self.assertFalse(BudgetAuditEvent.objects.filter(request_key=key).exists())
        self.assertFalse(BudgetRequest.objects.filter(request_key=key).exists())
        self.assertEqual(budget_page(self.manager, self.project.pk)["version"], None)
        self.assertEqual(self.approve(reviewed, key=key)["status"], "APPROVED")
