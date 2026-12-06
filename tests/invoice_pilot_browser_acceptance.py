"""Run via python -m tests.invoice_pilot_browser_acceptance on a fresh synthetic PostgreSQL 18 DB."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from secrets import token_hex
import socket
import subprocess
import sys
from urllib.error import URLError
from urllib.request import urlopen
from time import monotonic, sleep
from unittest.mock import patch

import django
import psycopg
from psycopg import sql
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PILOT = "/employees/purchasing/invoice-pilot/"
GRANTS = (
    "s1_05", "s2_acc_01", "s2_cst_01", "s2_purchasing_match_01",
    "s2_purch_invoice_ready_01", "s2_purch_invoice_approve_01", "s2_purch_atomic_payable",
)


def runtime_connection(database, role, password):
    return psycopg.connect(
        host=database["HOST"], port=database["PORT"], dbname=database["NAME"],
        user=role, password=password,
    )


def provision_runtime(connection, database, role, password):
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
            sql.Identifier(role), sql.Literal(password),
        ))
        for name in GRANTS:
            script = (ROOT / "ops/postgres" / (name + "_runtime_grants.sql")).read_text()
            # The existing grants use only these psql variables and meta-commands.
            # Execute the same SQL via psycopg, without a psql dependency.
            script = script.replace(chr(92) + "set ON_ERROR_STOP on", "")
            script = script.replace("SELECT current_database() AS database_name " + chr(92) + "gset", "")
            script = script.replace(":'runtime_role'", sql.Literal(role).as_string(connection.connection))
            script = script.replace(':"runtime_role"', sql.Identifier(role).as_string(connection.connection))
            script = script.replace(':"database_name"', sql.Identifier(database["NAME"]).as_string(connection.connection))
            try:
                cursor.execute(script)
            except Exception:
                cursor.execute("ROLLBACK")
                raise
    with runtime_connection(database, role, password) as restricted:
        if restricted.execute(
            "SELECT current_user, has_table_privilege(current_user, 'purchasing_supplierinvoice', 'SELECT')"
        ).fetchone() != (role, False):
            raise RuntimeError("The test login must be restricted and lack direct invoice-table access.")


def pin_fixture(connection, database, role, invoice_id, expected_project, signing_key):
    from django.core import signing
    from apps.purchasing.models import AtomicInvoiceRule

    fixture = AtomicInvoiceRule.objects.filter(invoice_id=invoice_id).values(
        "invoice__project_id", "project_id", "rule_version",
    ).first()
    if not fixture or (
        fixture["invoice__project_id"], fixture["project_id"], fixture["rule_version"]
    ) != (expected_project, expected_project, "S2-PURCH-INVOICE-PAYABLE-01/v1"):
        raise ValueError("No exact, enrolled synthetic invoice for the selected project.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT oid FROM pg_database WHERE datname = current_database()")
        oid, = cursor.fetchone()
    return signing.dumps({
        "project": str(expected_project), "invoice": str(invoice_id), "db_oid": oid,
        "database": database["NAME"], "port": str(database["PORT"]), "user": role, "enrolled": True,
    }, key=signing_key, salt="erp.synthetic-invoice-provisioner")


def owner_db(fn):
    """Read/write fixture evidence outside Playwright's event-loop thread."""
    def isolated():
        from django.db import connections
        try:
            return fn()
        finally:
            connections.close_all()

    def run_on_owner_connection():
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(isolated).result()

    return run_on_owner_connection


def login(browser, base, user, password):
    context = browser.new_context()
    page = context.new_page()
    page.goto(base + "/employees/login/?next=" + PILOT)
    page.locator('input[name="username"]').fill(user.username)
    page.locator('input[name="password"]').fill(password)
    page.locator('button[type="submit"]').click()
    page.wait_for_url(base + PILOT)
    return page


def form_data(page, action):
    form = page.locator("form").filter(has=page.locator(f'button[value="{action}"]'))
    payload = {"action": action, "csrfmiddlewaretoken": form.locator('input[name="csrfmiddlewaretoken"]').input_value()}
    if action == "approve":
        payload["evidence"] = form.locator('input[name="evidence"]').input_value()
    return payload


def run():
    if not re.fullmatch(r"erp_invoice_pilot_[a-z0-9_]+", os.environ.get("POSTGRES_DB", "")):
        raise SystemExit("Use a disposable synthetic erp_invoice_pilot_* database only.")
    if os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Use only a locally isolated test PostgreSQL.")
    scenario = os.environ.get("PILOT_SCENARIO", "posting")
    if scenario not in {"posting", "closed", "unenrolled", "wrong-project", "stale"}:
        raise SystemExit("PILOT_SCENARIO must be posting, closed, stale, wrong-project, or unenrolled.")
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    django.setup()
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection
    from django.urls import Resolver404, resolve
    from django.contrib.sessions.models import Session
    from django.utils import timezone
    from apps.purchasing.invoice_pilot import NoAtomicResult, _approve
    from apps.accounting import models as acc
    from apps.access_control.models import ProjectAccess
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    for urlconf in ("config.urls", "config.owner_urls"):
        try:
            resolve(PILOT, urlconf=urlconf)
        except Resolver404:
            pass
        else:
            raise AssertionError("The pilot must not appear in normal/internal or owner routing.")
    if connection.pg_version // 10000 != 18:
        raise SystemExit("Use PostgreSQL 18 for this synthetic test.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT host(inet_server_addr()), inet_server_port()")
        if cursor.fetchone() != ("127.0.0.1", int(settings.DATABASES["default"]["PORT"])):
            raise SystemExit("The test database identity must match the configured loopback endpoint.")
    if Project.objects.exists():
        raise SystemExit("Use a freshly migrated synthetic database with no existing projects.")
    call_command("loaddata", "s1_03_demo", verbosity=0)
    fixture = AtomicInvoicePayableTests()
    fixture.setUp()
    line, _, config = fixture.build(enroll=scenario != "unenrolled")
    account_reader = fixture.case.permission("acc_view")
    fixture.manager.user_permissions.add(account_reader)
    approver = fixture.employee("pilot-no-acc-view", fixture.project, role="MANAGER")
    password = token_hex(12)
    for user in (fixture.operator, fixture.manager, approver, fixture.other):
        user.set_password(password)
        user.save(update_fields=["password"])

    @owner_db
    def effects():
        return tuple(model.objects.count() for model in (
            purch.SupplierInvoiceApproval, acc.LedgerPosting, acc.PostingReceipt,
            acc.SupplierMovement, StockMovement,
        ))

    @owner_db
    def matches():
        return list(purch.MatchDecision.objects.values_list("pk", "actor_id", "checked_at"))

    @owner_db
    def close_period():
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.acc_close_company_window(%s)", [config["window"].pk])

    @owner_db
    def refresh_net_evidence():
        fixture.net(line.invoice, "1000.00", revision=2)

    @owner_db
    def ledger_evidence():
        return (
            acc.PostingReceipt.objects.get().pk,
            list(acc.LedgerLine.objects.order_by("position").values_list("side", "account_id", "amount")),
            acc.SupplierMovement.objects.get().signed_amount,
            purch.SupplierInvoiceApproval.objects.get().approver_id,
            acc.JournalAudit.objects.filter(actor=approver, event="APPROVED").exists(),
        )

    role, runtime_password = "erp_pilot_" + token_hex(5), token_hex(16)
    database = settings.DATABASES["default"]
    provision_runtime(connection, database, role, runtime_password)
    chosen_project = fixture.project.pk
    if scenario == "wrong-project":
        foreign = ProjectAccess.objects.filter(user=fixture.other).first().project
        assert foreign.pk != fixture.project.pk
        ProjectAccess.objects.create(project=foreign, user=fixture.manager,
                                     role=ProjectAccess.Role.MANAGER, active=True, granted_at=timezone.now(),
                                     granted_by=fixture.manager)
        assert ProjectAccess.objects.filter(user=fixture.manager, project_id__in=[chosen_project, foreign.pk]).count() == 2
        chosen_project = foreign.pk
    signing_key = token_hex(48)
    try:
        manifest = pin_fixture(connection, database, role, line.invoice_id, chosen_project, signing_key)
    except ValueError:
        assert scenario in {"wrong-project", "unenrolled"}
        assert effects() == (0, 0, 0, 0, 0)
        print("PASS (owner-side preflight, not browser): wrong-project or unenrolled fixture blocked before HTTP binding.")
        return
    assert scenario not in {"wrong-project", "unenrolled"}
    if scenario == "posting":
        marker = "synthetic-atomic-rollback"
        def response_without_receipt(*args, **kwargs):
            Session.objects.create(session_key=marker, session_data="", expire_date=timezone.now())
            return {"approved": True, "approval": {"invoice_id": str(line.invoice_id)}}
        with patch("apps.purchasing.invoice_pilot.approve_invoice", side_effect=response_without_receipt):
            try:
                _approve(fixture.manager, line.invoice_id, "f" * 64)
            except NoAtomicResult:
                pass
            else:
                raise AssertionError("Approval without a receipt must raise inside the transaction.")
        assert not Session.objects.filter(session_key=marker).exists()
        print("PASS (fault injection, not browser): approval-only result rolls back transaction.")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    with subprocess.Popen(
        [sys.executable, "-m", "gunicorn", "--no-control-socket", "--bind", f"127.0.0.1:{port}", "config.wsgi"],
        env=os.environ | {
            "DJANGO_SETTINGS_MODULE": "config.invoice_pilot_settings",
            "DJANGO_SECRET_KEY": signing_key,
            "POSTGRES_USER": role, "POSTGRES_PASSWORD": runtime_password,
            "ERP_INVOICE_PILOT_MANIFEST": manifest,
        },
    ) as server:
        try:
            deadline = monotonic() + 15
            while True:
                try:
                    with urlopen(base + "/healthz/", timeout=1) as health:
                        assert health.status == 200
                    break
                except (URLError, TimeoutError):
                    if server.poll() is not None or monotonic() >= deadline:
                        raise
                    sleep(0.1)

            with sync_playwright() as playwright:
                executable = os.environ.get("PILOT_CHROMIUM")
                browser = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
                assert browser.new_page().goto(base + PILOT).status == 404
                before_get = matches()
                operator = login(browser, base, fixture.operator, password)
                manager = login(browser, base, fixture.manager, password)
                no_receipt = login(browser, base, approver, password)
                outsider_context = browser.new_context()
                outsider = outsider_context.new_page()
                outsider.goto(base + "/employees/login/?next=" + PILOT)
                outsider.locator('input[name="username"]').fill(fixture.other.username)
                outsider.locator('input[name="password"]').fill(password)
                with outsider.expect_response(lambda resp: resp.url == base + PILOT) as denied:
                    outsider.locator('button[type="submit"]').click()
                assert denied.value.status == 404
                outsider_context.close()
                operator.reload()
                assert before_get == matches() and effects() == (0, 0, 0, 0, 0)
                expect(operator.locator('button[value="approve"]')).to_have_count(0)
                assert operator.request.post(base + PILOT, form={"action": "prepare"}).status == 403
                attempted = form_data(operator, "prepare") | {"invoice_id": str(line.invoice_id)}
                assert operator.request.post(base + PILOT, form=attempted).status == 404
                assert matches() == before_get
                operator.locator('button[value="prepare"]').click()
                expect(operator.get_by_role("status")).to_contain_text("مستوفاة")
                assert effects() == (0, 0, 0, 0, 0)

                manager.locator('button[value="prepare"]').click()
                no_receipt.locator('button[value="prepare"]').click()
                original = form_data(manager, "approve")
                operator_attempt = form_data(operator, "prepare") | {
                    "action": "approve", "evidence": original["evidence"],
                }
                assert operator.request.post(base + PILOT, form=operator_attempt).status == 404
                crossed = form_data(no_receipt, "approve") | {"evidence": original["evidence"]}
                assert no_receipt.request.post(base + PILOT, form=crossed).status == 400
                assert effects() == (0, 0, 0, 0, 0)

                if scenario in {"closed", "stale"}:
                    close_period() if scenario == "closed" else refresh_net_evidence()
                    with manager.expect_response(lambda resp: resp.url == base + PILOT) as blocked:
                        manager.locator('button[value="approve"]').click()
                    assert blocked.value.status == 409
                    expect(manager.get_by_role("status")).not_to_contain_text("حُفظ")
                    assert effects() == (0, 0, 0, 0, 0)
                    print(f"PASS: {scenario} after display prevents all financial effects.")
                    return

                # First posting with a manager who lacks ACC_VIEW. Status is visible; receipt isn't.
                no_receipt.locator('button[value="approve"]').click()
                expect(no_receipt.get_by_role("status")).to_contain_text("حُفظ الاعتماد وقيد الذمة معًا")
                expect(no_receipt.get_by_role("link", name="عرض إيصال القيد")).to_have_count(0)
                receipt_id, lines, amount, manager_id, witnessed = ledger_evidence()
                assert str(receipt_id) not in no_receipt.content()

                manager.locator('button[value="approve"]').click()
                expect(manager.get_by_role("link", name="عرض إيصال القيد")).to_be_visible()
                href = manager.get_by_role("link", name="عرض إيصال القيد").get_attribute("href")
                assert str(receipt_id) in href
                assert manager.goto(base + href).status == 200
                replay = manager.request.post(base + PILOT, form=original)
                assert replay.ok and str(receipt_id) in replay.text()
                assert effects() == (1, 1, 1, 1, 0)
                assert lines == [("DEBIT", config["expense"].pk, 1000), ("CREDIT", config["payable"].pk, 1000)]
                assert no_receipt.goto(base + href).status in {403, 404}
                assert amount == 1000 and manager_id == approver.pk and witnessed
                browser.close()
        finally:
            server.terminate()
    print("PASS: Chromium, PostgreSQL 18 restricted login, atomic posting, receipt isolation, replay, and inert GET.")


if __name__ == "__main__":
    run()
