"""One commissioned invoice. Source completeness and all transitions live in PostgreSQL."""
import json
from decimal import Decimal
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

from apps.purchasing.synthetic_formal_goods_invoice.views import Entries, describe
from apps.test_transactions import storage
from .runtime import verify

PAGE = "purchasing/synthetic_two_inspections.html"
SALT = "ti-event-v1"
LABELS = {
    "OPEN": "محضر ثانٍ للبند الأول",
    "INSPECTED": "أودع المحضر الثاني",
    "EMPTY": "فاتورة جديدة",
    "DRAFT": "مسودة",
    "SUBMITTED": "بانتظار مراجعة المدير",
    "RETURNED": "أعيدت للتصحيح",
    "REVIEWED": "اكتملت المراجعة غير المالية",
}


def query(request, sql, parameters=(), project=None, invoice=None):
    scope = settings.TI_SCOPE
    actor = request.user.pk
    if (not request.is_secure() or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS
            or actor not in (scope["accountant"], scope["manager"], scope["second"]["inspector"])
            or (invoice is not None and actor == scope["second"]["inspector"])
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
    payload = query(request, "SELECT ti.read_scope(%s::jsonb,%s)::text", project=project, invoice=invoice)
    data = json.loads(payload, parse_float=Decimal)
    actors = settings.TI_SCOPE["source"]
    if data["role"] not in ("accountant", "manager", "inspector") or actors[data["role"]] != request.user.pk:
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
        "inspector": data["role"] == "inspector", "project": settings.TI_SCOPE["project"],
        "menu": True, "scope": settings.TI_SCOPE if visible(data) else None,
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
    scope = settings.TI_SCOPE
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
        query(request, """SELECT ti.act(%s::jsonb,%s,%s::uuid,%s::uuid,%s,
              %s::numeric[],%s::numeric[],%s,%s)""", args, project, invoice)
    except ValueError:
        return HttpResponse("راجع الكميات والأسعار وسبب الإرجاع.", status=400)
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) not in {"23505", "23514", "22023", "40001"}:
            raise
        return HttpResponse("لم تُحفظ العملية. أعد فتح الفاتورة وراجع الإصدار والمصدر والبندين.", status=409)
    if args[2] in ("send", "return"):
        return redirect("ti-menu")
    return redirect("ti-document", project, invoice)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def document(request, project, invoice):
    data = read(request, project, invoice)
    if request.method == "POST":
        return transition(request, project, invoice)
    if not visible(data):
        raise Http404
    scope = settings.TI_SCOPE
    ticket = signing.dumps([request.user.pk, scope["nonce"], scope["invoice"],
                            data.get("version"), str(uuid4())], salt=SALT)
    if data["eligible"]:
        for row in data["rows"]:
            for source in row["sources"]:
                pending = Decimal(source["received"]) - Decimal(source["accepted"]) - Decimal(source["rejected"])
                source["pending"] = format(pending, "f")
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
    scope = settings.TI_SCOPE
    digests = {"invoice": scope["digest"], "receipt": scope["source"]["pdf_digest"],
               "second": scope["second"]["digest"]}
    if digest != digests.get(kind):
        raise Http404
    body = bytes(query(request, "SELECT ti.pdf(%s::jsonb,%s,%s,%s)", (kind, digest), project, invoice))
    if sha256(body).hexdigest() != digest:
        raise Http404
    response = HttpResponse(body, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="synthetic-{kind}.pdf"'
    return response


INSPECTION_SALT = "ti-inspect-v1"


class Inspection(forms.Form):
    reference = forms.CharField(label="مرجع المحضر الثاني", max_length=160, strip=False)
    received = forms.DecimalField(label="الوارد", min_value=Decimal("0.0001"), max_digits=20, decimal_places=4)
    accepted = forms.DecimalField(label="المقبول", min_value=Decimal(0), max_digits=20, decimal_places=4)
    rejected = forms.DecimalField(label="المرفوض", min_value=Decimal(0), max_digits=20, decimal_places=4)
    reason = forms.CharField(label="سبب الرفض عند وجود مرفوض", max_length=300, required=False)
    pdf = forms.FileField(label="أصل المحضر الثاني", widget=forms.FileInput(attrs={"accept": "application/pdf"}))


def inspector_scope(request, project):
    data = read(request, project)
    if data["role"] != "inspector" or data["status"] not in ("OPEN", "INSPECTED"):
        raise Http404
    return data


class InspectionUpload:
    """Only opt into private PDF staging on this inspector's route, before CSRF."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, args, kwargs):
        if view_func is inspect and request.method == "POST":
            inspector_scope(request, kwargs["project"])
            request.private_pdf_upload = storage.PrivatePDFUploadHandler(request)
            request.upload_handlers = [request.private_pdf_upload]


def deposit(request, project, binding):
    allowed = {"ticket", "csrfmiddlewaretoken", *Inspection.base_fields} - {"pdf"}
    if (any(k not in allowed or len(v) != 1 for k, v in request.POST.lists())
            or any(k != "pdf" or len(v) != 1 for k, v in request.FILES.lists())):
        raise Http404
    try:
        ticket = signing.loads(request.POST.get("ticket", ""), salt=INSPECTION_SALT, max_age=3600)
    except signing.BadSignature:
        raise Http404 from None
    if ticket[:-1] != binding:
        raise Http404
    form = Inspection(request.POST, request.FILES)
    try:
        if not form.is_valid() or request.private_pdf_upload.error:
            raise ValidationError("Invalid inspection")
        d = form.cleaned_data
        with storage.stage_pdf(d["pdf"]) as staged:
            staged.temporary.stream.seek(0)
            body = staged.temporary.stream.read()
        query(request, "SELECT ti.inspect(%s::jsonb,%s,%s::uuid,%s,%s,%s,%s,%s,%s)",
              (ticket[-1], d["reference"], d["received"], d["accepted"], d["rejected"], d["reason"], body),
              project)
    except ValidationError:
        return HttpResponse("راجع الحقول المطلوبة وأصل المحضر.", status=400)
    except storage.PrivateStorageError:
        return HttpResponse("تعذرت تهيئة أصل المحضر.", status=503)
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) not in {"23505", "23514", "22023", "40001"}:
            raise
        return HttpResponse("لم يُحفظ المحضر. راجع المرجع والكميات والسبب والأصل.", status=409)
    return redirect("ti-inspect", project)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def inspect(request, project):
    data = inspector_scope(request, project)
    s = settings.TI_SCOPE
    binding = [request.user.pk, s["nonce"], s["project"], s["second"]["receipt"], data["approval"]]
    if request.method == "POST":
        return deposit(request, project, binding)
    return render(request, PAGE, {
        "inspector": True, "data": data, "label": LABELS[data["status"]],
        "line": s["source"]["comparison"]["lines"][0],
        "ticket": signing.dumps([*binding, str(uuid4())], salt=INSPECTION_SALT),
        "form": Inspection() if data["status"] == "OPEN" and data["ready"] else None,
    })
