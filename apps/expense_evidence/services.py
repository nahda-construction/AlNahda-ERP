"""Readers and commands for the isolated synthetic expense voucher."""
import json
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError, connection
from django.http import Http404


def call(request, query, args=()):
    if (not getattr(settings,"ERP_STAGING_EXPENSE_EVIDENCE",False)
            or request.get_host().split(":",1)[0]!="staff-progress.localhost"
            or not request.is_secure() or request.META.get("REMOTE_ADDR")!="127.0.0.1" or request.GET):
        raise Http404
    db = settings.DATABASES["default"]
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
              SELECT d.oid,current_database(),session_user,host(inet_server_addr()),
                inet_server_port(),current_setting('server_version_num')::int/10000
              FROM pg_database d WHERE d.datname=current_database()
            """)
            if cursor.fetchone() != (settings.ERP_STAGING_EXPENSE_EVIDENCE_OID,db["NAME"],db["USER"],
                                     "127.0.0.1",int(db["PORT"]),18):
                raise Http404
            cursor.execute(query,(request.user.pk,*args))
            return cursor.fetchone()[0]
    except DatabaseError as exc:
        if getattr(exc.__cause__,"sqlstate",None)=="42501":
            raise Http404 from exc
        raise


def read(request, key=None):
    return json.loads(call(request,"SELECT public.expense_fixture_read(%s,%s)::text",(key,)))


def eligibility_for(request, voucher_id):
    """Return reviewed evidence references, or None while approval is pending."""
    if not isinstance(voucher_id, UUID):
        raise TypeError("voucher_id must be a UUID")
    voucher = read(request, voucher_id)
    if voucher["status"] != "ADMIN_OK":
        return None
    return {
        "voucher_id": voucher["id"],
        "project": voucher["project"],
        "approval_event_id": voucher["approval_event_id"],
    }
