"""Isolated report release and an explicit receipt on the current projection."""
import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import owner_views, views


class LabScope:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (not request.is_secure() or request.META.get("REMOTE_ADDR") != "127.0.0.1"
                or not views._sql("SELECT public.c04_bound(%s::jsonb)", (json.dumps(settings.C04_SCOPE),))):
            raise Http404
        if getattr(request, "urlconf", None) == "config.owner_urls":
            from config.c04a_owner_two_origins_lab_urls import owner_patterns
            request.urlconf = owner_patterns
        return self.get_response(request)


def _fields(request, fields):
    if (request.FILES or getattr(request, "unexpected_file_upload", False)
            or request.content_type != "application/x-www-form-urlencoded"
            or set(request.POST) - {"csrfmiddlewaretoken"} != fields
            or any(len(values) != 1 for _, values in request.POST.lists())):
        raise Http404


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def release(request, draft_id):
    actor = views._lifecycle_actor(request)
    candidate = views._publication_read(request, draft_id)
    if not candidate["record_id"] or (candidate["returned"] and request.method == "GET"):
        raise Http404
    post = request.method == "POST"
    form = views.OwnerProjectionForm(request.POST if post else None, image_choices=[])
    if post:
        _fields(request, {"safe_title", "safe_summary"})
        if form.is_valid():
            try:
                saved = views._sql("SELECT public.c04_release(%s,%s,%s,%s)", (
                    actor, draft_id, form.cleaned_data["safe_title"], form.cleaned_data["safe_summary"],
                ))
            except DatabaseError as exc:
                if getattr(exc.__cause__, "sqlstate", None) != "22023":
                    raise
                form.add_error(None, "لم يُنشر نص جديد. راجع النص المختار وسجل النشر.")
            else:
                return render(request, "progress_reports/owner_projection_saved.html", {"projection_id": saved})
    return render(request, "progress_reports/c04a_release.html", {"form": form, "draft": candidate},
                  status=400 if post else 200)


@never_cache
@owner_views._owner_not_found
@require_http_methods(["GET", "HEAD", "POST"])
def receipt(request, projection_id):
    owner_views._gate(request)
    if not request.user.is_authenticated:
        if request.method == "POST":
            raise Http404
        return redirect("synthetic_owner_reports:login")
    if request.method == "POST":
        _fields(request, set())
        views._sql("SELECT public.c04_receipt(%s,%s,true)", (request.user.pk, projection_id))
        return redirect("synthetic_owner_reports:detail", projection_id=projection_id)
    report = owner_views._read(request, projection_id)
    received = views._sql("SELECT public.c04_receipt(%s,%s,false)", (request.user.pk, projection_id))
    return render(request, "progress_reports/c04a_receipt.html", {"report": report, "received": received})
