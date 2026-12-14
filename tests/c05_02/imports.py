"""One-way analysis snapshot. Independent companies never feed the ETC packet."""

import json
import os
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from django.contrib.auth.models import User
from django.db import transaction, IntegrityError
from django.utils.timezone import now
from apps.inventory.models import (
    StockIssue,
    StockIssueLine,
    StockMovement,
    ValuationPool,
    StockLocationBalance,
    Warehouse,
)
from apps.inventory.services import approve_stock_issue, post_opening_stock
from apps.projects.models import Project, WorkNode, Party
from tests.test_s1_07_inventory_constraints import create_material
from .service import check, serial, query, digest


def cement(manager):
    mat = create_material("CEMENT")
    vendors = {
        code: Party.objects.create(code=code, name=code, identity_kind="EXTERNAL")
        for code in ("SUP-1", "SUP-2")
    }
    maker = User.objects.get(username="operator")
    for code, items in (("DEMO-A", ("CR-A", "CR-B")), ("DEMO-B", ("B-ITEM", "CB-B2"))):
        project = Project.objects.get(code=code)
        if code == "DEMO-B":
            WorkNode.objects.create(
                project=project,
                parent=WorkNode.objects.get(project=project, code="B-SCOPE"),
                parent_type="SCOPE",
                node_type="ITEM",
                code=items[1],
                name="بند ثان",
            )
        pool = ValuationPool.objects.create(
            scope_type=ValuationPool.ScopeType.PROJECT_STOCK,
            project=project,
            owner=project.owner_party,
            material=mat,
        )
        for i, (target, qty, vendor) in enumerate(
            [(0, 2 if code == "DEMO-A" else 4, "SUP-1"), (1, 3, "SUP-2"), (0, 1, "")]
        ):
            node = WorkNode.objects.get(project=project, code=items[target])
            ref = f"CB-{code}-{i}"
            warehouse = Warehouse.objects.create(code=ref, name=ref)
            balance = StockLocationBalance.objects.create(
                pool=pool, warehouse=warehouse
            )
            opening = post_opening_stock(balance_id=balance.pk, quantity=Decimal(qty))
            # Independent synthetic valuation and source-allocation slip for this lot.
            slip = dict(
                document=ref,
                opening=str(opening.pk),
                balance=str(balance.pk),
                material=str(mat.pk),
                project=str(project.pk),
                owner=str(pool.owner_id),
                node=str(node.pk),
                quantity=qty,
                unit_piastres=10000,
                version=1,
                day=f"2026-11-{10 + i:02}",
                standard=("STD-01", "STD-02")[target],
                certified_by=manager.pk,
            )
            if vendor:
                slip["allocation"] = dict(
                    party=str(vendors[vendor].pk), quantity=qty, code=vendor
                )
            issue = StockIssue.objects.create(
                project=project, work_node=node, document_no=ref, created_by=maker
            )
            line = StockIssueLine.objects.create(
                issue=issue, balance=balance, line_no=1, qty=Decimal(qty)
            )
            approve_stock_issue(actor=manager, project_id=project.pk, issue_id=issue.pk)
            issue.refresh_from_db()
            move = StockMovement.objects.get(
                issue_line=line,
                balance=balance,
                event_kind=StockMovement.EventKind.ISSUE,
            )
            assert (
                issue.approved_by_id == manager.pk
                and issue.work_node_id == node.pk
                and -move.signed_qty == opening.signed_qty == qty
            )
            yield dict(
                key=str(move.pk),
                receipt=str(issue.pk),
                at=issue.approved_at.isoformat(),
                proof=digest(serial(slip)),
                project=code,
                item=node.code,
                day=slip["day"],
                version=1,
                slip=slip,
                batch="NOV",
                amount=str(-move.signed_qty * slip["unit_piastres"] / 100),
                material=mat.code,
                vendor=slip.get("allocation", {}).get("code", ""),
                standard=slip["standard"],
            )


def read(kind):
    folder = Path(os.environ["VALUATION_DIR"])
    raw = (folder / kind).read_bytes()
    check(digest(raw) == (folder / (kind + ".sha")).read_text())
    return json.loads(raw)


def through(kind, cut):
    # Technical decisions bear the real lab clock. Other samples are dated documents.
    return (
        datetime.fromisoformat(cut).date()
        if kind == "assignment"
        else date(2026, 12, 31)
    )


def validate(kind, r, project, cut):
    if kind == "stock":
        slip = r["slip"]
        check(
            r["proof"] == digest(serial(slip))
            and slip["project"] == str(project.pk)
            and slip["owner"] == str(project.owner_party_id)
            and r["day"] == slip["day"]
            and slip["standard"] == r["standard"]
            and r["project"] == project.code
            and Decimal(r["amount"]) * 100 == slip["quantity"] * slip["unit_piastres"]
        )
        lot = slip.get("allocation")
        check(r["vendor"] == (lot["code"] if lot else ""))
        if lot:
            check(
                lot["quantity"] == slip["quantity"]
                and Party.objects.filter(
                    pk=lot["party"], code=r["vendor"], active=True
                ).exists()
            )
    elif kind == "assignment":
        term = r["term"]
        check(
            all(
                term[k] == r[k]
                for k in (
                    "origin",
                    "contract",
                    "project",
                    "party",
                    "unit",
                    "item",
                    "proof",
                )
            )
            and term["assignment"] == r["key"]
            and term["cut"] == cut
            and term["version"]
            and term["approved_by"]
            and r["project"] == str(project.pk)
            and sum(Decimal(x["quantity"]) for x in r["pairs"])
            == Decimal(r["executed"])
            and Decimal(r["remaining"])
            == Decimal(r["capacity"]) - Decimal(r["executed"])
            and Decimal(r["amount"]) == Decimal(r["remaining"]) * term["unit_price"]
        )
    else:
        check(
            kind in ("wage", "fleet")
            and r["batch"] == "DEC"
            and r["day"].startswith("2026-12-")
            and project.code == {"PA": "DEMO-A", "PB": "DEMO-B"}[r["project"]]
        )

    if kind == "wage":
        check(r["cycle"] == "DEC-2026/" + r["receipt"] and r["day"] == "2026-12-31")
    check(
        r["receipt"]
        and r["proof"]
        and r["version"]
        and datetime.fromisoformat(r["at"]) <= datetime.fromisoformat(cut)
        and date.fromisoformat(r["day"]) <= through(kind, cut)
    )


def save_fact(kind, r, project, cut):
    validate(kind, r, project, cut)
    identity = "/".join((kind, r["batch"], str(r["key"])))
    cents = Decimal(r["amount"]) * 100
    check(cents == int(cents) and cents > 0)
    packet = dict(
        origin=identity,
        scope=str(project.pk),
        owner=str(project.owner_party_id),
        project=project.code,
        company=kind,
        source=r,
        amount=int(cents),
        cut=cut,
        through=through(kind, cut).isoformat(),
    )
    raw = serial(packet)
    query(
        "INSERT INTO cb_fact(project,origin,body,stamp) VALUES (%s,%s,%s,%s)",
        [project.pk, identity, raw, digest(raw)],
    )


def duplicate(kind, r, project, cut):
    try:
        with transaction.atomic():
            save_fact(kind, r, project, cut)
    except IntegrityError as exc:
        assert exc.__cause__.sqlstate == "23505"
    else:
        raise AssertionError("duplicate source")


def publish_analysis():
    manager = User.objects.get(username="manager")
    with transaction.atomic(durable=True):
        issues = list(cement(manager))
    store_analysis(manager, issues)


@transaction.atomic
def store_analysis(manager, issues):
    cut = now().isoformat()
    for r in issues:
        if not r["vendor"]:
            try:
                validate(
                    "stock",
                    r | dict(vendor="SUP-1"),
                    Project.objects.get(code=r["project"]),
                    cut,
                )
            except ValueError:
                pass
            else:
                raise AssertionError("unsupported vendor attribution")
        save_fact("stock", r, Project.objects.get(code=r["project"]), cut)
    for kind in ("wage", "fleet"):
        rows = read(kind)
        assert len({(r["proof"], r["receipt"], r["at"]) for r in rows}) == 1
        for r in rows:
            # Synthetic access mapping only. No equivalence of companies or cost nodes.
            scope = {"PA": "DEMO-A", "PB": "DEMO-B"}[r["project"]]
            project = Project.objects.get(code=scope)
            save_fact(kind, r, project, cut)
            duplicate(kind, r, project, cut)
            for bad in (
                r | dict(project="PB" if scope == "DEMO-A" else "PA"),
                r | dict(receipt=""),
                r | dict(day="2027-01-01"),
            ):
                try:
                    validate(kind, bad, project, cut)
                except ValueError:
                    continue
                raise AssertionError("wrong allocation, receipt or cycle")
    (r,) = read("assignment")
    project = Project.objects.get(pk=r["project"], code="DEMO-A")
    # Explicit lab term on the exact issued assignment, not a rate from the technical writer.
    term = dict(
        origin=r["origin"],
        contract=r["contract"],
        assignment=r["key"],
        proof=r["proof"],
        party=r["party"],
        item=r["item"],
        project=r["project"],
        unit=r["unit"],
        version="LAB-1",
        unit_price=100,
        approved_by=manager.pk,
        cut=cut,
    )
    balance = Decimal(r["capacity"]) - Decimal(r["executed"])
    r.update(
        term=term, remaining=str(balance), amount=str(balance * term["unit_price"])
    )
    for bad in (
        r | dict(term=term | dict(origin="other")),
        r | dict(executed="20"),
        r | dict(at="2099-01-01T00:00:00+00:00"),
    ):
        try:
            validate("assignment", bad, project, cut)
        except ValueError:
            continue
        raise AssertionError("unproved term or cutoff")
    save_fact("assignment", r, project, cut)
    duplicate("assignment", r, project, cut)
    print(
        "Verified movement receipts, cost keys and distinct assignment balance", balance
    )
