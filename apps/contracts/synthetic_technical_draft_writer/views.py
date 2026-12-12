"""C03-02 lab. Commands refer to the displayed snapshot, never to posted quantities."""
import json
from decimal import Decimal
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, connection, transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import multi_source_views


SALT = "c03b.command"
INPUTS = {"issue": ("reference", 80), "return": ("reason", 240)}


def read(scope, actor):
    with connection.cursor() as cursor:
        cursor.execute("SELECT tw.read_scope(%s::jsonb,%s)::text", [json.dumps(scope), actor])
        payload, = cursor.fetchone()
    if payload is None:
        raise Http404
    return json.loads(payload, parse_float=Decimal)


def command_salt(two):
    return "c03c.command" if two else SALT


def submit(request, scope, actor, project, draft, two):
    if not project or request.FILES or getattr(request, "unexpected_file_upload", False):
        raise Http404
    ticket = signing.loads(request.POST["ticket"], salt=command_salt(two), max_age=1800, fallback_keys=[])
    if (ticket["actor"] != actor or ticket["nonce"] != scope["nonce"]
            or ticket["project"] != str(project) or ticket["draft"] != (str(draft) if draft else None)):
        raise Http404
    action = ticket["action"]
    keys = {"csrfmiddlewaretoken", "ticket"}
    value = ""
    if two and action in ("record", "check"):
        value = multi_source_views.source_note(request.POST, ticket, keys)
    elif action in INPUTS:
        field, limit = INPUTS[action]
        keys.add(field)
        value = request.POST[field].strip()
        if not value or len(value) > limit:
            raise ValueError
    if set(request.POST) != keys or any(len(request.POST.getlist(k)) != 1 for k in keys):
        raise ValueError

    # An exact retry can legitimately arrive after its action button has disappeared.
    # The writer rechecks authorization, request identity and the version under lock.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT tw.act(%s::jsonb,%s,%s,%s,%s,%s,%s,%s)", [
            json.dumps(scope), actor, ticket["key"], action, draft, ticket["event"], ticket["source"], value,
        ])
        if not cursor.fetchone()[0]:
            raise Http404
        if action == "prepare" and draft is None:
            draft = read(scope, actor)["draft"]
            if not draft:
                raise Http404
    if draft:
        return redirect("tw-draft", project, draft)
    return redirect("tw-project", project)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def display(request, project=None, draft=None):
    scope = settings.TW_SCOPE
    two = getattr(settings, "TW_TWO_ITEMS", False)
    if two != (scope.get("mode") == "two"):
        raise Http404
    actor = request.user.pk
    allowed = {scope["issuer"], scope["preparer"], scope["reviewer"]}
    if two:
        allowed.update((scope["recorder"], scope["checker"]))
    if (not request.is_secure() or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS
            or actor not in allowed
            or (project and str(project) != scope["project"])
            or (draft and actor not in (scope["preparer"], scope["reviewer"]))):
        raise Http404
    try:
        if request.method == "POST":
            return submit(request, scope, actor, project, draft, two)
        data = read(scope, actor)
    except (signing.BadSignature, KeyError, ValueError):
        return HttpResponseBadRequest("تعذرت قراءة بيانات الطلب. أعد فتح الصفحة وراجع المدخلات.")
    except DatabaseError as exc:
        code = getattr(exc.__cause__, "sqlstate", "")
        if code == "42501":
            raise Http404 from None
        if code in ("23505", "23514", "40001") or (two and code == "23503"):
            return HttpResponse("تعذر إتمام الطلب. راجع آخر إصدار ومصادره قبل المحاولة.", status=409)
        if code == "22023":
            return HttpResponseBadRequest("راجع بيانات الطلب.")
        raise

    if draft and str(draft) != data["draft"]:
        raise Http404
    tickets = {}
    if project and (draft or not data["draft"]):
        for action in data["actions"]:
            command = {
                "key": str(uuid4()), "actor": actor, "nonce": scope["nonce"], "project": str(project),
                "draft": str(draft) if draft else None, "action": action,
                "event": data["event"], "source": data["source"],
            }
            if two and action in ("record", "check"):
                lines = data["lines"][:1] if data["pending_sample"] else data["lines"]
                multi_source_views.bind_lines(lines, command, command_salt(two))
            else:
                tickets[action] = signing.dumps(command, salt=command_salt(two))
    return render(request, "contracts/synthetic_technical_draft_writer.html", {
        "project": project, "draft": draft, "data": data, "tickets": tickets,
        "project_id": scope["project"], "two": two, "item_id": scope.get("item"), "party_id": scope["party"],
    })
