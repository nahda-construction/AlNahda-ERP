"""One sealed synthetic opening source. Never included by ordinary URLconfs."""
import json
from decimal import Decimal

import psycopg
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, connection, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

PAGE = "accounting/c06_opening_contract_lab.html"
LABELS = {
    "CASH": "خزائن", "BANK": "بنوك", "SUPPLIER": "موردون", "CONTRACTOR": "مقاولون",
    "CUSTOMER": "عملاء", "ADVANCE": "سلف", "STOCK": "مخزون", "GL": "أستاذ",
}
AUX = {"EMPLOYEE": "موظف", "CUSTODY": "عهدة"}


def actor(request):
    if not request.is_secure() or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS:
        raise Http404
    return request.user.pk


def call(request, action, digest=None):
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT oc.opening(%s::jsonb,%s,%s,%s)::text", [
                json.dumps(settings.OC_SCOPE), actor(request), action, digest,
            ])
            raw, = cursor.fetchone()
    except DatabaseError as exc:
        if isinstance(exc.__cause__, psycopg.errors.InsufficientPrivilege):
            raise Http404 from None
        raise
    return json.loads(raw, parse_float=Decimal)


@never_cache
@login_required
@require_safe
def home(request):
    return render(request, PAGE, {"home": True, "writer": actor(request) in settings.OC_SCOPE["writers"]})


def display(request, result, ticket=None):
    data = result["payload"]
    books = {key: [r for r in data["members"] if r["book"] == key] for key in LABELS | AUX}
    books["GL"] = data["gl"]
    return render(request, PAGE, {
        "result": result, "ticket": ticket, "source": data["source"],
        "templates": [(key, label, books[key]) for key, label in LABELS.items()],
        "aux": [(key, label, books[key]) for key, label in AUX.items()],
    })


@never_cache
@login_required
@require_safe
def history(request):
    return display(request, call(request, "history"))


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def preview(request):
    user = actor(request)
    if request.method == "POST":
        if set(request.POST) != {"csrfmiddlewaretoken", "ticket"} or len(request.POST.getlist("ticket")) != 1:
            raise Http404
        try:
            stamp = signing.loads(request.POST["ticket"], salt="oc.save", max_age=900)
        except signing.BadSignature:
            raise Http404 from None
        if stamp["actor"] != user or stamp["nonce"] != settings.OC_SCOPE["nonce"]:
            raise Http404
        try:
            result = call(request, "prepare", stamp["digest"])
        except DatabaseError as exc:
            if isinstance(exc.__cause__, psycopg.errors.SerializationFailure):
                return HttpResponse("لم يكتمل الحفظ", status=409)
            raise
        if "id" in result:
            return redirect("oc-history")
    else:
        result = call(request, "preview")
    if "problem" in result:
        return render(request, PAGE, {"problem": result["problem"]}, status=409)
    ticket = signing.dumps({"actor": user, "nonce": settings.OC_SCOPE["nonce"],
                            "digest": result["digest"]}, salt="oc.save")
    return display(request, result, ticket)
