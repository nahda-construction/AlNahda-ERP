"""Internal, append-only follow-up and a separate current-only owner excerpt."""
import json
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_safe

from . import c04a_lab_views, owner_views, views


STAFF = "progress_reports/c04b_staff_followup.html"
LIMITS = {"assign": 0, "reply": 240, "close": 0, "publish": 120, "change": 240}


class FollowupScope:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (not request.is_secure() or request.META.get("REMOTE_ADDR") != "127.0.0.1"
                or not views._sql("SELECT public.c04_bound(%s::jsonb)", (json.dumps(settings.C04_SCOPE),))
                or not views._sql("SELECT public.c04b_bound(%s::jsonb)", (json.dumps(settings.C04B_SCOPE),))):
            raise Http404
        if getattr(request, "urlconf", None) == "config.owner_urls":
            from config.c04b_owner_followup_lab_urls import owner_patterns
            request.urlconf = owner_patterns
        return self.get_response(request)


def _with_links(response, links):
    # Existing full-page templates have no extension block. Retain the original
    # markup and insert a separate, escaped navigation fragment in this lab only.
    if links:
        start, end, tail = response.content.rpartition(b"</main>")
        if not end:
            raise Http404
        nav = render_to_string(STAFF, {"links": links})
        response.content = start + nav.encode(response.charset) + end + tail
    return response


@never_cache
@login_required
@require_GET
def inbox(request):
    page = views.my_drafts(request)
    links = views._sql("SELECT public.c04b_inbox(%s)::text", (views._lifecycle_actor(request),))
    return _with_links(page, json.loads(links))


@never_cache
@login_required
@require_safe
def publication(request, draft_id):
    draft = views._publication_read(request, draft_id)
    page = render(request, "progress_reports/publication_detail.html", {
        "draft": draft, "owner_projection_enabled": settings.ERP_STAGING_PROGRESS_OWNER_PROJECTION,
    })
    return _with_links(page, [{"draft": draft_id, "note": row["id"]} for row in draft.get("owner_notes", [])])


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def follow(request, draft_id, note_id):
    scope = (views._lifecycle_actor(request), draft_id, note_id)
    if request.method == "POST":
        action = request.POST.get("action")
        if action not in LIMITS:
            raise Http404
        limit = LIMITS[action]
        c04a_lab_views._fields(request, {"action", "body"} if limit else {"action"})
        body = request.POST.get("body", "").strip()
        if limit and (not body or len(body) > limit):
            return HttpResponse("راجع النص المطلوب.", status=400)
        try:
            views._sql("SELECT public.c04b_act(%s,%s,%s,%s,%s)", (*scope, action, body))
        except DatabaseError as exc:
            code = getattr(exc.__cause__, "sqlstate", None)
            if code == "22023":
                return HttpResponse("راجع بيانات العملية.", status=400)
            if code in {"23505", "23514", "40001"}:
                return HttpResponse("تعذّر حفظ الإجراء. راجع حالة المتابعة.", status=409)
            raise
        return redirect("progress_reports:follow", draft_id=draft_id, note_id=note_id)
    data = views._sql("SELECT public.c04b_staff(%s,%s,%s)::text", scope)
    return render(request, STAFF, {"case": json.loads(data)})


@never_cache
@owner_views._owner_not_found
@require_http_methods(["GET", "HEAD", "POST"])
def report(request, projection_id):
    if request.method == "POST":
        return c04a_lab_views.receipt(request, projection_id)
    owner_views._gate(request)
    if not request.user.is_authenticated:
        return redirect("synthetic_owner_reports:login")
    scope = (request.user.pk, projection_id)
    data = owner_views._read(request, projection_id)
    received = views._sql("SELECT public.c04_receipt(%s,%s,false)", scope)
    excerpt = views._sql("SELECT public.c04b_visible(%s,%s)", scope)
    return render(request, "progress_reports/c04b_owner_reply.html", {
        "report": data, "received": received, "excerpt": excerpt, "note_request_key": uuid4(),
    })
