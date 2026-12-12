"""Project procurement, available only inside the signed local rehearsal."""
from decimal import Decimal, localcontext
import json
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from apps.purchasing.durable_invoice.runtime import assigned, call, upload
from apps.purchasing.durable_invoice.views import _pdf
from apps.test_transactions.storage import PrivateStorageError

from .runtime import documents, invoke


SALT = "procurement.action.v1"
LABELS = {
    "submit": "تقديم الطلب", "quote": "إضافة العرض", "approve": "اعتماد العرض وإصدار الأمر",
    "return": "إرجاع الطلب", "issue": "إصدار الإذن السابق", "buy": "تسجيل الشراء المباشر",
    "receive": "تسجيل محضر الاستلام", "inspect": "تثبيت نتيجة الفحص",
}
FIELDS = {
    "submit": {"reference", "quantity"}, "quote": {"reference", "supplier", "price"},
    "approve": {"reference", "supplier"}, "return": {"reason"},
    "issue": {"reference", "expires"}, "buy": {"reference", "reason"},
    "receive": {"reference", "received"}, "inspect": {"accepted", "rejected", "reason"},
}
FILES = {"quote", "issue", "buy", "receive"}


def totals(facts):
    for row in facts["rows"]:
        sums = {key: sum(Decimal(r[key]) for r in row["receipts"])
                for key in ("received", "accepted", "rejected", "pending")}
        yield dict(sums, code=row["code"], remaining=Decimal(row["ordered"]) - sums["received"],
                   available=row["available"] if facts["eligible"] else "غير متاح")


def navigation(request, project_id):
    # Totals use the same authorized document as the #151 detail and file routes.
    summaries = []
    for task in assigned(request.user, project_id):
        facts = call("source", task, request.user.pk)
        if facts and facts["project"] == str(project_id):
            summaries.append((task, list(totals(facts))))
    return {"procurement_requests": documents(request, project_id), "procurement_totals": summaries}


def presentation(doc, actor):
    history = doc["events"]
    last = history[-1]["action"] if history else None
    formal = doc["route"] == "FORMAL"
    offers = []
    arrived = Decimal(0)
    order = None
    for event in history:
        event["label"] = LABELS[event["action"]]
        data = event["data"]
        if data.get("supplier"):
            event["vendor"] = doc["vendor1"] if data["supplier"] == doc["supplier1"] else doc["vendor2"]
        if event["action"] == "submit":
            order = data
            offers = []
        elif event["action"] == "quote":
            with localcontext() as ctx:
                ctx.prec = 40  # product of two NUMERIC(20,4) inputs
                event["total"] = format(Decimal(order["quantity"]) * Decimal(data["price"]), "f")
            offers.append(event)
        elif event["action"] == "receive":
            received = Decimal(data["received"])
            arrived += received
        elif event["action"] == "inspect":
            event["pending"] = received - Decimal(data["accepted"]) - Decimal(data["rejected"])
    remaining = Decimal(order["quantity"]) - arrived if order else None
    commands = {}

    def allow(action, right=None):
        if (right or action) in doc["actions"]:
            commands[action] = signing.dumps({
                "actor": actor, "scope": doc["id"], "version": doc["version"],
                "action": action, "key": str(uuid4()), "formal": formal,
            }, salt=SALT)

    if last in (None, "return"):
        allow("submit")
    elif formal and last in ("submit", "quote"):
        if len(offers) < 2:
            allow("quote", "submit")
        else:
            allow("approve")
        allow("return", "approve")
    elif last == "submit":
        allow("issue")
    elif last == "issue":
        allow("buy")
    elif (last in ("approve", "buy") or (formal and last == "inspect")) and remaining > 0:
        allow("receive")
    elif last == "receive":
        allow("inspect")
    return dict(doc=doc, commands=commands, formal=formal, offers=offers, order=order,
                remaining=remaining, quoted=[q["data"]["supplier"] for q in offers])


def apply(request, project_id, case):
    post = request.POST
    token = signing.loads(post["ticket"], salt=SALT, max_age=1800)
    if token["scope"] != str(case) or token["actor"] != request.user.pk:
        raise Http404
    action = token["action"]
    fields = FIELDS[action]
    if action == "submit" and not token["formal"]:
        fields = fields | {"price"}
    if set(post) != fields | {"ticket", "csrfmiddlewaretoken"} or any(len(post.getlist(k)) != 1 for k in post):
        raise ValueError
    if request.private_pdf_upload.error or (action not in FILES and request.FILES):
        raise ValueError
    body = upload(request) if action in FILES else None
    data = {k: post[k].strip() for k in fields}
    with transaction.atomic(using="procurement"):
        invoke(request, project_id, "act", case, token["key"], token["version"], action, json.dumps(data), body)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def document(request, project_id, case):
    if request.method == "POST":
        try:
            apply(request, project_id, case)
        except (ValueError, KeyError, ValidationError, signing.BadSignature, PrivateStorageError):
            return HttpResponseBadRequest("تعذر التحقق من الحقول أو الأصل.")
        except DatabaseError as exc:
            code = getattr(exc.__cause__, "sqlstate", None)
            if code == "42501":
                raise Http404 from None
            if code in ("23505", "23514", "40001", "22023", "22003", "22007", "22008", "22P02"):
                return HttpResponse("تعذر التسجيل. راجع الإصدار والكمية والدليل.", status=409)
            raise
        return redirect("proc-request", project_id, case)
    doc = next((s for s in documents(request, project_id) if s["id"] == str(case)), None)
    if not doc:
        raise Http404
    return render(request, "purchasing/staging_procurement.html",
                  dict(project=project_id, **presentation(doc, request.user.pk)))


@never_cache
@login_required
@require_GET
def original(request, project_id, case, event, digest):
    try:
        return _pdf(invoke(request, project_id, "pdf", case, event, digest), digest)
    except DatabaseError:
        raise Http404 from None
