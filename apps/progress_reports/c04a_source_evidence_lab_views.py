"""Pin a verified statement during #68 save. All lifecycle actions remain #175's."""
import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import views
from .c04a_lab_views import LabScope, _fields


class Scope(LabScope):
    def __call__(self, request):
        if not views._sql("SELECT public.ev_bound(%s)", (settings.EVIDENCE,)):
            raise Http404
        response = super().__call__(request)
        match = request.resolver_match
        if request.method != "GET" or response.status_code != 200 or not match:
            return response
        if match.namespace == "progress_reports" and match.url_name in {
                "detail", "review_detail", "approval_detail", "publication_detail"}:
            row = views._sql("SELECT public.ev_info(%s,%s,%s)::text",
                             (views._actor(request), match.kwargs["draft_id"], match.url_name))
            fragment = render_to_string("progress_reports/c04a_source_evidence_staff.html", {"line": json.loads(row)})
        elif match.namespace == "synthetic_owner_reports" and match.url_name == "detail":
            fragment = render_to_string("progress_reports/c04a_source_evidence_owner.html")
        else:
            return response
        head, end, tail = response.content.rpartition(b"</main>")
        if not end:
            raise Http404
        response.content = head + fragment.encode(response.charset) + end + tail
        return response


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def save(request, draft_id=None):
    actor = views._actor(request)
    post = request.method == "POST"
    data = request.POST if post else None
    original = None
    if draft_id:
        prior = views._sql("SELECT public.progress_replacement_for(%s,%s)", (actor, draft_id))
        if prior and not post:
            return redirect("progress_reports:detail", draft_id=prior)
        original = json.loads(views._sql("SELECT public.progress_review_read(%s,%s,false)::text", (actor, draft_id)))
        form = views.ReplacementForm(data)
    else:
        scopes = json.loads(views._sql("SELECT public.progress_choices(%s)::text", (actor,)))
        form = views.DraftForm(data, scopes=scopes)
    if post:
        _fields(request, set(form.fields) | {"evidence"})
        if data["evidence"] != settings.EVIDENCE:
            raise Http404
        if form.is_valid():
            v = form.cleaned_data
            try:
                saved = views._sql("SELECT public.ev_save(%s,%s,%s,%s,%s,%s,%s,%s)", (
                    actor, v.get("assignment"), v.get("first_date"), v.get("last_date"),
                    v["title"], v["note"], draft_id, settings.EVIDENCE,
                ))
            except DatabaseError as exc:
                if getattr(exc.__cause__, "sqlstate", None) != "22023":
                    raise
                return HttpResponseBadRequest("تختلف البيانات عن النسخة المحفوظة.")
            return redirect("progress_reports:detail", draft_id=saved)
    return render(request, "progress_reports/c04a_source_evidence_staff.html", {
        "form": form, "original": original, "evidence": settings.EVIDENCE,
    }, status=400 if post else 200)
