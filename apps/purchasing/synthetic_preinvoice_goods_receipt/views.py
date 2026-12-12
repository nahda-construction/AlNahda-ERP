"""Internal pre-invoice witness. No storage paths or cached document grants."""
import json
from hashlib import sha256

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.access_control.policies import Action, projects_for

PAGE = "purchasing/synthetic_preinvoice_goods_receipt.html"


def read(request, project, line=None, receipt=None, version=None, digest=None):
    s = settings.GR_SCOPE
    if not (request.is_secure() and request.get_host().split(":")[0] in settings.ERP_INTERNAL_HOSTS
            and request.user.pk == s["accountant"] and str(project) == s["project"]
            and projects_for(request.user, Action.VIEW_PROJECT).filter(pk=project).exists()):
        raise Http404
    if version is not None and not 1 <= version <= 2147483647:
        raise Http404
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        cursor.execute("""
            SELECT gr.read_receipts(%s::jsonb,%s,%s::uuid,%s::uuid,%s::uuid,%s,%s)::text
        """, [json.dumps(s), request.user.pk, project, line, receipt, version, digest])
        value, = cursor.fetchone()
    if value is None:
        raise Http404
    return json.loads(value)


@never_cache
@login_required
@require_safe
def menu(request, project=None):
    key = project or settings.GR_SCOPE["project"]
    rows = read(request, key)
    return render(request, PAGE, {"project": key, "name": rows[0]["project"],
                                  "lines": rows if project else None})


@never_cache
@login_required
@require_safe
def detail(request, project, line):
    row, = read(request, project, line)
    return render(request, PAGE, {"project": project, "name": row["project"], "item": row})


@never_cache
@login_required
@require_safe
def pdf(request, project, line, digest, receipt=None, version=None):
    payload = bytes.fromhex(read(request, project, line, receipt, version, digest))
    if sha256(payload).hexdigest() != digest:
        raise Http404
    response = HttpResponse(payload, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="synthetic-source.pdf"'
    response["Cache-Control"] = "private, no-store"
    return response
