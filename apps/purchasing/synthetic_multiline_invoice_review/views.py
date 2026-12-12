"""Read two fixed service sources and append only nonfinancial review events."""
import json
import re
from decimal import Decimal, localcontext
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, connection, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from apps.access_control.policies import Action, projects_for

SALT = "multiline-115-revision"
LABELS = {"NEW": "إنشاء مسودة", "DRAFT": "مسودة", "SENT": "بانتظار المراجعة",
          "RETURNED": "أعيدت للتصحيح", "REVIEWED": "تمت المراجعة"}


class Conflict(Exception):
    pass


def run(actor, project, invoice, command="read", ticket=None, data=None):
    s = settings.ML_SCOPE
    if (str(project) != s["project"] or str(invoice) != s["invoice"]
            or actor.pk not in (s["preparer"], s["manager"])
            or not projects_for(actor, Action.VIEW_TEST_TRANSACTION).filter(pk=project).exists()):
        raise Http404
    version = digest = key = None
    if command != "read":
        try:
            user, target, version, digest, key = signing.loads(ticket, salt=SALT, max_age=3600)
        except signing.BadSignature:
            raise Http404 from None
        if user != actor.pk or target != str(invoice):
            raise Http404
    try:
        with transaction.atomic(), connection.cursor() as c:
            c.execute("""
                SELECT current_user,session_user,current_database(),d.oid,host(inet_server_addr()),
                    current_setting('server_version_num')::int/10000,
                    r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolbypassrls OR r.rolreplication
                    OR r.oid=d.datdba OR has_schema_privilege('public','CREATE')
                    OR EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
                    OR EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace AND relowner=r.oid)
                    OR has_any_column_privilege('public.ml_event','SELECT,INSERT,UPDATE')
                FROM pg_database d, pg_roles r WHERE datname=current_database() AND r.rolname=current_user
            """)
            if c.fetchone() != ("ml_web", "ml_web", s["database"], s["oid"], "127.0.0.1", 18, False):
                raise Http404
            c.execute("SELECT public.ml_review(%s::jsonb,%s,%s,%s,%s,%s::uuid,%s::jsonb)::text",
                      [json.dumps(s), actor.pk, command, version, digest, key, json.dumps(data)])
            return json.loads(c.fetchone()[0])
    except DatabaseError as exc:
        code = getattr(exc.__cause__, "sqlstate", None)
        if code == "42501":
            raise Http404 from None
        if code in ("40001", "23514", "22023"):
            raise Conflict from None
        raise


def menu(actor, project):
    s = settings.ML_SCOPE
    try:
        state = run(actor, project, s["invoice"])
    except Http404:
        return None
    return dict(invoice=s["invoice"], number=s["number"], label=LABELS[state["state"]])


def parse(post):
    if any(len(v) != 1 for _, v in post.lists()):
        raise ValueError
    command = post.get("command")
    fields = {"command", "ticket", "csrfmiddlewaretoken"}
    data = None
    if command == "save":
        data = []
        for source in settings.ML_SCOPE["sources"]:
            line = source["line"]
            row = {"line": line}
            for name in ("qty", "price", "net"):
                field = name + "_" + line
                fields.add(field)
                value = post.get(field, "").strip()
                pattern = r"[0-9]{1,18}(?:[.][0-9]{1,2})?" if name == "net" else r"[0-9]{1,16}(?:[.][0-9]{1,4})?"
                if not re.fullmatch(pattern, value):
                    raise ValueError
                row[name] = value
            data.append(row)
    elif command == "return":
        fields.add("note")
        note = post.get("note", "").strip()
        if not 1 <= len(note) <= 240:
            raise ValueError
        data = {"note": note}
    elif command not in ("send", "review"):
        raise ValueError
    if set(post) != fields:
        raise ValueError
    return command, data


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def document(request, project_id, invoice):
    args = request.user, project_id, invoice
    if request.method == "POST":
        if request.FILES:
            raise Http404
        try:
            cmd, data = parse(request.POST)
            run(*args, cmd, request.POST["ticket"], data)
        except ValueError:
            return HttpResponse("تحقق من الكميات والأسعار والصافي أو سبب الإرجاع.", status=400)
        except Conflict:
            return HttpResponse("لم تُنفذ العملية. أعد فتح الفاتورة وراجع الإصدار والدليل وفروق البنود.", status=409)
        return redirect("test_transactions:project", project_id) if cmd == "return" else redirect(
            "ml-document", project_id, invoice)

    view = run(*args)
    ticket = signing.dumps([request.user.pk, str(invoice), view["version"], view["digest"], str(uuid4())], salt=SALT)
    editable = not view["manager"] and view["state"] in ("NEW", "DRAFT", "RETURNED")
    editing = editable and (view["state"] != "DRAFT" or "edit" in request.GET)
    total = expected = Decimal(0)
    blocked = view["stale"] or not view["original_ok"]
    with localcontext(prec=48):
        for i, source in enumerate(view["sources"]):
            qty, price = source["available"], source["price"]
            source["price_source"] = price
            product = Decimal(qty) * Decimal(price)
            if view["items"]:
                source.update(view["items"][i])
                total += Decimal(source["net"])
                expected += Decimal(source["expected"])
            else:
                source.update(qty=qty, price=price, net=f"{product:.2f}" if product == product.quantize(Decimal(".01")) else "")
            blocked |= not source["proof_ok"] or bool(source.get("problem"))
    return render(request, "purchasing/synthetic_multiline_invoice_review.html", {
        **view, "scope": settings.ML_SCOPE, "label": LABELS[view["state"]], "ticket": ticket,
        "editing": editing, "blocked": blocked, "total": f"{total:.2f}", "expected": format(expected, "f"),
    })


@never_cache
@login_required
@require_GET
def attachment(request, project_id, invoice, slot, ticket):
    if slot not in ("1", "2", "original"):
        raise Http404
    try:
        payload = run(request.user, project_id, invoice, "file", ticket, {"slot": slot})
    except Conflict:
        raise Http404 from None
    response = HttpResponse(bytes.fromhex(payload), content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="synthetic-' + slot + '.pdf"'
    return response
