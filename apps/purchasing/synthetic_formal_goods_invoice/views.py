"""One commissioned invoice. Source completeness and all transitions live in PostgreSQL."""
import json
from decimal import Decimal, localcontext
from hashlib import sha256
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, connection
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from .runtime import verify

PAGE = "purchasing/synthetic_formal_goods_invoice.html"
SALT = "gi-event-v1"
LABELS = {
    "EMPTY": "فاتورة جديدة",
    "DRAFT": "مسودة",
    "SUBMITTED": "بانتظار مراجعة المدير",
    "RETURNED": "أعيدت للتصحيح",
    "REVIEWED": "اكتملت المراجعة غير المالية",
}


class Entries(forms.Form):
    q1 = forms.DecimalField(max_digits=20, decimal_places=4, min_value=Decimal("0.0001"))
    q2 = forms.DecimalField(max_digits=20, decimal_places=4, min_value=Decimal("0.0001"))
    p1 = forms.DecimalField(max_digits=20, decimal_places=4, min_value=Decimal(0))
    p2 = forms.DecimalField(max_digits=20, decimal_places=4, min_value=Decimal(0))
    note = forms.CharField(max_length=240, required=False)


def query(request, sql, parameters=(), project=None, invoice=None):
    scope = settings.GI_SCOPE
    actor = request.user.pk
    if (not request.is_secure() or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS
            or actor not in (scope["accountant"], scope["manager"])
            or (project is not None and str(project) != scope["project"])
            or (invoice is not None and str(invoice) != scope["invoice"])):
        raise Http404
    try:
        with connection.cursor() as cursor:
            verify(cursor, scope)
            cursor.execute(sql, [json.dumps(scope), actor, *parameters])
            value, = cursor.fetchone()
    except ImproperlyConfigured:
        raise Http404 from None
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) == "42501":
            raise Http404 from None
        raise
    if value is None:
        raise Http404
    return value


def read(request, project=None, invoice=None):
    payload = query(request, "SELECT gi.read_scope(%s::jsonb,%s)::text", project=project, invoice=invoice)
    data = json.loads(payload, parse_float=Decimal)
    if data["role"] not in ("accountant", "manager") or settings.GI_SCOPE[data["role"]] != request.user.pk:
        raise Http404
    return data


def visible(data):
    return data["role"] == "accountant" or data["status"] in ("SUBMITTED", "REVIEWED")


@never_cache
@login_required
@require_safe
def menu(request):
    data = read(request)
    return render(request, PAGE, {
        "menu": True, "scope": settings.GI_SCOPE if visible(data) else None,
        "project_name": data["project_name"], "label": LABELS[data["status"]],
    })


def parse(request):
    post = request.POST
    if (request.FILES or getattr(request, "unexpected_file_upload", False)
            or any(len(values) != 1 for _, values in post.lists())):
        raise Http404
    try:
        ticket = signing.loads(post.get("ticket", ""), salt=SALT, max_age=3600)
    except signing.BadSignature:
        raise Http404 from None
    scope = settings.GI_SCOPE
    if ticket[:3] != [request.user.pk, scope["nonce"], scope["invoice"]]:
        raise Http404
    version, key = ticket[3:]
    action = post.get("action")
    fields = {"action", "ticket", "csrfmiddlewaretoken"}
    quantities = prices = None
    note = reason = ""
    if action == "save":
        fields.update(Entries.base_fields)
        form = Entries(post)
        if not form.is_valid():
            raise ValueError
        d = form.cleaned_data
        quantities, prices, note = [d["q1"], d["q2"]], [d["p1"], d["p2"]], d["note"]
    elif action in ("return", "review"):
        fields.add("reason")
        reason = post.get("reason", "").strip()
        if (action == "return" and not 1 <= len(reason) <= 240) or (action == "review" and reason):
            raise ValueError
    elif action != "send":
        raise Http404
    if set(post) - fields:
        raise Http404
    return key, version, action, quantities, prices, note, reason


def transition(request, project, invoice):
    try:
        args = parse(request)
        query(request, """SELECT gi.act(%s::jsonb,%s,%s::uuid,%s::uuid,%s,
              %s::numeric[],%s::numeric[],%s,%s)""", args, project, invoice)
    except ValueError:
        return HttpResponse("راجع الكميات والأسعار وسبب الإرجاع.", status=400)
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) not in {"23505", "23514", "22023", "40001"}:
            raise
        return HttpResponse("لم تُحفظ العملية. أعد فتح الفاتورة وراجع الإصدار والمصدر والبندين.", status=409)
    if args[2] in ("send", "return"):
        return redirect("gi-menu")
    return redirect("gi-document", project, invoice)


def describe(data, scope):
    """Only presentation arithmetic. Never enable submission from an aggregate."""
    total = Decimal(0)
    with localcontext(prec=48):
        for row, original in zip(data["rows"], scope["original"], strict=True):
            row["original"] = original
            qty = Decimal(row["entered_qty"] if row.get("entered_qty") is not None else original["quantity"])
            price = Decimal(row["entered_price"] if row.get("entered_price") is not None else original["price"])
            row.update(qty=format(qty, "f"), entered=format(price, "f"))
            total += qty * price
            row["difference"] = format(qty*price - Decimal(original["quantity"])*Decimal(original["price"]), "f")
            problems = []
            if qty > Decimal(row["available"]):
                problems.append("الكمية تتجاوز المتاح للفوترة")
            if qty != Decimal(original["quantity"]):
                problems.append("الكمية تختلف عن أصل الفاتورة")
            if price != Decimal(original["price"]):
                problems.append("السعر يختلف عن أصل الفاتورة")
            if price != Decimal(row["price"]):
                problems.append("السعر يختلف عن أمر الشراء")
            row["problem"] = "، ".join(problems)
    return format(total, "f")


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def document(request, project, invoice):
    data = read(request, project, invoice)
    if request.method == "POST":
        return transition(request, project, invoice)
    if not visible(data):
        raise Http404
    scope = settings.GI_SCOPE
    ticket = signing.dumps([request.user.pk, scope["nonce"], scope["invoice"],
                            data.get("version"), str(uuid4())], salt=SALT)
    accountant = data["role"] == "accountant"
    return render(request, PAGE, {
        "data": data, "scope": scope, "ticket": ticket, "label": LABELS[data["status"]],
        "total": describe(data, scope) if data["eligible"] else None,
        "editable": accountant and data["eligible"] and data["status"] in ("EMPTY", "DRAFT", "RETURNED"),
        "deciding": not accountant and data["status"] == "SUBMITTED",
    })


@never_cache
@login_required
@require_safe
def file(request, project, invoice, kind, digest):
    scope = settings.GI_SCOPE
    if digest != {"invoice": scope["digest"], "receipt": scope["source"]["pdf_digest"]}.get(kind):
        raise Http404
    body = bytes(query(request, "SELECT gi.pdf(%s::jsonb,%s,%s,%s)", (kind, digest), project, invoice))
    if sha256(body).hexdigest() != digest:
        raise Http404
    response = HttpResponse(body, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="synthetic-{kind}.pdf"'
    return response
