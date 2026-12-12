import json
import re
from decimal import Decimal, localcontext
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, connection, transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .source import originals, read, verify

SALT = "ci.revision.v1"


def menu(request, project_id):
    s = request.ci_scope
    try:
        read(request, project_id, s["invoice"])
    except Http404:
        return None
    return {"invoice": s["invoice"], "number": s["number"]}


def input_items(post, count):
    fields = {"ticket", "csrfmiddlewaretoken", "action"}
    items = None
    if post["action"] == "save":
        fields.add("note")
        items = []
        for i in range(1, count+1):
            fields.update((f"q{i}", f"p{i}"))
            row = {"quantity": post[f"q{i}"], "price": post[f"p{i}"]}
            if not all(re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,4})?", v) for v in row.values()):
                raise ValueError
            items.append(row)
    elif post["action"] == "return":
        fields.add("reason")
        if not post["reason"].strip():
            raise ValueError
    elif post["action"] not in ("review", "send"):
        raise ValueError
    if set(post) != fields or any(len(post.getlist(k)) != 1 for k in post):
        raise ValueError
    return items


def transition(request, project_id, invoice):
    s, post = request.ci_scope, request.POST
    try:
        ticket = signing.loads(post["ticket"], salt=SALT, max_age=1800)
        if ticket["scope"] != s["nonce"] or ticket["actor"] != request.user.pk or request.FILES:
            raise Http404
        items = input_items(post, len(s["lines"]))
    except (KeyError, ValueError, signing.BadSignature):
        return HttpResponseBadRequest()
    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("SELECT ci.act(%s::jsonb,%s,%s,%s,%s,%s::jsonb,%s,%s)", [
                json.dumps(s), request.user.pk, ticket["key"], ticket["version"], post["action"],
                json.dumps(items) if items is not None else None, post.get("reason", "").strip(),
                post.get("note", "").strip()])
            # Hold the SQL fences until all private originals have also been verified.
            if post["action"] != "return":
                verify(s)
    except DatabaseError as exc:
        state = getattr(exc.__cause__, "sqlstate", None)
        if state == "42501":
            raise Http404 from None
        if state in ("23514", "23505", "22023", "40001"):
            return HttpResponse("تعذّر تثبيت هذه النسخة. راجع المصدر والنسخة الحالية.", status=409)
        raise
    if post["action"] in ("return", "send"):
        return redirect("test_transactions:project", project_id)
    return redirect("ci-document", project_id, invoice)


def amount_display(sources, originals, items):
    """Exact display only. Never use derived amounts for eligibility."""
    rows = []
    original_total = entered_total = Decimal(0)
    with localcontext() as ctx:
        # Two NUMERIC(20,4) products plus a carry for the two-line sum.
        ctx.prec = 41
        for source, original, item in zip(sources, originals, items, strict=True):
            base = Decimal(original["quantity"]) * Decimal(original["price"])
            entered = Decimal(item["quantity"]) * Decimal(item["price"])
            original_total += base
            entered_total += entered
            difference = entered - base
            rows.append((source, original, item, {
                "original": format(base, "f"), "entered": format(entered, "f"),
                "difference": format(difference, "+f") if difference else "0",
                "changed": bool(difference),
            }))
    return {"rows": rows, "original_total": format(original_total, "f"),
            "entered_total": format(entered_total, "f")}


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def document(request, project_id, invoice):
    s = request.ci_scope
    state = read(request, project_id, invoice)
    if request.method == "POST":
        return transition(request, project_id, invoice)
    eligible = state["eligible"]
    if eligible:
        try:
            verify(s)
        except Http404:
            eligible = False
    history = state["history"]
    items = history[-1]["items"] if history else s["lines"]
    preparing = state["action"] == "prepare"
    reviewing = state["action"] == "review" and state["status"] == "SUBMITTED"
    return render(request, "purchasing/synthetic_staging_invoice.html", {
        "project": project_id, "invoice": invoice, "number": s["number"], "state": state,
        "facts": s["facts"], "profile": s["profile"], "eligible": eligible,
        "assets": originals(s) if eligible else [],
        **amount_display(s["facts"]["rows"], s["lines"], items),
        "edit": eligible and preparing and state["status"] in ("EMPTY", "DRAFT", "RETURNED"),
        "send": eligible and preparing and state["status"] == "DRAFT" and all(i["valid"] for i in items),
        "reviewing": reviewing, "note": history[-1]["note"] if history else "",
        "ticket": signing.dumps({"scope": s["nonce"], "actor": request.user.pk,
                                 "key": str(uuid4()), "version": state["version"]}, salt=SALT),
    })


@never_cache
@login_required
@require_GET
def original(request, project_id, invoice, asset, digest):
    s = request.ci_scope
    if read(request, project_id, invoice)["eligible"]:
        for entry in originals(s):
            if (entry.id, entry.digest) == (asset, digest):
                response = HttpResponse(entry.load(s), content_type="application/pdf")
                response["Content-Disposition"] = "inline"
                return response
    raise Http404
