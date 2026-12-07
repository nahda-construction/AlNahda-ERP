"""Read the explicitly paired synthetic technical evidence, exposing neither a write nor publication."""
from decimal import Decimal
import json

from django.conf import settings
from django.db import DatabaseError, connection
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.access_control.policies import is_internal_employee


@never_cache
@require_http_methods(["GET", "HEAD"])
def entry(request):
    employee = getattr(settings, "ERP_TECHNICAL_DOSSIER_EMPLOYEE", None)
    if (not employee or request.user.pk != employee or not is_internal_employee(request.user)
        or request.GET):
        raise Http404
    db = settings.DATABASES["default"]
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT current_database(),current_user,host(inet_server_addr()),inet_server_port(),
                       oid,current_setting('server_version_num')::int
                FROM pg_database WHERE datname=current_database()
            """)
            name,role,host,port,oid,version=cursor.fetchone()
            if (name,role,host,port,oid,version//10000) != (
                db["NAME"],db["USER"],"127.0.0.1",int(db["PORT"]),settings.ERP_TECHNICAL_DOSSIER_OID,18,
            ):
                raise Http404
            cursor.execute("SELECT public.contracts_dossier_read(%s,%s,%s,%s)::text", (
                settings.ERP_TECHNICAL_DOSSIER_QUANTITY,settings.ERP_TECHNICAL_DOSSIER_MILESTONE,
                settings.ERP_TECHNICAL_DOSSIER_PROJECT,employee,
            ))
            state=json.loads(cursor.fetchone()[0],parse_float=Decimal,parse_int=Decimal)
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None)=="42501":
            raise Http404 from exc
        raise
    if request.method == "HEAD":
        return HttpResponse(content_type="text/html; charset=utf-8")
    return render(request,"contracts/technical_dossier.html",{"state":state})
