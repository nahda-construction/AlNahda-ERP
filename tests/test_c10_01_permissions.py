"""Synthetic C10-01 acceptance. Each invocation uses the runner's isolated PG18 database."""

import json
import os
import re
import sys
from hashlib import sha256

import django
from django.db import connection, transaction
from psycopg import sql


def require_lab(setup):
    expected = "erp_synthetic" if setup else "c10_web"
    if (os.environ.get("DJANGO_SETTINGS_MODULE") != "config.c10_01_permissions_lab_settings"
            or (os.environ.get("C10_SETUP") == "1") != setup
            or not __debug__):
        raise RuntimeError("Run the isolated lab without Python optimization.")
    django.setup()
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT current_database(), session_user, current_user, host(inet_server_addr())
        """)
        name, login, role, host = cursor.fetchone()
        if (not re.fullmatch(r"erp_c10_[0-9a-f]{12}", name)
                or login != expected or role != expected or host != "127.0.0.1"
                or connection.pg_version // 10000 != 18):
            raise RuntimeError("Wrong database, role, server or version.")
        if not setup:
            print("PASS restricted DB login", login, name, host, connection.pg_version)


@transaction.atomic
def seed(scenario):
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group, Permission
    from django.core.management import call_command
    from django.utils import timezone

    from apps.access_control.models import ProjectAccess
    from apps.access_control.policies import EMPLOYEE_GROUP
    from apps.accounting.models import Account
    from apps.inventory.models import Warehouse
    from apps.projects.models import Party, Project, WorkNode

    users = get_user_model().objects
    assert not users.exists() and not Project.objects.exists()
    call_command("loaddata", "s1_03_demo", verbosity=0)
    # Populated controls exercise comparison of existing rows as well as insertions.
    Account.objects.create(company=Party.objects.get(code="DEMO-COMPANY"), code="C10",
                           name="حساب تجريبي", kind="ASSET", nature="DEBIT")
    Warehouse.objects.create(code="C10", name="مخزن تجريبي")
    projects = {key: Project.objects.get(code=f"DEMO-{key}") for key in "AB"}
    items = {key: WorkNode.objects.get(code=f"{key}-ITEM", project=projects[key]) for key in "AB"}
    names = ["manager", "accountant"]
    if scenario != "pair":
        names.extend(["worker", "assistant"])
    if scenario == "functional":
        names.extend(["deputy", "viewer"])
    employee, _ = Group.objects.get_or_create(name=EMPLOYEE_GROUP)
    actors = {}
    for name in names:
        actor = actors[name] = users.create_user(username=name, password=os.environ["C10_PASSWORD"])
        actor.groups.add(employee)
        roles = ["VIEWER"] if name == "viewer" else ["OPERATOR"]
        if name in ("manager", "deputy"):
            roles.append("MANAGER")
        for project in projects.values():
            for role in roles:
                ProjectAccess.objects.create(user=actor, role=role, project=project,
                                             granted_by=actors["manager"], granted_at=timezone.now())
    assert users.count() == len(names)
    for name, code in (("manager", "perm_matrix_manage"), ("accountant", "acc_view")):
        actors[name].user_permissions.add(Permission.objects.get(
            content_type__app_label="access_control", content_type__model="projectaccess", codename=code,
        ))
    with connection.cursor() as cursor:
        cursor.executemany("INSERT INTO c10.site(code,project_id) VALUES (%s,%s)", [
            (site, projects[site[0]].pk) for site in ("A-01", "A-02", "B-01")
        ])
        cursor.executemany("INSERT INTO c10.task(code,site,node_id) VALUES (%s,%s,%s)", [
            (f"T{i}", site, items[site[0]].pk)
            for i, site in enumerate(["A-01", "A-02", "B-01"] + ["A-01"] * 4, start=1)
        ])
        cursor.execute("INSERT INTO c10.team(code,site) VALUES ('G1','A-01'),('G2','A-01'),('G3','A-02')")
        manager = actors["manager"].pk
        project = projects["A"].pk
        cursor.execute("""
            INSERT INTO c10.mandate(actor,project_id,site,kind) VALUES (%s,%s,NULL,'manager')
        """, [manager, project])
        if scenario != "pair":
            cursor.execute("""
                INSERT INTO c10.mandate(actor,project_id,site,kind) VALUES (%s,%s,'A-01','limited')
            """, [actors["assistant"].pk, project])
        cursor.execute("""
            INSERT INTO c10.grant_source(recipient,project_id,site,issuer) VALUES (%s,%s,'A-01',%s)
        """, [manager, project, manager])
        if scenario == "functional":
            cursor.execute("""
                INSERT INTO c10.mandate(actor,project_id,site,kind) VALUES (%s,%s,NULL,'manager')
            """, [actors["deputy"].pk, project])
            # A site grant alone must never substitute for the native OPERATOR role.
            cursor.execute("""
                INSERT INTO c10.grant_source(recipient,project_id,site,issuer) VALUES (%s,%s,'A-01',%s)
            """, [actors["viewer"].pk, project, manager])


@transaction.atomic
def fingerprint():
    # Compare every public table except the login sessions and native draft writes.
    # Preserve duplicate rows. Include the physical anchor version to catch two
    # toggles of the same marker, which otherwise cancel each other out.
    mutable = {
        "django_session", "test_transactions_testtransaction", "test_transactions_testtransactionline",
        "test_transactions_idempotencyrecord", "test_transactions_auditevent",
    }
    anchor = "access_control_authorization_anchor"
    result = {}
    with connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")
        for table in sorted({row[0] for row in cursor.fetchall()} - mutable):
            projection = sql.SQL("to_jsonb(t)")
            if table == anchor:
                projection = sql.SQL("jsonb_build_array(t.xmin::text, to_jsonb(t))")
            cursor.execute(sql.SQL("SELECT ({})::text FROM public.{} t ORDER BY 1").format(
                projection, sql.Identifier(table),
            ))
            digest = sha256()
            for (row,) in cursor:
                digest.update(row.encode() + b"\n")
            result[table] = [cursor.rowcount, digest.hexdigest()]
    assert result[anchor][0] == 1
    assert {"auth_user_user_permissions", "access_control_projectaccess", "accounting_account",
            "inventory_warehouse", "inventory_stockmovement"} <= result.keys()
    print(json.dumps(result, sort_keys=True))


def functional():
    from decimal import Decimal
    from unittest import TestCase
    from uuid import uuid4

    from django.contrib.auth import get_user_model
    from django.core.exceptions import PermissionDenied, ValidationError

    from apps.access_control.synthetic_c10 import services
    from apps.test_transactions.models import AuditEvent, IdempotencyRecord, TestTransaction, TestTransactionLine

    accounts = {user.username: user for user in get_user_model().objects.all()}
    manager, accountant, worker, assistant, deputy = (
        accounts[name] for name in ("manager", "accountant", "worker", "assistant", "deputy")
    )
    reason = "اختبار أثر المنح للمهمة"

    def preview(op, person="worker", *, actor=manager, scope="A-01", team="", minutes=""):
        return services.preview(actor, {
            "op": op, "person": person, "team": team,
            "scope": scope, "reason": reason, "minutes": minutes,
        })

    def change(*args, **kwargs):
        plan = preview(*args, **kwargs)
        services.apply(kwargs.get("actor", manager), plan["token"])
        if args[0] in {"leave", "disable", "revoke", "cancel"}:
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT op, prior->'record' = (subsequent->'record' || '{"revoked":false}'::jsonb),
                           prior #>> '{record,revoked}', subsequent #>> '{record,revoked}'
                    FROM c10.audit ORDER BY id DESC LIMIT 1
                """)
                assert cursor.fetchone() == (args[0], True, "false", "true")
        return plan

    def refused(fn, *args, **kwargs):
        with TestCase().assertRaises((PermissionDenied, ValidationError)):
            fn(*args, **kwargs)

    def tasks(actor):
        return {task["code"] for task in services.dashboard(actor)["tasks"]}

    def counts():
        return tuple(model.objects.count() for model in (
            TestTransaction, TestTransactionLine, IdempotencyRecord, AuditEvent,
        ))

    def draft(actor, task, key=None, qty="1.25"):
        return services.execute(actor, task, key or str(uuid4()), qty)

    limited = services.dashboard(assistant)
    assert limited["admin"] and not limited["manager"]
    assert set(limited["sites"]) == {"A-01"}
    assert not any(name in str(limited) for name in ("A-02", "B-01", "DEMO-B", "G3"))
    assert not tasks(worker) and not tasks(accountant)
    assert not tasks(accounts["viewer"]) and "viewer" not in limited["people"]
    refused(draft, accounts["viewer"], "T1")
    refused(preview, "delegate", "viewer", minutes="15")
    refused(preview, "grant", "assistant", actor=assistant)
    refused(preview, "grant", "manager")
    refused(preview, "grant", actor=accountant)
    refused(preview, "grant", scope="B-01")
    refused(preview, "grant", actor=assistant, scope="A-02")
    refused(preview, "grant", actor=assistant, scope="DEMO-A")
    refused(preview, "join", "manager", team="G1")
    refused(preview, "join", team="ERP_EMPLOYEE")
    refused(preview, "join", team="G3")
    refused(preview, "join", actor=assistant, team="G1")
    refused(preview, "delegate", actor=assistant, minutes="15")
    refused(preview, "delegate", scope="A-02", minutes="15")
    refused(preview, "delegate", scope="DEMO-A", minutes="15")
    refused(preview, "delegate", minutes="0")
    refused(preview, "acc_post")
    refused(preview, "publish")
    change("join", "manager", actor=deputy, team="G1")
    refused(preview, "enable", "", team="G1")
    change("leave", "manager", actor=deputy, team="G1")

    plan = preview("grant", actor=assistant)
    refused(services.apply, manager, plan["token"])
    refused(services.apply, assistant, plan["token"] + "x")
    assert not tasks(worker)
    services.apply(assistant, plan["token"])
    refused(services.apply, assistant, plan["token"])
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT actor, site, op, reason, prior <> subsequent, at IS NOT NULL
            FROM c10.audit ORDER BY id DESC LIMIT 1
        """)
        assert cursor.fetchone() == (assistant.pk, "A-01", "grant", reason, True, True)
    assert tasks(worker) == {"T1", "T4", "T5", "T6", "T7"}
    assert not tasks(accountant)
    refused(draft, worker, "T2")
    refused(draft, worker, "T3")
    for qty in ("0", "-1", "NaN", "1.23456"):
        refused(draft, worker, "T1", qty=qty)
    assert counts() == (0, 0, 0, 0)

    # Membership changes invalidate an earlier preview of the affected beneficiaries.
    change("join", team="G1")
    stale = preview("enable", "", team="G1")
    change("join", "accountant", team="G1")
    refused(services.apply, manager, stale["token"])
    assert not tasks(accountant)
    impact = change("enable", "", team="G1")
    assert all(any(person in row for row in impact["changes"]) for person in ("worker", "accountant"))
    change("join", team="G2")
    change("enable", "", team="G2")
    assert tasks(accountant) == tasks(worker)
    key = str(uuid4())
    receipt = draft(worker, "T1", key)
    assert not receipt["replay"] and receipt["task"] == "T1" and receipt["site"] == "A-01"
    assert counts() == (1, 1, 1, 1)
    line = TestTransactionLine.objects.select_related("work_node").get()
    assert line.qty == Decimal("1.25") and line.unit_price == line.amount == 0
    assert line.work_node.code == "A-ITEM"
    refused(draft, worker, "T1", key, "2")
    refused(draft, worker, "T1")
    refused(draft, worker, "T4", key)
    refused(draft, accountant, "T1", key)
    change("revoke", actor=assistant)
    assert draft(worker, "T1", key)["replay"]
    change("disable", "", team="G1")
    assert not tasks(accountant)
    assert draft(worker, "T1", key)["reference"] == receipt["reference"]
    change("leave", team="G2")
    assert not tasks(worker)
    refused(draft, worker, "T1", key)
    refused(draft, worker, "T4")
    assert counts() == (1, 1, 1, 1)
    assert TestTransaction.objects.get().document_no == receipt["reference"]

    broad = preview("grant", "accountant", scope="DEMO-A")
    assert "المستقبلية" in broad["warning"] and not tasks(accountant)
    services.apply(manager, broad["token"])
    assert {"T2", "T4"} <= tasks(accountant) and "T3" not in tasks(accountant)
    refused(draft, accountant, "T3")
    assert draft(accountant, "T2")["site"] == "A-02"
    change("revoke", "accountant", scope="DEMO-A")
    assert not tasks(accountant)

    change("delegate", minutes="15")
    assert "T4" in tasks(worker)
    refused(preview, "delegate", minutes="15")
    refused(preview, "delegate", "accountant", actor=worker, minutes="15")
    change("cancel")
    assert not tasks(worker)
    change("delegate", minutes="15")
    assert "T4" in tasks(worker)
    revocation = change("revoke", "manager", actor=deputy)
    assert any("worker" in row for row in revocation["changes"])
    assert not tasks(worker)
    refused(preview, "delegate", "accountant", minutes="15")
    change("grant", "manager", actor=deputy)
    assert "T4" in tasks(manager) and not tasks(worker)
    refused(draft, worker, "T4")
    change("delegate", "deputy", minutes="15")
    assert "T4" in tasks(deputy)
    refused(preview, "revoke", "manager", actor=deputy)
    refused(preview, "delegate", "accountant", actor=deputy, minutes="15")

    change("grant", scope="A-02")
    change("grant", actor=assistant)
    restricted = preview("revoke", actor=assistant)
    visible = " ".join([restricted["summary"], restricted["warning"], *restricted["changes"]])
    assert "A-01" in visible and "A-02" not in visible and not re.search(r"#\d+", visible)
    assert "A-02" not in str(services.dashboard(assistant))
    services.apply(assistant, restricted["token"])
    assert "T4" not in tasks(worker)
    assert counts() == (2, 2, 2, 2)
    print("PASS scopes, preview, independent sources, native drafts, replay, revocation and delegation")


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) == 2 and args[0] == "seed" and args[1] in ("pair", "team", "functional"):
        require_lab(setup=True)
        seed(args[1])
    elif args == ["fingerprint"]:
        require_lab(setup=True)
        fingerprint()
    elif args == ["functional"]:
        require_lab(setup=False)
        functional()
    else:
        raise SystemExit("Use tests/run_c10_01_permissions_lab.sh")
