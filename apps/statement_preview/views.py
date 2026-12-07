from django.conf import settings
from django.core import signing
from django.db import connection
from django.http import HttpResponseNotFound
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.access_control.policies import is_internal_employee

from .fixtures import PROJECT, SAMPLES
from .preview import HeldStatement, preview_fixed_csv


def allowed(request):
    if (
        not getattr(settings,"ERP_STAGING_STATEMENT_PREVIEW",False)
        or request.get_host().split(":",1)[0]!="staff-progress.localhost"
        or not request.is_secure()
        or request.META.get("REMOTE_ADDR")!="127.0.0.1"
        or request.GET
        or not request.user.is_authenticated
        or request.user.pk!=settings.ERP_STAGING_STATEMENT_PREVIEW_ACCOUNTANT
        or settings.ERP_STAGING_STATEMENT_PREVIEW_PROJECT!=PROJECT
        or not is_internal_employee(request.user)
    ):
        return False
    try:
        signing.loads(settings.ERP_STAGING_STATEMENT_PREVIEW_TOKEN,key=settings.SECRET_KEY,
                      salt="erp.statement-preview.synthetic",max_age=3600,fallback_keys=[])
    except signing.BadSignature:
        return False
    db=settings.DATABASES["default"]
    with connection.cursor() as cursor:
        cursor.execute("""
          SELECT d.oid,current_database(),session_user,host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::integer/10000
          FROM pg_database d WHERE d.datname=current_database()
        """)
        return cursor.fetchone()==(
            settings.ERP_STAGING_STATEMENT_PREVIEW_OID,db["NAME"],db["USER"],"127.0.0.1",int(db["PORT"]),18,
        )


@never_cache
@require_safe
def show(request, statement_id=None):
    if not allowed(request) or (statement_id is not None and statement_id not in SAMPLES):
        return HttpResponseNotFound("هذه المعاينة غير متاحة.",content_type="text/plain; charset=utf-8")
    if statement_id is None:
        return render(request,"statement_preview/index.html",{"sample_ids":tuple(SAMPLES)})
    try:
        result=preview_fixed_csv(SAMPLES[statement_id],statement_id=statement_id,project_id=PROJECT)
    except HeldStatement:
        return render(request,"statement_preview/detail.html",{"held":True},status=422)
    return render(request,"statement_preview/detail.html",{"statement":result})
