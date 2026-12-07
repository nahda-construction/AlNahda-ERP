import json

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connection
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST, require_safe


def call(request, query, args):
    if (not getattr(settings, "ERP_STAGING_CLAIM_EVIDENCE", False)
            or request.get_host().split(":", 1)[0] != "staff-progress.localhost"
            or not request.is_secure() or request.META.get("REMOTE_ADDR") != "127.0.0.1" or request.GET):
        raise Http404
    db = settings.DATABASES["default"]
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT d.oid,current_database(),session_user,host(inet_server_addr()),
                  inet_server_port(),current_setting('server_version_num')::int/10000
                FROM pg_database d WHERE d.datname=current_database()
            """)
            if cursor.fetchone() != (settings.ERP_STAGING_CLAIM_EVIDENCE_OID, db["NAME"], db["USER"],
                                     "127.0.0.1", int(db["PORT"]), 18):
                raise Http404
            cursor.execute(query, (request.user.pk, *args))
            return cursor.fetchone()[0]
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) == "42501":
            raise Http404 from exc
        raise


@never_cache
@login_required
@require_safe
def index(request):
    data = json.loads(call(request, "SELECT public.claim_fixture_read(%s,NULL::uuid)::text", ()))
    return render(request, "claim_evidence/index.html", data)


@never_cache
@login_required
@require_safe
def detail(request, evidence_id):
    row = json.loads(call(request, "SELECT public.claim_fixture_read(%s,%s)::text", (evidence_id,)))
    return render(request, "claim_evidence/detail.html", {"evidence": row})


class EvidenceSelection(forms.Form):
    scope = forms.UUIDField()
    source = forms.UUIDField()


@never_cache
@login_required
@require_POST
@csrf_protect
def record(request):
    form = EvidenceSelection(request.POST)
    if (request.FILES or set(request.POST) - {"csrfmiddlewaretoken", "scope", "source"}
            or any(len(request.POST.getlist(name)) != 1 for name in ("scope", "source"))
            or not form.is_valid()):
        raise Http404
    evidence_id = call(request, "SELECT public.claim_fixture_record(%s,%s,%s)",
                       (form.cleaned_data["scope"], form.cleaned_data["source"]))
    return redirect("claim_evidence:detail", evidence_id=evidence_id)
