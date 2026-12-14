"""Synthetic library and independent contract bill. Setup only."""

import os
from pathlib import Path
import django
from psycopg import sql
from .settings import TM_SETUP, db

if __name__ != "__main__" or not TM_SETUP or not __debug__:
    raise SystemExit
django.setup()
from django.db import connection, transaction
from django.utils.timezone import now
from apps.contracts.models import ContractRevision, ContractComponent
from apps.access_control.models import ProjectAccess
from apps.projects.models import WorkNode
from tests.test_s2_01_budget_acceptance import BudgetFixture
from .domain import raw

with transaction.atomic(), connection.cursor() as c:
    b = BudgetFixture()
    b.setup_budget_fixture()
    outsider = b.account("excluded", "OPERATOR", [])
    for u in [b.manager, b.maker, outsider]:
        u.set_password(os.environ["TM_PASSWORD"])
        u.save(update_fields=["password"])
    c.execute(
        sql.SQL("CREATE ROLE tm_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["TM_DB_SECRET"])
        )
    )
    c.execute(
        sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(
            sql.Identifier(db["NAME"])
        )
    )
    c.execute(Path(__file__).with_name("schema.sql").read_text())
    c.execute(
        "INSERT INTO tm_template VALUES(1,%s,now()),(2,NULL,NULL)", [b.manager.pk]
    )
    for v in [1, 2]:
        for i in "123":
            c.execute(
                "INSERT INTO tm_leaf VALUES(%s,%s,%s,'م²')",
                [v, i, f"تشطيب {i} إصدار {v}"],
            )
    for project in (b.project, b.other_project):
        if project == b.other_project:
            ProjectAccess.objects.create(
                project=project,
                user=b.maker,
                role="OPERATOR",
                granted_by=b.manager,
                granted_at=now(),
            )
        parent = WorkNode.objects.get(project=project, node_type="SCOPE")
        c.execute("INSERT INTO tm_scope VALUES(%s,%s)", [project.pk, parent.pk])
        c.execute("INSERT INTO tm_right VALUES(%s,%s,'copy')", [project.pk, b.maker.pk])
    c.execute(
        "INSERT INTO tm_right VALUES(%s,%s,'library')", [b.project.pk, b.manager.pk]
    )
    rev = ContractRevision.objects.get(contract__project=b.project)
    cert = dict(
        project=str(b.project.pk),
        owner=str(b.project.owner_party_id),
        currency="EGP",
        contract=str(rev.contract_id),
        revision=str(rev.pk),
        start=rev.valid_from.isoformat(),
        lines={},
    )
    for code, method, terms, unit, quantity in [
        ("E1", "UNIT_PRICE", dict(unit_price=100), "م²", 100),
        ("E2", "LUMP_SUM", dict(stage_amount=3000), "%", 100),
    ]:
        comp = ContractComponent.objects.create(
            revision=rev, component_code=code, name=code, pricing_method=method, **terms
        )
        cert["lines"][code] = dict(
            id=code,
            version=1,
            component=str(comp.pk),
            unit=unit,
            limit=quantity,
            method=method,
            **terms,
        )
    rev.status = "APPROVED"
    rev.approved_by = b.manager
    rev.approved_at = now()
    rev.save()
    cert.update(
        approved=rev.approved_at.isoformat(),
        by=b.manager.pk,
        service=str(rev.components.get(component_code="MGMT").pk),
    )
    c.execute("INSERT INTO tm_source VALUES(%s,%s)", [b.project.pk, raw(cert)])
