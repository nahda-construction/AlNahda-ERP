"""Read-only accounting navigation available only in an explicitly isolated fixture."""
import json

from django.conf import settings
from django.db import DatabaseError, connections
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.access_control.policies import Action, can_access_accounting_scope, projects_for
from apps.projects.models import Project


def visible(request):
    project = getattr(settings, "ERP_ACCOUNTING_SOURCE_REVIEW_PROJECT", None)
    return bool(
        getattr(settings, "ERP_ACCOUNTING_SOURCE_REVIEW", False)
        and project is not None
        and request.META.get("REMOTE_ADDR") == "127.0.0.1"
        and request.get_host().partition(":")[0] == "staff-progress.localhost"
        and request.is_secure()
        and can_access_accounting_scope(request.user, Action.ACC_VIEW, project)
        and projects_for(request.user, Action.ACC_PREPARE).filter(pk=project, status=Project.Status.ACTIVE).exists()
    )


@never_cache
@require_safe
def reviewed_sources(request, approval_id=None):
    unavailable = lambda: HttpResponse("دليل الفاتورة غير متاح.", status=404,
                                       content_type="text/plain; charset=utf-8")
    if request.GET or not visible(request):
        return unavailable()
    try:
        with connections["synthetic_accounting_source_reader"].cursor() as cursor:
            cursor.execute("SELECT public.synthetic_accounting_source_review(%s,%s)::text",
                           [request.user.pk, approval_id])
            rows = json.loads(cursor.fetchone()[0])
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", "") == "42501":
            return unavailable()
        raise
    if approval_id is not None and len(rows) != 1:
        return unavailable()
    return render(request, "accounting/source_review.html",
                  {"sources": rows, "source": rows[0] if approval_id is not None else None})
