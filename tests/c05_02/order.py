"""Commission the unchanged purchase writers, export their certified facts once."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import django
from playwright.sync_api import sync_playwright

from tests.c01_13.browser import (
    b1,
    goods,
    purchase,
    register,
    review,
    runtime_connection,
    staging,
)
from tests.c01_13.checks import call, certify


def issue(f, db):
    task = f.cases["FORMAL"]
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

        act("submit", reference="CB-ORDER", quantity="300")
        for vendor, price in zip(f.vendors, ("150", "120"), strict=True):
            act(
                "quote",
                b1.pdf(f, vendor + " 300 EA " + price),
                reference="Q-" + price,
                supplier=vendor,
                price=price,
            )
        act("approve", reference="CB-PO", supplier=f.vendors[1])
        for qty in ("40", "60"):
            act(
                "receive",
                b1.pdf(f, "CB-PO " + qty),
                reference="REC-" + qty,
                received=qty,
            )
            act("inspect", accepted=qty, rejected="0", reason="OK")
    s = SimpleNamespace(
        task=task, users=f.people, base=f.base, path=f.base + "evidence/" + task + "/"
    )
    s.source = b1.facts(db, s)
    register(db, s, "FULL")
    goods.commission(db, s, False)
    with staging(f.env) as (f.origin, f.owner):
        f.pages = {}
        inv = review(f, s, "CB-INVOICE", [40, 60])
    db.execute("INSERT INTO b2.period VALUES('SYN-N','2026-12-01',true)")
    db.execute(
        "INSERT INTO b2.gate(task,actor) VALUES(%s,%s)", [task, f.people["manager"].pk]
    )
    certify(db, s, inv, 12000)
    preview = call(f, s, inv, "manager")
    assert "hold" not in preview, preview.get("hold")
    seal = preview["seal"]
    result = call(f, s, inv, "manager", seal, uuid4())
    supplier, due = db.execute(
        "SELECT supplier,amount FROM b2.supplier_item WHERE invoice=%s", [inv]
    ).fetchone()
    assert str(supplier) == s.source["supplier"] and due == 12000
    assert b1.facts(db, s) == s.source
    allocated = db.execute(
        "SELECT origin,qty,amount FROM b2.allocation WHERE invoice=%s", [inv]
    ).fetchall()
    assert len(allocated) == 2 and sum(x[2] for x in allocated) == due
    assert result["rule"]["basis"] == s.source
    return dict(
        company=result["rule"]["company"],
        revision=result["revision"],
        review=result["review"],
        task=task,
        basis=s.source,
        invoice=inv,
        stamp=seal,
        due=int(due),
        allocated=allocated,
        receipt=result["receipt"],
        item=str(f.node),
    )


def run():
    root = Path(os.environ["VALUATION_DIR"])
    django.setup()
    from apps.projects.models import Project, WorkNode
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests
    from django.db import connection

    f = SimpleNamespace(private=root)
    purchase.setup(f)
    pk, project, parent, code, name = json.loads((root / "node").read_text())
    assert project == f.project
    f.node = WorkNode.objects.create(
        pk=pk,
        project_id=project,
        parent_id=parent,
        parent_type="SCOPE",
        node_type="ITEM",
        code=code,
        name=name,
    ).pk
    manager = PurchasingMatchTests.employee(
        "review", Project.objects.get(pk=project), "MANAGER"
    )
    manager.set_password(f.password)
    manager.save()
    f.people["manager"] = manager
    connection.close()
    with (
        runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db,
        sync_playwright() as driver,
    ):
        db.autocommit = True
        purchase.install(f, db)
        with db.transaction():
            db.execute(Path("tests/c01_13/conversion.sql").read_text())
        f.browser = driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"],
            args=[
                f"--host-resolver-rules=MAP {b1.STAFF} 127.0.0.1, MAP {b1.OWNER} 127.0.0.1",
                "--no-proxy-server",
            ],
        )
        order = issue(f, db)
        (root / "order").write_text(json.dumps(order, default=str))
        print("CB06/07 order and B2", order["basis"]["rows"][0].keys(), order["due"])
        f.browser.close()


if __name__ == "__main__":
    assert (
        os.environ["DJANGO_SETTINGS_MODULE"] == "config.settings"
        and os.environ["CORRECTION_LAB"] == "1"
    )
    run()
