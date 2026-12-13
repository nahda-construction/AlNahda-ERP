"""Internal, append-only follow-up and a separate current-only owner excerpt."""
import json
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from . import c04a_lab_views, owner_views, views
from .c04b_lab_views import inbox, publication


STAFF = "progress_reports/c04b_note_files_staff.html"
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
            from config.c04b_note_files_lab_urls import owner_patterns
            request.urlconf = owner_patterns
        return self.get_response(request)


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
        fields = {"action", "body"} if limit else {"action"}
        if action == "publish":
            fields |= {"projection", "reply", "image"}
        c04a_lab_views._fields(request, fields)
        body = request.POST.get("body", "").strip()
        if limit and (not body or len(body) > limit):
            return HttpResponse("راجع النص المطلوب.", status=400)
        try:
            if action == "publish":
                try:
                    projection = UUID(request.POST["projection"])
                    reply = UUID(request.POST["reply"])
                    image = UUID(request.POST["image"]) if request.POST["image"] else None
                except ValueError:
                    raise Http404 from None
                views._sql("SELECT public.nf_publish(%s,%s,%s,%s,%s,%s,%s)",
                           (*scope, projection, reply, body, image))
            else:
                views._sql("SELECT public.nf_internal(%s,%s,%s,%s,%s)", (*scope, action, body))
        except DatabaseError as exc:
            code = getattr(exc.__cause__, "sqlstate", None)
            if code == "22023":
                return HttpResponse("راجع بيانات العملية.", status=400)
            if code in {"23505", "23514", "40001"}:
                return HttpResponse("تعذّر حفظ الإجراء. راجع حالة المتابعة.", status=409)
            raise
        return redirect("progress_reports:follow", draft_id=draft_id, note_id=note_id)
    data = views._sql("SELECT public.nf_case(%s,%s,%s)::text", scope)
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
    replies = views._sql("SELECT public.nf_replies(%s,%s)::text", scope)
    return render(request, "progress_reports/c04b_note_files_owner.html", {
        "report": data, "received": received, "replies": json.loads(replies), "note_request_key": uuid4(),
    })


@never_cache
@owner_views._owner_not_found
@require_GET
def download(request, projection_id, note_id, image_id):
    owner_views._gate(request)
    if not request.user.is_authenticated:
        raise Http404
    content = views._sql("SELECT public.nf_download(%s,%s,%s,%s)",
                         (request.user.pk, projection_id, note_id, image_id))
    response = HttpResponse(bytes(content), content_type="image/png")
    response["Content-Disposition"] = 'attachment; filename="note.png"'
    response["X-Content-Type-Options"] = "nosniff"
    return response
