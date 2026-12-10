"""Default-off staging projection of one commissioned synthetic record."""
import json

from django.conf import settings
from django.core import signing
from django.db import DatabaseError, connection
from django.http import HttpResponseNotFound
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.access_control.policies import is_internal_employee


def _unavailable():
    return HttpResponseNotFound("معاينة الاستلام غير متاحة.",content_type="text/plain; charset=utf-8")


@never_cache
@require_safe
def show_goods_receipt(request):
    if (
        not getattr(settings,"ERP_STAGING_GOODS_RECEIPT_PREVIEW",False)
        or request.get_host().split(":",1)[0]!="staff-progress.localhost"
        or not request.is_secure()
        or request.META.get("REMOTE_ADDR")!="127.0.0.1"
        or request.GET
        or not is_internal_employee(request.user)
    ):
        return _unavailable()
    token=settings.ERP_STAGING_GOODS_RECEIPT_TOKEN
    try:
        scope=signing.loads(token,key=settings.SECRET_KEY,salt="erp.goods-receipt-preview.synthetic",
                            max_age=1800,fallback_keys=[])
        if scope["employee"]!=request.user.pk:
            return _unavailable()
    except (KeyError,signing.BadSignature):
        return _unavailable()
    try:
        with connection.cursor() as cur:
            cur.execute("""
               SELECT d.oid,current_database(),session_user,host(inet_server_addr()),
                      inet_server_port(),current_setting('server_version_num')::int/10000
               FROM pg_database d WHERE d.datname=current_database()
            """)
            if cur.fetchone()!=(scope["oid"],scope["database"],scope["role"],"127.0.0.1",scope["port"],18):
                return _unavailable()
            cur.execute("SELECT goods_witness_test.read_preview(%s,%s)::text",(token,request.user.pk))
            result=cur.fetchone()[0]
    except DatabaseError as exc:
        if getattr(exc.__cause__,"sqlstate",None) in {"42501","42883","3F000"}:
            return _unavailable()
        raise
    if result is None:
        return _unavailable()
    from ._direct_purchase_journey import build_goods_receipt_followup_summary

    receipt=json.loads(result)
    return render(request,"purchasing/goods_receipt_preview.html",{
        "receipt":receipt,
        "followup_summary":build_goods_receipt_followup_summary(receipt),
    })
