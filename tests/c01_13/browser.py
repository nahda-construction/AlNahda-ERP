"""One disposable cluster per complete acceptance run. Never import product settings from a running office."""

import json
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests import c01_invoice_from_written_receipts_browser as goods
from tests.c01_invoice_from_written_receipts_browser import (
    b1,
    fo,
    purchase,
    runtime_connection,
    staging,
)

from .evidence import register


def service_origin(f):
    """Same OID throughout. Only the unprivileged #88 recorder writes the native receipt."""
    from django.db import connection

    from apps.projects.models import Project
    from apps.purchasing import models as p
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    operator = PurchasingMatchTests.employee(
        "service-record", Project.objects.get(pk=f.project)
    )
    source = p.PurchaseEvidence.objects.create(
        project_id=f.project,
        supplier_id=f.vendors[0],
        identity="SVC",
        route="DIRECT",
        currency="EGP",
        document_reference="SYN-BUY",
    )
    line = p.PurchaseLine.objects.create(
        purchase=source,
        number=1,
        item_code="SV",
        kind="SERVICE",
        work_node_id=f.node,
        quantity=100,
        unit="EA",
        unit_price="12.5000",
    )
    grant = p.SyntheticServiceAcceptanceEntitlement.objects.create(
        project_id=f.project, purchase_line=line, recorder=operator
    )
    connection.close()
    role, secret = "erp_receipt_" + token_hex(5), token_hex(24)
    name = f.db["NAME"]
    interim = name.replace("erp_durable_", "erp_service_receipt_")

    def rename(old, new):
        with runtime_connection(
            f.db | {"NAME": "postgres"}, f.db["USER"], f.db["PASSWORD"]
        ) as c:
            c.autocommit = True
            assert c.execute(
                "SELECT oid FROM pg_database WHERE datname=%s AND datdba=current_user::regrole",
                [old],
            ).fetchone() == (f.scope["oid"],)
            c.execute(
                sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                    sql.Identifier(old), sql.Identifier(new)
                )
            )

    rename(name, interim)
    session = f.db | {"NAME": interim}
    with runtime_connection(session, f.db["USER"], f.db["PASSWORD"]) as c:
        c.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(secret)
            )
        )
        c.execute(
            sql.SQL("""GRANT EXECUTE ON FUNCTION public.purch_service_acceptance_record(
            bigint,uuid,integer,uuid,text,text,text,text,text) TO {}""").format(
                sql.Identifier(role)
            )
        )
    with runtime_connection(session, role, secret) as web:
        receipt = web.execute(
            """SELECT public.purch_service_acceptance_record(%s,%s,%s,%s,
            'SVC-1','50','40','10','Rejected')""",
            [grant.pk, f.project, operator.pk, uuid4()],
        ).fetchone()[0]
    with runtime_connection(session, f.db["USER"], f.db["PASSWORD"]) as c:
        c.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(role)))
        assert c.execute(
            "SELECT count(*) FROM purchasing_supplierinvoice"
        ).fetchone() == (0,)
    rename(interim, name)
    f.svc = (source.pk, receipt["id"])
    print("Service original", f.svc, f.scope["oid"])


def accept_service(f, db):
    purchase_id, row = f.svc
    s = SimpleNamespace(
        task=str(uuid4()), base=f.base, users=f.people, author="accountant"
    )
    s.path = f.base + "evidence/" + s.task + "/"
    db.execute(
        "INSERT INTO d.task VALUES(%s,%s,%s,%s)",
        [s.task, f.project, purchase_id, s.users["buy"].pk],
    )
    for who, perms in {
        "buy": "source_read original record",
        "issue": "source_read original issue",
        "inspect": "source_read original inspect_service",
        "approve": "source_read original accept_service",
        "accountant": "read original create prepare send",
        "manager": "read original return review",
    }.items():
        for right in perms.split():
            db.execute(
                "INSERT INTO d.assignment VALUES(%s,%s,%s,'direct',true)",
                [s.task, s.users[who].pk, right],
            )
    for who, selector, note in [
        ("issue", "#issue", "Prior permit"),
        ("buy", "#record", "Direct purchase"),
        ("inspect", ".inspect_service", "50 / 40 / 10"),
        ("approve", ".accept_service", "R1"),
    ]:
        page = visit(f, s, who, "source/")
        body = None if who == "approve" else b1.pdf(f, f"{purchase_id} {note} EA 12.50")
        b1.command(page, selector, note, body)
    s.source = b1.facts(db, s)
    assert s.source["eligible"] and s.source["rows"][0]["receipts"][0]["row"] == row
    return s


def review(f, s, ref, quantities):
    if hasattr(s, "invoice"):
        del s.invoice
    page = visit(f, s, s.author, "invoice/")
    form = page.locator("#create")
    form.locator("[name=reference]").fill(ref)
    b1.attach(
        form,
        b1.pdf(f, f"{ref} {s.task} {quantities} x " + s.source["rows"][0]["price"]),
    )
    for i, q in enumerate(quantities, 1):
        if q:
            form.locator(f"[name=q{i}]").fill(str(q))
        else:
            form.locator(f"[name=choose{i}]").uncheck()
    form.locator("button").click()
    fo.status(page, "DRAFT")
    s.invoice = page.url.rstrip("/").split("/")[-1]
    if quantities == [40]:
        page.locator("[name=q1]").fill("41")
        page.locator("#prepare button").click()
        expect(page.locator("#send")).to_have_count(0)
        page.locator("[name=q1]").fill("40")
        page.locator("#prepare button").click()
    page.locator("#send button").click()
    expect(page).to_have_url(f.origin + s.base)
    reviewer = visit(f, s, "manager", f"invoice/{s.invoice}/")
    reviewer.locator("#review button").click()
    fo.status(reviewer, "REVIEWED")
    return s.invoice


def run():
    django.setup()
    from django.db import connection

    from apps.projects.models import Project
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    with TemporaryDirectory() as folder:
        f = SimpleNamespace(private=Path(folder))
        purchase.setup(f)
        manager = PurchasingMatchTests.employee(
            "review", Project.objects.get(pk=f.project), "MANAGER"
        )
        manager.set_password(f.password)
        manager.save()
        f.people["manager"] = manager
        f.people["foreign"] = PurchasingMatchTests.employee(
            "foreign", Project.objects.get(code="DEMO-B"), "MANAGER"
        )
        connection.close()

        def owner():
            return runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"])

        with owner() as db:
            db.autocommit = True
            purchase.install(f, db)
        service_origin(f)
        with owner() as db, sync_playwright() as driver:
            db.autocommit = True
            with db.transaction():
                db.execute(Path("tests/c01_13/conversion.sql").read_text())
            f.browser = driver.chromium.launch(
                executable_path=os.environ["FLOW_CHROMIUM"],
                args=[
                    f"--host-resolver-rules=MAP {b1.STAFF} 127.0.0.1, MAP {b1.OWNER} 127.0.0.1",
                    "--no-proxy-server",
                ],
            )
            print("Chromium", f.browser.version)
            with staging(f.env) as (f.origin, f.owner):
                f.pages = {}
                cases = origins(f, db)
            baseline = b1.snapshot(db)
            from .checks import exercise

            exercise(f, db, cases)
            assert b1.snapshot(db) == baseline
            print("PASS public sources unchanged", len(baseline), "tables")
            f.browser.close()


def visit(f, s, actor, path):
    if actor not in f.pages:
        f.pages[actor] = fo.login(f, f.origin, s.users[actor])
    page = f.pages[actor]
    assert page.goto(f.origin + s.path + path).status == 200
    return page


def extra_order(f, db, code):
    task = str(uuid4())
    db.execute(
        """INSERT INTO p11.scope SELECT %s,project,node,route,supplier1,supplier2,
        %s,unit,currency,comparison,binding FROM p11.scope WHERE id=%s""",
        [task, code, f.cases["FORMAL"]],
    )
    db.execute(
        """INSERT INTO p11.assignment(scope,actor,action)
        SELECT %s,actor,action FROM p11.assignment WHERE scope=%s""",
        [task, f.cases["FORMAL"]],
    )
    with runtime_connection(
        f.db, "p11_web", f.env["ERP_PROCUREMENT_PASSWORD"]
    ) as writer:
        last = None

        def act(op, body=None, **data):
            nonlocal last
            actor = f.people["submit" if op == "quote" else op].pk
            last = writer.execute(
                "SELECT p11.act(%s,%s,%s,%s,%s,%s,%s,%s)",
                [
                    json.dumps(f.binding),
                    actor,
                    task,
                    uuid4(),
                    last,
                    op,
                    json.dumps(data),
                    body,
                ],
            ).fetchone()[0]

        act("submit", reference=code, quantity="100")
        for vendor, price in zip(f.vendors, ("150", "120"), strict=True):
            act(
                "quote",
                b1.pdf(f, code + vendor + price),
                reference=code + price,
                supplier=vendor,
                price=price,
            )
        act("approve", reference="PO-" + code, supplier=f.vendors[1])
        for q in ("40", "60"):
            act("receive", b1.pdf(f, code + " EA " + q), reference=code + q, received=q)
            act("inspect", accepted=q, rejected="0", reason="OK")
    return SimpleNamespace(
        task=task,
        base=f.base,
        users=f.people,
        source=b1.facts(db, SimpleNamespace(task=task)),
        path=f.base + "evidence/" + task + "/",
    )


def origins(f, db):
    cases = {}
    s = goods.write_source(f, db)
    register(db, s, "FULL")
    goods.commission(db, s, False)
    goods.prepare(f, db, s, False)
    goods.decide(f, db, s, False)
    db.execute(
        "UPDATE d.assignment SET active=true WHERE task=%s AND actor=%s",
        [s.task, f.people["manager"].pk],
    )
    cases["FULL"] = (s, [s.invoice])
    s = accept_service(f, db)
    register(db, s, "SERVICE")
    cases["SERVICE"] = (
        s,
        [review(f, s, ref, [40]) for ref in ("SVC-INV", "SVC-OTHER")],
    )
    for code in (
        "PART",
        "S1",
        "S2",
        "S3",
        "S4",
        "S1U",
        "NO_GRNI",
        "TAX",
        "NET",
        "STALE",
    ):
        s = extra_order(f, db, code)
        register(db, s, code)
        goods.commission(db, s, False)
        if code == "PART":
            db.execute(
                "INSERT INTO d.assignment SELECT task,%s,action,channel,active FROM d.assignment WHERE task=%s AND actor=%s",
                [f.people["approve"].pk, s.task, f.people["accountant"].pk],
            )
            s.author = "approve"
            docs = [
                review(f, s, code + str(i), qty)
                for i, qty in enumerate(([40, 0], [0, 60], [40, 60]))
            ]
        else:
            docs = [review(f, s, code, [40, 60])]
        cases[code] = (s, docs)
    for code, (s, docs) in cases.items():
        print("B1 REVIEWED", code, s.task, docs)
    return cases


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError
    run()
