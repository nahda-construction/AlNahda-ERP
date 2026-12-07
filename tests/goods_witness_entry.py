"""Local experimental entry point for a single synthetic GOODS witness."""

from json import loads

from django.core import signing
from django.core.exceptions import PermissionDenied
from psycopg.types.json import Jsonb

from apps.access_control.policies import is_internal_employee


SALT = "erp.tests.goods-witness.v1"
MAX_AGE_SECONDS = 120


def record_goods_witness(runtime, *, token, actor, source):
    try:
        permit = signing.loads(token, salt=SALT, max_age=MAX_AGE_SECONDS, fallback_keys=[])
    except signing.BadSignature:
        raise PermissionDenied("Invalid or expired synthetic admission") from None
    if not is_internal_employee(actor) or (actor.pk, actor.username) != (permit["actor"], permit["username"]):
        raise PermissionDenied("Employee is outside synthetic admission")
    result, = runtime.execute(
        "SELECT goods_witness_test.record(%s, %s, %s)::text",
        (token, actor.pk, Jsonb(source)),
    ).fetchone()
    return loads(result)
