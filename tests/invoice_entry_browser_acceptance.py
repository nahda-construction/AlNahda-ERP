"""Prove the synthetic browser-only entry on PostgreSQL 18 and real Chromium."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import os
import re
import socket
import subprocess
import sys
from secrets import token_hex
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection

PAGE = "/employees/purchasing/invoice-entry/"
QUEUE = PAGE + "review/"
SCENARIOS = {"ready", "hold"}
FUNCTIONS = (
    "purch_entry_sources(uuid,integer)", "purch_entry_read(uuid,integer,uuid)",
    "purch_entry_queue(uuid,integer)", "purch_entry_create(uuid,integer,uuid,uuid,text,text,text,text,text)",
)
INPUTS = ("acceptance", "supplier_reference", "quantity", "price", "net", "document", "replay_key", "csrfmiddlewaretoken")


def provision(connection, db, role, password):
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
            sql.Identifier(role), sql.Literal(password),
        ))
        name = sql.Identifier(role)
        cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db["NAME"]), name))
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(name))
        cursor.execute(sql.SQL("""
            GRANT SELECT ON public.auth_user, public.auth_group, public.auth_user_groups TO {};
            GRANT UPDATE(last_login,password) ON public.auth_user TO {};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};
        """).format(name, name, name))
        for function in FUNCTIONS:
            cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION public." + function + " TO {}").format(name))
    with runtime_connection(db, role, password) as restricted:
        row = restricted.execute("""
            SELECT current_user, has_table_privilege(current_user, 'purchasing_supplierinvoice', 'SELECT,INSERT'),
                   has_table_privilege(current_user, 'purchasing_invoiceline', 'SELECT,INSERT'),
                   has_table_privilege(current_user, 'purchasing_invoicenetevidence','SELECT,INSERT'),
                   has_table_privilege(current_user, 'purchasing_syntheticinvoiceentry','SELECT,INSERT'),
                   has_function_privilege(current_user, 'public.purch_approve_invoice(uuid,integer,text)', 'EXECUTE')
        """).fetchone()
        assert row == (role, False, False, False, False, False), row


def login(browser, host, employee, password, path=PAGE, *, use_next=True):
    context = browser.new_context()
    page = context.new_page()
    page.goto(host + "/employees/login/" + ("?next=" + path if use_next else ""))
    page.locator('input[name="username"]').fill(employee.username)
    page.locator('input[name="password"]').fill(password)
    page.locator('button[type="submit"]').click()
    page.wait_for_url(host + path)
    return page


def competing_browser_submissions(page, db, role, project_id, form):
    # Observe both writers waiting at PostgreSQL's project row before release.
    locked = Event()

    def release_after_observing_writers():
        with runtime_connection(db, db["USER"], db["PASSWORD"]) as gate:
            gate.execute("SELECT id FROM public.projects_project WHERE id=%s FOR UPDATE", [project_id])
            locked.set()
            with runtime_connection(db, db["USER"], db["PASSWORD"]) as observer:
                observer.autocommit = True
                end = monotonic() + 10
                while monotonic() < end:
                    if observer.execute(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND usename=%s "
                        "AND state='active' AND wait_event_type='Lock' AND query LIKE "
                        "'SELECT public.purch_entry_create(%%'",
                        [role],
                    ).fetchone()[0] == 2:
                        return
                    sleep(0.05)
                raise AssertionError("Did not observe two competing entry writes before releasing the project row.")

    with ThreadPoolExecutor(max_workers=1) as pool:
        observer = pool.submit(release_after_observing_writers)
        if not locked.wait(timeout=3):
            observer.result()
            raise AssertionError("Could not lock the disposable project row.")
        responses = page.evaluate(
            """payload => Promise.all([0, 1].map(async () => {
                const result = await fetch(location.href, {
                    method: "POST", body: new URLSearchParams(payload)
                });
                return {status: result.status, url: result.url, redirected: result.redirected};
            }))""", form,
        )
        observer.result()
    assert responses[0] == responses[1], responses
    assert responses[0]["status"] == 200 and responses[0]["redirected"], responses
    return responses[0]["url"]


def run():
    if (
        not re.fullmatch(r"erp_invoice_entry_[a-z0-9_]+", os.environ.get("POSTGRES_DB", ""))
        or os.environ.get("POSTGRES_HOST") != "127.0.0.1"
    ):
        raise SystemExit("Use a disposable synthetic PostgreSQL database on loopback.")
    scenario = os.environ.get("ENTRY_SCENARIO", "ready")
    if scenario not in SCENARIOS:
        raise SystemExit("ENTRY_SCENARIO must be ready or hold.")
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    django.setup()
    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.urls import Resolver404, resolve

    from apps.accounting import models as acc
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project
    from apps.purchasing import models as purch
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    for urls in ("config.urls", "config.owner_urls", "config.invoice_pilot_urls"):
        for path in (PAGE, QUEUE, PAGE + "start/"):
            try:
                resolve(path, urlconf=urls)
            except Resolver404:
                pass
            else:
                raise AssertionError("Synthetic entry route leaked into a default or different pilot.")
    db = settings.DATABASES["default"]
    pg_version = connection.pg_version
    assert pg_version // 10000 == 18
    with connection.cursor() as cursor:
        cursor.execute("SELECT host(inet_server_addr()), inet_server_port(), oid FROM pg_database WHERE datname=current_database()")
        host, pgport, oid = cursor.fetchone()
    assert (host, pgport) == ("127.0.0.1", int(db["PORT"]))
    assert not Project.objects.exists()
    call_command("loaddata", "s1_03_demo", verbosity=0)
    fixture = PurchasingMatchTests()
    fixture.setUp()
    source = fixture.purchase(route="DIRECT", kind="SERVICE")
    acceptance = fixture.receipt(source, 80 if scenario == "ready" else 70)
    other_source = fixture.purchase(route="DIRECT", kind="SERVICE", project=fixture.other_project)
    foreign = fixture.receipt(other_source, 80)
    manager = fixture.employee("entry-manager", fixture.project, role="MANAGER")
    same_scope_operator = fixture.employee("entry-other-operator", fixture.project)
    password = token_hex(16)
    employees = (fixture.operator, manager, fixture.other, same_scope_operator)
    for employee in employees:
        employee.set_password(password)
        employee.save(update_fields=["password"])

    @owner_db
    def record_counts():
        return tuple(model.objects.count() for model in (
            purch.SupplierInvoice, purch.InvoiceLine, purch.InvoiceNetEvidence, purch.SyntheticInvoiceEntry,
            purch.SupplierInvoiceApproval, purch.AtomicInvoiceRule, purch.AtomicInvoicePosting,
            acc.JournalDraft, acc.LedgerPosting, acc.SupplierMovement, acc.PostingReceipt, StockMovement,
        ))

    @owner_db
    def check_draft():
        row = purch.SyntheticInvoiceEntry.objects.get()
        evidence = purch.InvoiceNetEvidence.objects.get()
        line = purch.InvoiceLine.objects.get()
        assert line.invoice_id == evidence.invoice_id == row.invoice_id
        assert line.purchase_line_id == source.pk and row.receipt_line_id == acceptance.pk
        assert line.quantity == 80 and str(line.unit_price) == "12.5000"
        assert evidence.reference == "SYN-INVOICE-DOC-1"
        assert row.preparer_id == evidence.prepared_by_id == fixture.operator.pk
        assert not purch.PurchaseEvidence.objects.filter(route="FORMAL").exists()
        assert purch.MatchAllocation.objects.filter(receipt_line_id=acceptance.pk).count() == int(scenario == "ready")

    assert record_counts() == (0,) * 12
    role, runtime_password = "erp_entry_" + token_hex(5), token_hex(16)
    provision(connection, db, role, runtime_password)
    key = token_hex(48)
    scope = signing.dumps({"project": str(fixture.project.pk), "oid": oid, "database": db["NAME"],
                           "role": role, "port": db["PORT"]}, key=key, salt="erp.synthetic-invoice-entry")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    host = f"http://127.0.0.1:{port}"
    with subprocess.Popen(
        [sys.executable, "-m", "gunicorn", "--no-control-socket", "--workers", "2", "--bind", f"127.0.0.1:{port}", "config.wsgi"],
        env=os.environ | {"DJANGO_SETTINGS_MODULE": "config.invoice_entry_settings", "DJANGO_SECRET_KEY": key,
                          "POSTGRES_USER": role, "POSTGRES_PASSWORD": runtime_password, "ERP_INVOICE_ENTRY_SCOPE": scope},
    ) as server:
        try:
            deadline = monotonic() + 20
            while True:
                try:
                    with urlopen(host + "/healthz/", timeout=1) as health:
                        assert health.status == 200
                    break
                except (URLError, TimeoutError):
                    if server.poll() is not None or monotonic() >= deadline:
                        raise
                    sleep(0.1)

            with sync_playwright() as playwright:
                chromium = os.environ.get("ENTRY_CHROMIUM")
                browser = playwright.chromium.launch(**({"executable_path": chromium} if chromium else {}))
                assert browser.new_page().goto(host + PAGE).status == 404
                operator = login(browser, host, fixture.operator, password, use_next=False)
                reviewer = login(browser, host, manager, password, QUEUE, use_next=False)
                other = login(browser, host, fixture.other, password)
                coworker = login(browser, host, same_scope_operator, password)
                assert operator.get_by_label("رقم فاتورة المورد").input_value() == ""
                assert reviewer.get_by_text("لا توجد فواتير في الاختبار بعد.").count() == 1
                assert record_counts() == (0,) * 12
                expect(operator.locator(f'option[value="{foreign.pk}"]')).to_have_count(0)
                operator.locator('[name=acceptance]').select_option(str(acceptance.pk))
                for name, value in {
                    "supplier_reference": "SYN-2026-001", "quantity": "80", "price": "12.5000",
                    "net": "1000.00", "document": "SYN-INVOICE-DOC-1",
                }.items():
                    operator.locator(f"[name={name}]").fill(value)
                request = {name: operator.locator(f'[name="{name}"]').input_value() for name in INPUTS}
                assert operator.request.post(host + PAGE, form={"acceptance": str(acceptance.pk)}).status == 403
                for bad in (
                    {"net": "999.99"}, {"quantity": "80.00001"}, {"acceptance": str(foreign.pk)},
                    {"document": ""}, {"action": "approve"},
                ):
                    assert operator.request.post(host + PAGE, form=request | bad).status == 400
                assert record_counts() == (0,) * 12

                if scenario == "ready":
                    operator.goto(competing_browser_submissions(operator, db, role, fixture.project.pk, request))
                    print("PASS: two simultaneous restricted browser submissions returned one draft.")
                else:
                    operator.get_by_role("button", name="حفظ الفاتورة للمراجعة").click()
                status = "جاهزة للمراجعة" if scenario == "ready" else "محفوظة وموقوفة للمراجعة"
                expect(operator.get_by_role("status")).to_have_text(status)
                detail = operator.url
                operator.reload()
                expect(operator.get_by_role("status")).to_have_text(status)
                check_draft()
                assert record_counts() == (1, 1, 1, 1) + (0,) * 8

                reviewer.reload()
                reviewer.get_by_role("link", name="SYN-2026-001").click()
                expect(reviewer.get_by_role("status")).to_have_text(status)
                if scenario == "hold":
                    expect(reviewer.get_by_text("الكمية المقبولة المتاحة لا تكفي.")).to_have_count(1)
                assert reviewer.url == detail and reviewer.get_by_role("button").count() == 0
                assert reviewer.goto(host + PAGE).status == 404
                assert other.goto(detail).status == 404 and coworker.goto(detail).status == 404
                assert coworker.goto(host + QUEUE).status == 404
                replay = operator.request.post(host + PAGE, form=request)
                assert replay.status == 200 and replay.url == detail
                for bad in ({"document": "different"}, {"replay_key": str(uuid4())}):
                    assert operator.request.post(host + PAGE, form=request | bad).status == 400
                assert record_counts() == (1, 1, 1, 1) + (0,) * 8
                print(f"PASS {scenario}: Chromium {browser.version}, PostgreSQL {pg_version}, "
                      "restricted runtime, one browser-entered draft and zero financial effects")
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    run()
