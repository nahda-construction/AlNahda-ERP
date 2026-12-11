"""Server-side commissioning. Only the isolated URLConf loads this package."""
import json
from contextlib import contextmanager

import psycopg
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404
from django.shortcuts import get_object_or_404

from apps.access_control.policies import Action
from apps.inventory.models import StockIssue, StockLocationBalance
from apps.test_transactions.services import eligible_work_nodes, require_project


def verify(cursor, role):
    cursor.execute("""
        SELECT current_database(), d.oid, current_user, session_user, host(inet_server_addr()),
               current_setting('server_version_num')::int / 10000,
               r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolbypassrls OR r.rolreplication
                 OR d.datdba=r.oid OR has_schema_privilege('public','CREATE')
                 OR EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
                 OR EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace AND relowner=r.oid)
                 OR has_any_column_privilege('public.inventory_stockissue','INSERT')
                 OR has_any_column_privilege('public.inventory_stockissueline','INSERT')
                 OR has_any_column_privilege('public.su_request','INSERT,UPDATE')
                 OR (current_user='su_writer' AND (
                     has_any_column_privilege('public.inventory_stockissue','UPDATE')
                     OR has_any_column_privilege('public.inventory_stockmovement','INSERT')
                     OR has_any_column_privilege('public.inventory_stocklocationbalance','UPDATE')
                     OR has_any_column_privilege('public.test_transactions_auditevent','INSERT'))),
               has_function_privilege('public.su_draft(uuid,jsonb,integer,uuid,uuid,uuid,uuid[],numeric[])','EXECUTE')
        FROM pg_database d, pg_roles r WHERE datname=current_database() AND r.rolname=current_user
    """)
    scope = settings.SU_SCOPE
    if cursor.fetchone() != (scope["database"], scope["oid"], role, role, "127.0.0.1", 18, False, role == "su_writer"):
        raise Http404


@contextmanager
def writer():
    db = settings.DATABASES["default"]
    with psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"],
                         user="su_writer", password=settings.SU_WRITER_PASSWORD, connect_timeout=3) as conn:
        with conn.cursor() as cursor:
            verify(cursor, "su_writer")
            yield cursor


def commission():
    scope = settings.SU_SCOPE
    with connection.cursor() as cursor:
        verify(cursor, "su_review")
        cursor.execute("""
            SELECT 1 FROM public.su_scope
            WHERE db_oid=%s AND nonce=%s AND expires>clock_timestamp() AND project=%s
            AND node=%s AND employee=%s AND manager=%s AND pins=%s::jsonb
        """, [scope[k] for k in ("oid", "nonce", "project", "node", "employee", "manager", "pins_json")])
        if not cursor.fetchone():
            raise Http404
    return scope


def access(actor, project_id):
    s = commission()
    if str(project_id) != s["project"] or actor.pk not in (s["employee"], s["manager"]):
        raise Http404
    manager = actor.pk == s["manager"]
    action = Action.APPROVE_TEST_STOCK_ISSUE if manager else Action.CREATE_TEST_DRAFT
    try:
        project = require_project(actor, project_id, action, for_write=True)
    except (PermissionDenied, ValidationError):
        raise Http404 from None
    node = get_object_or_404(eligible_work_nodes(project_id), pk=s["node"])
    pins = json.loads(s["pins_json"])
    balances = StockLocationBalance.objects.filter(
        pk__in=pins.keys(), stock_state="AVAILABLE", pool__project=project,
        pool__scope_type="PROJECT_STOCK", pool__status="ACTIVE",
        pool__material__active=True, pool__owner__active=True, warehouse__active=True,
    ).select_related("warehouse", "pool__material").order_by("pk")
    rows = {b.pk: b for b in balances}
    if not rows or {str(b.pk): list(map(str, (b.pool_id, b.pool.owner_id, b.pool.material_id, b.warehouse_id)))
                    for b in rows.values()} != pins:
        raise Http404
    return dict(project=project, node=node, manager=manager, balances=rows)


def visible(actor, project_id):
    try:
        access(actor, project_id)
    except Http404:
        return False
    return True


def scoped_issues(ctx, issue_id=None):
    with connection.cursor() as cursor:
        cursor.execute("SELECT issue, balances, quantities FROM public.su_request" +
                       (" WHERE issue=%s" if issue_id else ""), [issue_id] if issue_id else [])
        manifests = {pk: list(zip(ids, qtys, strict=True)) for pk, ids, qtys in cursor.fetchall()}
    issues = StockIssue.objects.filter(
        pk__in=manifests, project=ctx["project"], work_node=ctx["node"],
        created_by_id=settings.SU_SCOPE["employee"], status__in=("DRAFT", "APPROVED"),
    ).order_by("document_no").prefetch_related("lines__movements")
    for issue in issues:
        lines = sorted(issue.lines.all(), key=lambda line: line.line_no)
        if (not lines or issue.document_no != f"SU-{issue.pk}"
                or [(line.balance_id, line.qty) for line in lines] != manifests[issue.pk]
                or any(line.balance_id not in ctx["balances"] or line.line_no != n
                       for n, line in enumerate(lines, 1))):
            continue
        for line in lines:
            line.source = ctx["balances"][line.balance_id]
        issue.rows = lines
        yield issue


def lookup(ctx, issue_id):
    issue = next(scoped_issues(ctx, issue_id), None)
    if issue is None:
        raise Http404
    return issue
