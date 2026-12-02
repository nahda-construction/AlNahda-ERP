import random
import time
from contextlib import contextmanager
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, connection, transaction
from django.db.models import Q, Sum
from django.db.models.fields.json import KeyTransform
from django.http import Http404
from django.utils import timezone

from apps.projects.models import WorkNode

from .models import BudgetAuditEvent, BudgetLine, BudgetResource, BudgetScope, BudgetVersion, CostElement
from .policies import BudgetPermission, budget_read_permissions, budget_view_permission

ZERO = Decimal("0.00")
PAGE_LIMIT = 100
LOCK_TIMEOUT_MS = 2000
READ_BUDGET_SECONDS = 5

PERMISSIONS = {
    "DRAFT": BudgetPermission.VIEW_DRAFT,
    "IN_REVIEW": BudgetPermission.VIEW_DRAFT,
    "APPROVED": BudgetPermission.VIEW_APPROVED,
    "SCHEDULED": BudgetPermission.VIEW_SCHEDULED,
    "CANCELLED": BudgetPermission.VIEW_CANCELLED,
}


class BudgetReadUnavailable(Exception):
    pass


class BudgetReadConflict(Exception):
    pass


def _validate_page(page, page_size):
    if type(page) is not int or not 1 <= page <= 2_147_483_647:
        raise ValidationError("Invalid page.")
    if type(page_size) is not int or not 1 <= page_size <= PAGE_LIMIT:
        raise ValidationError("Invalid page size.")


def _slice(rows, page, page_size):
    start = (page - 1) * page_size
    return rows[start:start + page_size]


def _authorize(grants, permission):
    if permission not in grants:
        raise PermissionDenied


def _can_read(grants, version, now):
    if version is None:
        return False
    return budget_view_permission(version, now) in grants


def _version_row(version, cutoff, visible_refs):
    approval = getattr(version, "approval", None)
    cancellation = getattr(version, "cancellation", None)
    recorded_approval = approval if approval and approval.decision_at <= cutoff else None
    recorded_cancellation = cancellation if cancellation and cancellation.decision_at <= cutoff else None
    category = "NOT_APPLICABLE"
    if recorded_cancellation and recorded_approval:
        category = "WILL_NOT_TAKE_EFFECT"
    elif recorded_approval:
        category = "SCHEDULED" if approval.effective_at > cutoff else "EFFECTIVE_AT_OR_BEFORE_CUTOFF"
    return {
        "id": str(version.pk),
        "project_id": str(version.project_id),
        "scope_id": str(version.scope_id),
        "number": version.number,
        "status": version.status,
        "temporal_status": category,
        "revision": version.revision,
        "fingerprint": version.fingerprint,
        "decision_at": recorded_approval.decision_at if recorded_approval else None,
        "effective_at": recorded_approval.effective_at if recorded_approval else None,
        "effective_zone": recorded_approval.effective_zone if recorded_approval else None,
        "local_effective_date": recorded_approval.local_effective_date if recorded_approval else None,
        "policy_version": recorded_approval.policy_version if recorded_approval else None,
        "cloned_from_version_id": _visible_ref(version.cloned_from_version_id, visible_refs),
        "based_on_effective_version_id": _visible_ref(version.based_on_effective_version_id, visible_refs),
        "reference_policy_version": version.reference_policy_version,
    }


def _visible_ref(value, visible_refs):
    return _id(value) if value in visible_refs else None


def _visible_versions(grants, versions, now):
    conditions = Q(pk__in=[])
    if BudgetPermission.VIEW_DRAFT in grants:
        conditions |= Q(status__in=["DRAFT", "IN_REVIEW"])
    if BudgetPermission.VIEW_APPROVED in grants:
        conditions |= Q(status="APPROVED", approval__effective_at__lte=now)
    if BudgetPermission.VIEW_SCHEDULED in grants:
        conditions |= Q(status="APPROVED", approval__effective_at__gt=now)
    if BudgetPermission.VIEW_CANCELLED in grants:
        conditions |= Q(status="CANCELLED")
    return versions.filter(conditions)


def _visible_sources(visible, candidates):
    ids = {
        key for candidate in candidates
        for key in (candidate.cloned_from_version_id, candidate.based_on_effective_version_id)
        if key is not None
    }
    return set(visible.filter(pk__in=ids).values_list("pk", flat=True))


def _id(value):
    return str(value) if value is not None else None


def _active_versions(versions, at):
    return versions.filter(
        approval__effective_at__lte=at,
    ).filter(
        Q(cancellation__isnull=True) | Q(cancellation__decision_at__gt=at),
    ).order_by("approval__effective_at", "id")


@contextmanager
def _read_transaction(deadline, *, lock_timeout=False):
    nested = connection.in_atomic_block
    with transaction.atomic(), connection.cursor() as cursor:
        previous = None
        if nested:
            cursor.execute("SELECT current_setting('statement_timeout'), current_setting('lock_timeout')")
            previous = cursor.fetchone()

        def limit_statement(execute, sql, params, many, context):
            remaining = int((deadline - time.monotonic()) * 1000)
            if remaining <= 0:
                raise BudgetReadUnavailable
            context["cursor"].cursor.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                [str(remaining)],
            )
            return execute(sql, params, many, context)

        with connection.execute_wrapper(limit_statement):
            if lock_timeout:
                cursor.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    [str(max(1, min(LOCK_TIMEOUT_MS, int((deadline - time.monotonic()) * 1000))))],
                )
            yield cursor
        if previous is not None:
            cursor.execute(
                "SELECT set_config('statement_timeout', %s, true), set_config('lock_timeout', %s, true)", previous,
            )


def _locked_read(actor, project_id, select, finish=None):
    deadline = time.monotonic() + READ_BUDGET_SECONDS
    for attempt in range(2):
        try:
            with _read_transaction(deadline, lock_timeout=True) as cursor:
                if not budget_read_permissions(actor, project_id).intersection(PERMISSIONS.values()):
                    raise Http404
                cursor.execute("SELECT clock_timestamp()")
                now = cursor.fetchone()[0]
                scope = BudgetScope.objects.filter(project_id=project_id).first()
                if scope is not None:
                    cursor.execute("SELECT public.budget_scope_read_lock(%s)", [scope.pk])
                    # Refresh the baseline pointer after the locked writer commits.
                    scope.refresh_from_db(fields=["original_version"])
                    cursor.execute("SELECT clock_timestamp()")
                    now = cursor.fetchone()[0]
                # Approval and visibility use version metadata. Fetch the full
                # snapshot only when serializing detail for the chosen version.
                versions = (
                    BudgetVersion.objects.filter(scope=scope)
                    .select_related("approval", "cancellation")
                    .defer("reference_snapshot")
                    .annotate(reference_policy_version=KeyTransform("policy_version", "reference_snapshot"))
                )
                # A writer may have delayed lock acquisition. Read the stored
                # grants again after the wait and use one snapshot for this selection.
                grants = budget_read_permissions(actor, project_id)
                result = select(scope, now, versions, grants)
            if finish is None:
                return result
            with _read_transaction(deadline):
                return finish(*result)
        except OperationalError as exc:
            if getattr(exc.__cause__, "sqlstate", None) not in {"55P03", "57014"}:
                raise
            backoff = random.uniform(0.1, 0.25)
            if attempt or time.monotonic() + backoff >= deadline:
                raise BudgetReadUnavailable from None
            time.sleep(backoff)
    raise BudgetReadUnavailable


def _line_totals(rows):
    amounts = {entry["bucket_kind"]: entry["total"] for entry in rows.values("bucket_kind").annotate(total=Sum("amount"))}
    distributed = amounts.get("DISTRIBUTED", ZERO)
    shared = amounts.get("SHARED", ZERO)
    reserve = amounts.get("CONTINGENCY", ZERO)
    base = distributed + shared
    return {
        "distributed_total": distributed,
        "shared_unallocated_total": shared,
        "contingency_total": reserve,
        "economic_budget_total": base + reserve,
        "base_cost_total": base,
    }


def _estimate_parties(estimate):
    dimensions = (estimate or {}).get("dimensions") or {}
    return {dimension.get("party_id") for dimension in dimensions.values() if isinstance(dimension, dict)}


def _reference_payload(version, *, node_id=None, element_id=None, units=(), parties=()):
    snapshot = version.reference_snapshot
    all_nodes = snapshot.get("nodes", {})
    path = []
    ancestor = _id(node_id)
    while ancestor in all_nodes and len(path) < 4:
        node = all_nodes[ancestor]
        path.append(node)
        ancestor = _id(node["parent_id"])
    unit_refs = snapshot.get("units", {})
    party_refs = snapshot.get("parties", {})
    return {
        "nodes": path,
        "cost_element": snapshot.get("elements", {}).get(_id(element_id)),
        "units": {key: unit_refs[key] for unit in units if (key := _id(unit)) in unit_refs},
        "parties": {key: party_refs[key] for party in parties if (key := _id(party)) in party_refs},
    }


def _line_payload(version, line):
    return {
        "id": str(line.id),
        "work_node_id": _id(line.work_node_id),
        "cost_element_id": str(line.cost_element_id),
        "bucket_kind": line.bucket_kind,
        "method": line.method,
        "amount": line.amount,
        "unit_id": _id(line.unit_id),
        "purchase_unit_id": _id(line.purchase_unit_id),
        "estimate": line.estimate,
        "snapshot": _reference_payload(
            version, node_id=line.work_node_id, element_id=line.cost_element_id,
            units=(line.unit_id, line.purchase_unit_id), parties=_estimate_parties(line.estimate),
        ),
        "component_key": line.component_key,
    }


def _line_page(version, page, page_size, work_node_id, cost_element_id):
    all_rows = BudgetLine.objects.filter(version=version)
    rows = all_rows.order_by("bucket_kind", "work_node_id", "cost_element_id", "id")
    if work_node_id is not None:
        rows = rows.filter(work_node_id=work_node_id)
    if cost_element_id is not None:
        rows = rows.filter(cost_element_id=cost_element_id)
    return {
        "items": [_line_payload(version, line) for line in _slice(rows, page, page_size)],
        "total": rows.count(),
        "totals": _line_totals(all_rows),
        "page": page,
        "page_size": page_size,
    }


def budget_page(actor, project_id, version_id=None, *, mode="current", at=None, page=1, page_size=50,
                revision=None, work_node_id=None, cost_element_id=None):
    _validate_page(page, page_size)
    if mode not in {"current", "scheduled", "history"}:
        raise ValidationError("Invalid budget mode.")
    if at is not None and (mode == "scheduled" or not isinstance(at, datetime) or timezone.is_naive(at)):
        raise ValidationError("Invalid historical cutoff.")

    def select(scope, now, versions, grants):
        if at is not None and at > now:
            raise ValidationError("Historical cutoff must not be in the future.")
        cutoff = at or now
        current = _active_versions(versions, cutoff).last()
        first = _active_versions(versions, cutoff).first()
        visible = _visible_versions(grants, versions, now)
        if version_id is not None:
            version = visible.filter(pk=version_id, created_at__lte=cutoff).first()
            if version is None:
                raise Http404
            if at is not None:
                approval = getattr(version, "approval", None)
                cancellation = getattr(version, "cancellation", None)
                if not ((approval and approval.decision_at <= cutoff)
                        or (cancellation and cancellation.decision_at <= cutoff)):
                    raise Http404
        elif mode == "scheduled":
            _authorize(grants, BudgetPermission.VIEW_SCHEDULED)
            version = versions.filter(status="APPROVED", approval__effective_at__gt=now).order_by(
                "approval__effective_at",
            ).first()
        else:
            _authorize(grants, BudgetPermission.VIEW_APPROVED)
            version = current
        if version is None:
            return None, {"version": None, "cutoff": cutoff, "baseline": {}, "items": [], "total": 0}
        if revision is not None and revision != version.revision:
            raise BudgetReadConflict
        if version.status in {"DRAFT", "IN_REVIEW"} and page > 1 and revision is None:
            raise BudgetReadConflict
        original = versions.filter(pk=scope.original_version_id).first() if scope.original_version_id else None
        refs = {"original": original, "first_effective": first, "current": current}
        status = _version_row(version, cutoff, _visible_sources(visible, [version]))
        if status["temporal_status"] == "EFFECTIVE_AT_OR_BEFORE_CUTOFF":
            status["temporal_status"] = "EFFECTIVE" if current and current.pk == version.pk else "SUPERSEDED"
        payload = {
            "version": status,
            "cutoff": cutoff,
            "baseline": {key: str(item.pk) for key, item in refs.items() if _can_read(grants, item, now)},
        }
        if version.status in {"DRAFT", "IN_REVIEW"}:
            return None, {**payload, **_line_page(version, page, page_size, work_node_id, cost_element_id)}
        return version, payload

    def finish(version, payload):
        if version is not None:
            payload.update(_line_page(version, page, page_size, work_node_id, cost_element_id))
        return payload

    return _locked_read(actor, project_id, select, finish)


def budget_resources(actor, project_id, version_id, line_id, *, page=1, page_size=50, revision=None):
    _validate_page(page, page_size)

    def select(scope, now, versions, grants):
        version = versions.filter(pk=version_id).first()
        if not _can_read(grants, version, now):
            raise Http404
        if revision is not None and revision != version.revision:
            raise BudgetReadConflict
        if version.status in {"DRAFT", "IN_REVIEW"} and page > 1 and revision is None:
            raise BudgetReadConflict
        if version.status in {"DRAFT", "IN_REVIEW"}:
            return None, detail(version)
        return version, None

    def detail(version):
        line = BudgetLine.objects.filter(version=version, pk=line_id).first()
        if line is None:
            raise Http404
        rows = BudgetResource.objects.filter(line=line).order_by("position", "id")
        items = list(_slice(rows.values(
            "id", "position", "description", "method", "amount", "unit_id", "purchase_unit_id", "estimate",
        ), page, page_size))
        for item in items:
            item["snapshot"] = _reference_payload(
                version, units=(item["unit_id"], item["purchase_unit_id"]), parties=_estimate_parties(item["estimate"]),
            )
        coverage = list(line.coverage.order_by("component_key", "share_key").values(
            "component_key", "share_key", "category", "contribution", "plan_ref", "material_key", "unit_id",
            "required_quantity", "quantity", "dimensions", "resource_id", "snapshot",
        ))
        for item in coverage:
            evidence = item.pop("snapshot")
            for field in ("resource_fractional", "unit_spec_ref"):
                if field in evidence:
                    item[field] = evidence[field]
            item["snapshot"] = _reference_payload(
                version, units=(item["unit_id"],), parties=_estimate_parties(item),
            )
        return {
            "revision": version.revision,
            "line": _line_payload(version, line),
            "items": items,
            "coverage": coverage,
            "total": rows.count(),
            "page": page,
            "page_size": page_size,
        }

    def finish(version, payload):
        return detail(version) if version is not None else payload

    return _locked_read(actor, project_id, select, finish)


def _compare_rows(version, rows, group_by):
    snapshot = version.reference_snapshot
    nodes = snapshot.get("nodes", {})
    elements = snapshot.get("elements", {})
    if version.status == "DRAFT" and not nodes:
        nodes = {
            str(node["id"]): {**node, "id": str(node["id"]), "parent_id": _id(node["parent_id"])}
            for node in WorkNode.objects.filter(project_id=version.project_id).values(
                "id", "parent_id", "node_type", "code", "name",
            )
        }
    if version.status == "DRAFT" and not elements:
        elements = {
            str(element["id"]): element
            for element in CostElement.objects.filter(pk__in=rows.values("cost_element_id")).values("id", "meaning")
        }
    result = {}
    for row in rows.values(
        "bucket_kind", "work_node_id", "cost_element_id", "amount", "method", "snapshot",
    ):
        node_id = _id(row["work_node_id"])
        element_id = str(row["cost_element_id"])
        path = []
        ancestor = node_id
        while ancestor in nodes and len(path) < 4:
            node = nodes[ancestor]
            path.append((ancestor, node["node_type"], node["code"], node["name"]))
            ancestor = _id(node["parent_id"])
        group = node_id
        if group_by != "line":
            group = next((node[0] for node in path if node[1] == group_by), node_id)
        key = (row["bucket_kind"], group, element_id)
        amount, signatures = result.get(key, (ZERO, []))
        signatures.append((path, row["method"], elements.get(element_id, {}).get("meaning")))
        result[key] = (amount + row["amount"], signatures)
    return result


def _comparison(left, right, page, page_size, group_by):
    left_rows = BudgetLine.objects.filter(version=left)
    right_rows = BudgetLine.objects.filter(version=right)
    old = _compare_rows(left, left_rows, group_by)
    new = _compare_rows(right, right_rows, group_by)
    keys = sorted(old.keys() | new.keys(), key=lambda key: tuple(map(str, key)))
    items = []
    for key in _slice(keys, page, page_size):
        before, before_snapshot = old.get(key, (ZERO, None))
        after, after_snapshot = new.get(key, (ZERO, None))
        items.append({
            "bucket_kind": key[0],
            "work_node_id": key[1],
            "cost_element_id": str(key[2]),
            "before": before,
            "after": after,
            "difference": after - before,
            "structure_changed": (sorted(before_snapshot or [], key=str) != sorted(after_snapshot or [], key=str)),
            "presence": "both" if key in old and key in new else "removed" if key in old else "added",
        })
    a, b = _line_totals(left_rows), _line_totals(right_rows)
    return {
        "items": items,
        "total": len(keys),
        "page": page,
        "page_size": page_size,
        "group_by": group_by,
        "totals": {
            "left": a, "right": b, "delta": {key: b[key] - a[key] for key in a},
            "difference_percent": {
                key: (((b[key] - a[key]) * 100 / a[key]).quantize(Decimal("0.0001"), ROUND_HALF_UP)
                      if a[key] else None)
                for key in a
            },
        },
    }


def compare_budget_versions(actor, project_id, left_id, right_id, *, page=1, page_size=50, group_by="line",
                            left_revision=None, right_revision=None):
    _validate_page(page, page_size)
    if group_by not in {"line", "SCOPE", "ITEM"}:
        raise ValidationError("Invalid comparison grouping.")
    try:
        left_id, right_id = UUID(str(left_id)), UUID(str(right_id))
    except (TypeError, ValueError):
        raise ValidationError("Two valid version IDs are required.") from None

    def select(scope, now, versions, grants):
        _authorize(grants, BudgetPermission.COMPARE)
        visible = _visible_versions(grants, versions, now)
        candidates = {version.pk: version for version in visible.filter(pk__in=[left_id, right_id])}
        left, right = candidates.get(left_id), candidates.get(right_id)
        if left is None or right is None:
            raise Http404
        for version, revision in ((left, left_revision), (right, right_revision)):
            if revision is not None and revision != version.revision:
                raise BudgetReadConflict
            if version.status in {"DRAFT", "IN_REVIEW"} and page > 1 and revision is None:
                raise BudgetReadConflict
        sources = _visible_sources(visible, [left, right])
        payload = {"left": _version_row(left, now, sources), "right": _version_row(right, now, sources),
                   "cutoff": now}
        if any(version.status in {"DRAFT", "IN_REVIEW"} for version in (left, right)):
            return None, {**payload, **_comparison(left, right, page, page_size, group_by)}
        return (left, right), payload

    def finish(pair, payload):
        if pair is not None:
            payload.update(_comparison(*pair, page, page_size, group_by))
        return payload

    return _locked_read(actor, project_id, select, finish)


def budget_audit(actor, project_id, version_id, *, page=1, page_size=50):
    _validate_page(page, page_size)

    def select(scope, now, versions, grants):
        _authorize(grants, BudgetPermission.VIEW_AUDIT)
        visible = _visible_versions(grants, versions, now)
        version = visible.filter(pk=version_id).first()
        if version is None:
            raise Http404
        rows = BudgetAuditEvent.objects.filter(version=version, decision_at__lte=now).order_by("decision_at", "id")
        items = list(_slice(rows.values(
            "operation", "actor_id", "revision", "fingerprint", "reason", "decision_at", "request_key", "details",
        ), page, page_size))
        reference_fields = {"cloned_from_version_id", "previous_basis", "expected_basis"}
        ids = {item["details"][key] for item in items for key in reference_fields if item["details"].get(key)}
        readable = {str(key) for key in visible.filter(pk__in=ids).values_list("pk", flat=True)}
        for item in items:
            item["details"] = {
                key: value for key, value in item["details"].items()
                if key not in reference_fields or value is None or value in readable
            }
        return {"items": items, "total": rows.count(), "page": page, "page_size": page_size}

    return _locked_read(actor, project_id, select)


def budget_versions(actor, project_id, *, page=1, page_size=50):
    _validate_page(page, page_size)

    def select(scope, now, versions, grants):
        rows = _visible_versions(grants, versions, now).order_by("-number")
        current = _active_versions(versions, now).last()
        result = []
        candidates = list(_slice(rows, page, page_size))
        sources = _visible_sources(rows, candidates)
        for version in candidates:
            summary = _version_row(version, now, sources)
            if summary["temporal_status"] == "EFFECTIVE_AT_OR_BEFORE_CUTOFF":
                summary["temporal_status"] = "EFFECTIVE" if current and current.pk == version.pk else "SUPERSEDED"
            result.append(summary)
        return {"items": result, "total": rows.count(), "page": page, "page_size": page_size, "cutoff": now}

    return _locked_read(actor, project_id, select)
