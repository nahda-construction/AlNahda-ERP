import json

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.utils.dateparse import parse_datetime

from .models import PermissionMatrixAudit


MANAGEMENT_PERMISSION = "perm_matrix_manage"
TOKEN_SALT = "erp-s2-permission-matrix"
PREVIEW_MAX_AGE = 900
EDITABLE_ACTIONS = frozenset({"acc_view", "acc_prepare", "acc_review"})
STALE = "تغيّرت الصلاحية أو التعيين أو النطاق. اطلب معاينة جديدة."


def _execute(command, parameters):
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(command, parameters)
            return json.loads(cursor.fetchone()[0])
    except DatabaseError as exc:
        state = getattr(exc.__cause__, "sqlstate", None)
        if state == "42501":
            raise PermissionDenied from None
        if state == "40001":
            raise ValidationError(STALE) from None
        if state == "23001":
            raise ValidationError("يجب بقاء مدير اعتماد فعّال لكل نطاق متأثر.") from None
        if state == "22023":
            raise ValidationError("التغيير المحدد غير متاح لصلاحيات هذه المصفوفة.") from None
        raise


def _authenticated(actor):
    if not actor.is_authenticated or actor.pk is None:
        raise PermissionDenied
    return actor.pk


def matrix_for(actor):
    return _execute("SELECT public.perm_matrix_list(%s)::text", [_authenticated(actor)])


def preview(actor, *, subject_id, action, operation, reason):
    actor_id = _authenticated(actor)
    reason = reason.strip() if isinstance(reason, str) else ""
    if (
        type(subject_id) is not int or not 0 < subject_id <= 2147483647
        or action not in EDITABLE_ACTIONS or operation not in {"grant", "revoke"}
        or not reason or len(reason) > 500
    ):
        raise ValidationError("حدد الموظف والتغيير المسموح وسبب الخطة.")
    plan = _execute(
        "SELECT public.perm_matrix_preview(%s, %s, %s, %s)::text",
        [actor_id, subject_id, action, operation],
    )
    token = signing.dumps({
        "actor": actor_id, "subject": subject_id, "action": action,
        "operation": operation, "reason": reason, "digest": plan["digest"],
    }, salt=TOKEN_SALT)
    return {"token": token, "before": plan["before"], "after": plan["after"]}


def apply(actor, token):
    actor_id = _authenticated(actor)
    try:
        plan = signing.loads(token, salt=TOKEN_SALT, max_age=PREVIEW_MAX_AGE)
    except signing.BadSignature:
        raise ValidationError(STALE) from None
    if plan["actor"] != actor_id:
        raise PermissionDenied
    row = _execute(
        "SELECT public.perm_matrix_apply(%s, %s, %s, %s, %s, %s)::text",
        [actor_id, plan["subject"], plan["action"], plan["operation"], plan["reason"], plan["digest"]],
    )
    row["occurred_at"] = parse_datetime(row["occurred_at"])
    return PermissionMatrixAudit.from_db(connection.alias, [
        field.attname for field in PermissionMatrixAudit._meta.concrete_fields
    ], [row[field.attname] for field in PermissionMatrixAudit._meta.concrete_fields])
