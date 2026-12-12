"""One read-only projection. No access to the recording/checking endpoints."""
import json
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe


@never_cache
@login_required
@require_safe
def display(request, project=None, draft=None, measurement=None, check=None):
    scope = settings.TD_SCOPE
    if (not request.is_secure() or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS
            or request.user.pk not in (scope["preparer"], scope["reviewer"])
            or (project and str(project) != scope["project"])
            or (draft and str(draft) != scope["draft"])):
        raise Http404

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        cursor.execute("SELECT td.read_draft(%s::jsonb,%s)::text", [json.dumps(scope), request.user.pk])
        payload, = cursor.fetchone()
    if payload is None:
        raise Http404

    data = json.loads(payload)
    rows = data["pairs"]
    if draft and not rows:
        raise Http404
    source = None
    if measurement:
        source = next((r for r in rows if (r["measurement"], r["check"]) == (str(measurement), check)), None)
        if not source:
            raise Http404
    total = sum((Decimal(row["quantity"]) for row in rows), Decimal(0))
    return render(request, "contracts/synthetic_technical_draft_handoff.html", {
        "scope": scope, "data": data, "project": project, "draft": draft,
        "source": source, "total": format(total, "f"),
    })
