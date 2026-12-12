"""One same-group transit document in the disposable C02-07 lab."""
import json
from decimal import Decimal
from uuid import uuid4

import psycopg
from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

PAGE = "inventory/c02_transit_lab.html"
SALT = "tr-lab-action"
INPUTS = {"create": {"qty"}, "send": set(), "proof": {"qty", "ref"}, "receive": set()}


def access(request, project_id=None):
    scope = settings.TR_SCOPE
    actor = request.user.pk
    if (not request.is_secure() or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS
            or actor not in (scope["sender"], scope["receiver"])
            or (project_id is not None and str(project_id) != scope["project"])):
        raise Http404
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT tr.read_scope(%s::jsonb,%s)::text", [json.dumps(scope), actor])
            payload, = cursor.fetchone()
    except DatabaseError as exc:
        if isinstance(exc.__cause__, psycopg.errors.InsufficientPrivilege):
            raise Http404 from None
        raise
    data = json.loads(payload, parse_float=Decimal) if payload else None
    if not data or data["role"] != ("sender" if actor == scope["sender"] else "receiver"):
        raise Http404
    return {"data": data, "project": scope["project"], "unit": scope["unit"]}


@never_cache
@login_required
@require_safe
def projects(request):
    return render(request, PAGE, dict(access(request), menu=True))


def ticket(actor, data, action, proof=None):
    return signing.dumps({
        "nonce": settings.TR_SCOPE["nonce"], "actor": actor, "key": str(uuid4()),
        "doc": data["doc"], "version": data["version"], "action": action, "proof": proof,
    }, salt=SALT)


def submit(request, project_id):
    if request.FILES or getattr(request, "unexpected_file_upload", False):
        raise Http404
    try:
        stamp = signing.loads(request.POST.get("ticket", ""), salt=SALT, max_age=3600, fallback_keys=[])
    except signing.BadSignature:
        raise Http404 from None
    scope = settings.TR_SCOPE
    actor = request.user.pk
    action = stamp["action"]
    fields = INPUTS[action]
    if (stamp["actor"] != actor or stamp["nonce"] != scope["nonce"]
            or set(request.POST) != fields | {"ticket", "csrfmiddlewaretoken"}
            or any(len(v) != 1 for _, v in request.POST.lists())):
        raise Http404
    qty, ref = None, ""
    try:
        if "qty" in fields:
            qty = forms.DecimalField(min_value=Decimal("0.0001"), max_digits=14, decimal_places=4).clean(
                request.POST["qty"]
            )
        if "ref" in fields:
            ref = forms.CharField(max_length=80).clean(request.POST["ref"])
    except forms.ValidationError:
        raise Http404 from None

    # Replay the signed version, not today's buttons. The database rechecks
    # authority and distinguishes an exact replay from a stale transition.
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT tr.act(%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s)", [
                json.dumps(scope), actor, stamp["key"], action, stamp["doc"], stamp["version"],
                stamp["proof"], qty, ref,
            ])
            saved, = cursor.fetchone()
            if not saved:
                raise Http404
    except DatabaseError as exc:
        if isinstance(exc.__cause__, (psycopg.errors.InsufficientPrivilege, psycopg.errors.CheckViolation,
                                     psycopg.errors.SerializationFailure, psycopg.errors.UniqueViolation)):
            raise Http404 from None
        raise
    return redirect("tr-transfer", project_id)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def transfer(request, project_id):
    ctx = access(request, project_id)
    if request.method == "POST":
        return submit(request, project_id)
    data = ctx["data"]
    ctx["tickets"] = {
        action: ticket(request.user.pk, data, action) for action in data["actions"] if action != "receive"
    }
    if "receive" in data["actions"]:
        for proof in data["proofs"]:
            proof["ticket"] = ticket(request.user.pk, data, "receive", proof["id"])
    return render(request, PAGE, ctx)
