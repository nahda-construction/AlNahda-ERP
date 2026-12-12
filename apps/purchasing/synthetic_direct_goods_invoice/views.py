"""One commissioned invoice. Source completeness and all transitions live in PostgreSQL."""
import json
from decimal import Decimal, localcontext
from hashlib import sha256
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import DatabaseError, connection
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from apps.purchasing.synthetic_formal_goods_invoice.views import Entries
from apps.test_transactions import storage
from .runtime import verify

PAGE = "purchasing/synthetic_direct_goods_invoice.html"
SALT = "dg-event-v1"
LABELS = {
    "OPEN": "بانتظار التسجيل",
    "RECORDED": "سُجّلت واقعة الشراء",
    "INSPECTED": "أودع محضر الفحص",
    "EMPTY": "فاتورة جديدة",
    "DRAFT": "مسودة",
    "SUBMITTED": "بانتظار مراجعة المدير",
    "RETURNED": "أعيدت للتصحيح",
    "REVIEWED": "اكتملت المراجعة غير المالية",
}


def query(request, sql, parameters=(), project=None, invoice=None):
    scope = settings.DG_SCOPE
    actor = request.user.pk
    if (not request.is_secure() or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS
            or actor not in (scope["accountant"], scope["manager"], scope["buyer"], scope["inspector"])
            or (invoice is not None and actor not in (scope["accountant"], scope["manager"]))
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
    payload = query(request, "SELECT dg.read_scope(%s::jsonb,%s)::text", project=project, invoice=invoice)
    data = json.loads(payload, parse_float=Decimal)
    actors = settings.DG_SCOPE
    if data["role"] not in ("accountant", "manager", "inspector", "buyer") or actors[data["role"]] != request.user.pk:
        raise Http404
    return data


def visible(data):
    return data["role"] == "accountant" or (data["role"] == "manager" and data["status"] in ("SUBMITTED", "REVIEWED"))


@never_cache
@login_required
@require_safe
def menu(request):
    data = read(request)
    return render(request, PAGE, {
        "role": data["role"], "project": settings.DG_SCOPE["project"],
        "menu": True, "scope": settings.DG_SCOPE if visible(data) else None,
        "project_name": data["project_name"], "label": LABELS[data["status"]],
    })


def describe(rows):
    """Show both comparisons independently. Only SQL decides whether a version can advance."""
    with localcontext(prec=48):
        total = Decimal(0)
        for row in rows:
            original_qty, original_price = Decimal(row["original_qty"]), Decimal(row["original_price"])
            qty = Decimal(row["entered_qty"]) if row.get("entered_qty") is not None else original_qty
            price = Decimal(row["entered_price"]) if row.get("entered_price") is not None else original_price
            total += qty * price
            row.update(qty=format(qty, "f"), entered=format(price, "f"))
            row["difference"] = format(qty * price - original_qty * original_price, "f")
            delta = price - Decimal(row["price"])
            row["price_difference"] = format(delta, "+f") if delta else "0"
            row["purchase_difference"] = format(delta * qty, "+f") if delta else "0"
            problems = []
            if qty > Decimal(row["available"]):
                problems.append("الكمية تتجاوز المتاح للفوترة")
            if qty != original_qty:
                problems.append("الكمية تختلف عن أصل الفاتورة")
            if price != original_price:
                problems.append("السعر يختلف عن أصل الفاتورة")
            if delta:
                problems.append("السعر يختلف عن سند الشراء")
            row["problem"] = "، ".join(problems)
        return format(total, "f")


def parse(request):
    post = request.POST
    if (request.FILES or getattr(request, "unexpected_file_upload", False)
            or any(len(values) != 1 for _, values in post.lists())):
        raise Http404
    try:
        ticket = signing.loads(post.get("ticket", ""), salt=SALT, max_age=3600)
    except signing.BadSignature:
        raise Http404 from None
    scope = settings.DG_SCOPE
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
        query(request, """SELECT dg.act(%s::jsonb,%s,%s::uuid,%s::uuid,%s,
              %s::numeric[],%s::numeric[],%s,%s)""", args, project, invoice)
    except ValueError:
        return HttpResponse("راجع الكميات والأسعار وسبب الإرجاع.", status=400)
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) not in {"23505", "23514", "22023", "40001"}:
            raise
        return HttpResponse("لم تُحفظ العملية. أعد فتح الفاتورة وراجع الإصدار والمصدر والبندين.", status=409)
    if args[2] in ("send", "return"):
        return redirect("dg-menu")
    return redirect("dg-document", project, invoice)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def document(request, project, invoice):
    data = read(request, project, invoice)
    if request.method == "POST":
        return transition(request, project, invoice)
    if not visible(data):
        raise Http404
    scope = settings.DG_SCOPE
    ticket = signing.dumps([request.user.pk, scope["nonce"], scope["invoice"],
                            data.get("version"), str(uuid4())], salt=SALT)
    accountant = data["role"] == "accountant"
    return render(request, PAGE, {
        "data": data, "scope": scope, "ticket": ticket, "label": LABELS[data["status"]],
        "total": describe(data["rows"]) if data["eligible"] else None,
        "editable": accountant and data["eligible"] and data["status"] in ("EMPTY", "DRAFT", "RETURNED"),
        "deciding": not accountant and data["status"] == "SUBMITTED",
    })


@never_cache
@login_required
@require_safe
def file(request, project, invoice, kind, digest):
    scope = settings.DG_SCOPE
    digests = {"invoice": scope["digest"], "receipt": scope["receipt_digest"],
               "purchase": scope["purchase_digest"]}
    if digest != digests.get(kind):
        raise Http404
    body = bytes(query(request, "SELECT dg.pdf(%s::jsonb,%s,%s,%s)", (kind, digest), project, invoice))
    if sha256(body).hexdigest() != digest:
        raise Http404
    response = HttpResponse(body, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="synthetic-{kind}.pdf"'
    return response


WRITER_SALT = "dg-deposit-v1"


def quantity(label, *, positive=False):
    return forms.DecimalField(label=label, max_digits=20, decimal_places=4,
                              min_value=Decimal("0.0001" if positive else "0"))


class Evidence(forms.Form):
    reference = forms.CharField(max_length=160, strip=False)
    pdf = forms.FileField(label="الأصل الاصطناعي", widget=forms.FileInput(attrs={"accept": "application/pdf"}))


class Purchase(Evidence):
    reason = forms.CharField(label="مبرر قناة الشراء المباشر", max_length=240)
    q1 = quantity("الكمية الأولى", positive=True)
    p1 = quantity("سعر الوحدة الأولى")
    q2 = quantity("الكمية الثانية", positive=True)
    p2 = quantity("سعر الوحدة الثانية")


class Inspection(Evidence):
    received1 = quantity("الوارد", positive=True)
    accepted1 = quantity("المقبول")
    rejected1 = quantity("المرفوض")
    reason1 = forms.CharField(label="سبب الرفض", max_length=240, required=False)
    received2 = quantity("الوارد", positive=True)
    accepted2 = quantity("المقبول")
    rejected2 = quantity("المرفوض")
    reason2 = forms.CharField(label="سبب الرفض", max_length=240, required=False)


def writer_scope(request, project, role):
    data = read(request, project)
    complete = {"buyer": "RECORDED", "inspector": "INSPECTED"}[role]
    if data["role"] != role or data["status"] not in ("OPEN", complete):
        raise Http404
    return data


class DocumentUpload:
    """Use the private PDF handler only on an authorised writer route, before CSRF."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, args, kwargs):
        if view_func is writer and request.method == "POST":
            writer_scope(request, kwargs["project"], kwargs["role"])
            request.private_pdf_upload = storage.PrivatePDFUploadHandler(request)
            request.upload_handlers = [request.private_pdf_upload]


def deposit(request, project, binding, form_type):
    allowed = {"ticket", "csrfmiddlewaretoken", *form_type.base_fields} - {"pdf"}
    if (any(k not in allowed or len(v) != 1 for k, v in request.POST.lists())
            or any(k != "pdf" or len(v) != 1 for k, v in request.FILES.lists())):
        raise Http404
    try:
        ticket = signing.loads(request.POST.get("ticket", ""), salt=WRITER_SALT, max_age=3600)
    except signing.BadSignature:
        raise Http404 from None
    if ticket[:-1] != binding:
        raise Http404
    form = form_type(request.POST, request.FILES)
    try:
        if not form.is_valid() or request.private_pdf_upload.error:
            raise ValidationError("Invalid document")
        d = form.cleaned_data
        with storage.stage_pdf(d["pdf"]) as staged:
            staged.temporary.stream.seek(0)
            body = staged.temporary.stream.read()
        if form_type is Purchase:
            query(request, "SELECT dg.record(%s::jsonb,%s,%s::uuid,%s,%s,%s::numeric[],%s::numeric[],%s)",
                  (ticket[-1], d["reference"], d["reason"], [d["q1"], d["q2"]], [d["p1"], d["p2"]], body),
                  project)
        else:
            pairs = [[d[name + "1"], d[name + "2"]] for name in ("received", "accepted", "rejected", "reason")]
            query(request, """SELECT dg.inspect(%s::jsonb,%s,%s::uuid,%s,
                  %s::numeric[],%s::numeric[],%s::numeric[],%s::text[],%s)""",
                  (ticket[-1], d["reference"], *pairs, body), project)
    except ValidationError:
        return HttpResponse("راجع الحقول المطلوبة وأصل المستند.", status=400)
    except storage.PrivateStorageError:
        return HttpResponse("تعذرت تهيئة أصل المستند.", status=503)
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) not in {"23505", "23514", "22023", "40001"}:
            raise
        return HttpResponse("لم يُحفظ المستند. راجع المرجع والكميات والسبب والأصل.", status=409)
    return redirect("dg-record" if form_type is Purchase else "dg-inspect", project)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def writer(request, project, role):
    data = writer_scope(request, project, role)
    s = settings.DG_SCOPE
    buyer = role == "buyer"
    binding = [request.user.pk, s["nonce"], s["project"], s["purchase"], role]
    if not buyer:
        binding.append(s["receipt"])
    form_type = Purchase if buyer else Inspection
    if request.method == "POST":
        return deposit(request, project, binding, form_type)
    page = "synthetic_direct_goods_purchase.html" if buyer else "synthetic_direct_goods_inspection.html"
    lines = data.get("rows", [])
    if buyer and data["status"] == "OPEN":
        lines = [{"code": row["code"], "unit": row["unit"]} for row in s["lines"]]
    if not buyer and data["status"] == "INSPECTED":
        for row in lines:
            pending = Decimal(row["received"]) - Decimal(row["accepted"]) - Decimal(row["rejected"])
            row["pending"] = format(pending, "f")
    return render(request, "purchasing/" + page, {
        "data": data, "label": LABELS[data["status"]], "lines": lines,
        "permit_ref": s["permit_ref"] if buyer else None, "permit_digest": s["permit_digest"] if buyer else None,
        "ticket": signing.dumps([*binding, str(uuid4())], salt=WRITER_SALT),
        "form": form_type() if data["status"] == "OPEN" and data["ready"] else None,
    })
