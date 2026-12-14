import hashlib
import json

from django.db import DatabaseError, connection, transaction

from .inputs import (
    InvalidBudgetInput,
    normalize_budget_command,
    normalize_budget_reference,
    normalize_request_key,
    normalize_uuid,
)
from .models import BudgetVersion
from .policies import BudgetPermission, budget_membership, budget_view_permission, can_manage_budget_reference


class BudgetCommandError(Exception):
    def __init__(self, code, message="", *, status=400, field_errors=None):
        super().__init__(message or code)
        self.code = code
        self.status = status
        self.field_errors = field_errors


_ACTIONS = {
    "CREATE": BudgetPermission.PREPARE,
    "EDIT": BudgetPermission.PREPARE,
    "REBASE": BudgetPermission.PREPARE,
    "TRANSFER": BudgetPermission.PREPARE,
    "SUBMIT": BudgetPermission.SUBMIT,
    "REVIEW": BudgetPermission.REVIEW,
    "RETURN": BudgetPermission.RETURN,
    "APPROVE": BudgetPermission.APPROVE,
    "CANCEL_DRAFT": BudgetPermission.CANCEL_DRAFT,
    "CANCEL_FUTURE": BudgetPermission.CANCEL_FUTURE,
}
_NOT_FOUND = {
    "BUDGET_NOT_FOUND",
    "BUDGET_PROJECT_NOT_FOUND",
    "BUDGET_SCOPE_NOT_FOUND",
    "BUDGET_VERSION_NOT_FOUND",
}


def _require_membership(actor, project_id, permission):
    membership = budget_membership(actor, project_id, permission)
    if membership is None:
        raise BudgetCommandError("BUDGET_FORBIDDEN", status=403)
    return membership


def _database_error(exc):
    error = exc.__cause__
    sqlstate = getattr(error, "sqlstate", None)
    if sqlstate in {"55P03", "40P01", "40001", "57014"}:
        return BudgetCommandError("BUDGET_TEMPORARY_CONFLICT", status=503)
    if sqlstate == "23505":
        return BudgetCommandError("BUDGET_CONFLICT", status=409)
    if sqlstate in {"22003", "22007", "22008", "22P02", "23502", "23503", "23514"}:
        return BudgetCommandError("BUDGET_INVALID_VALUE")
    if sqlstate != "P0001":
        return None
    message = getattr(getattr(error, "diag", None), "message_primary", None) or ""
    code = message.partition(":")[0]
    if not code.startswith("BUDGET_") or not code.replace("_", "").isalnum() or len(code) > 64:
        return None
    if code in _NOT_FOUND:
        return BudgetCommandError(code, status=404)
    if code.endswith("_CONFLICT"):
        return BudgetCommandError(code, status=409)
    return BudgetCommandError(code)


def _canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _decode_json(value):
    return json.loads(value) if isinstance(value, str) else value



def _visible_receipt(actor, project_id, receipt, cursor):
    keys = ("cloned_from_version_id", "based_on_effective_version_id")
    ids = {receipt[key] for key in keys if receipt.get(key) is not None}
    if not ids:
        return receipt
    cursor.execute("SELECT clock_timestamp()")
    now = cursor.fetchone()[0]
    versions = BudgetVersion.objects.filter(project_id=project_id, pk__in=ids).select_related("approval")
    readable = {
        str(version.pk) for version in versions
        if budget_membership(actor, project_id, budget_view_permission(version, now)) is not None
    }
    return {**receipt, **{key: receipt[key] if str(receipt[key]) in readable else None for key in keys if key in receipt}}


def execute_budget_command(actor, project_id, operation, request_key, payload):
    """Execute one project-scoped action and its durable idempotency receipt."""
    if not isinstance(operation, str) or operation not in _ACTIONS:
        raise BudgetCommandError("BUDGET_INVALID_OPERATION")
    permission = _ACTIONS[operation]
    try:
        project_id = normalize_uuid(project_id, "project_id")
        key = normalize_request_key(request_key)
        data = normalize_budget_command(operation, payload)
    except InvalidBudgetInput as exc:
        raise BudgetCommandError("BUDGET_INVALID_INPUT", str(exc), field_errors=exc.field_errors) from exc

    _require_membership(actor, project_id, permission)
    fingerprint = hashlib.sha256(
        _canonical({
            "project_id": project_id,
            "operation": operation,
            "data": data,
        }).encode("utf-8")
    ).hexdigest()
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT set_config('lock_timeout', '2s', TRUE)")
            cursor.execute(
                "SELECT public.budget_scope_write_lock(%s::uuid, %s)",
                (project_id, operation == "CREATE"),
            )
            scope_id = cursor.fetchone()[0]
            membership = _require_membership(actor, project_id, permission)
            if scope_id is None and operation != "CREATE":
                raise BudgetCommandError("BUDGET_SCOPE_NOT_FOUND", status=404)
            if operation == "CREATE" and data.get("cloned_from_version_id"):
                source = BudgetVersion.objects.filter(
                    project_id=project_id, pk=data["cloned_from_version_id"],
                ).select_related("approval").first()
                cursor.execute("SELECT clock_timestamp()")
                now = cursor.fetchone()[0]
                if source is None or budget_membership(actor, project_id, budget_view_permission(source, now)) is None:
                    raise BudgetCommandError("BUDGET_VERSION_NOT_FOUND", status=404)
            if operation == "REVIEW":
                data["permission_context"] = {
                    "membership_id": str(membership.pk),
                    "role": membership.role,
                    "permission": permission.codename,
                }
            cursor.execute(
                "SELECT public.budget_write(%s::uuid, %s::bigint, %s, %s, %s, %s::jsonb)",
                (project_id, actor.pk, operation, key, fingerprint, _canonical(data)),
            )
            receipt = _decode_json(cursor.fetchone()[0])
            return _visible_receipt(actor, project_id, receipt, cursor)
    except DatabaseError as exc:
        failure = _database_error(exc)
        if failure is None:
            raise
        raise failure from exc


def execute_budget_reference_command(actor, kind, payload):
    """Mutate a controlled cost element or unit reference with an audit event."""
    if kind not in ("COST_ELEMENT", "UNIT"):
        raise BudgetCommandError("BUDGET_INVALID_REFERENCE_KIND")
    if not can_manage_budget_reference(actor):
        raise BudgetCommandError("BUDGET_FORBIDDEN", status=403)
    try:
        data = normalize_budget_reference(payload)
    except InvalidBudgetInput as exc:
        raise BudgetCommandError("BUDGET_INVALID_INPUT", str(exc), field_errors=exc.field_errors) from exc
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT set_config('lock_timeout', '2s', TRUE)")
            if not can_manage_budget_reference(actor):
                raise BudgetCommandError("BUDGET_FORBIDDEN", status=403)
            cursor.execute(
                "SELECT public.budget_reference_write(%s::bigint, %s, %s::jsonb)",
                (actor.pk, kind, _canonical(data)),
            )
            return _decode_json(cursor.fetchone()[0])
    except DatabaseError as exc:
        failure = _database_error(exc)
        if failure is None:
            raise
        raise failure from exc
