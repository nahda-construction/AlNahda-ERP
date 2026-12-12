"""A single two-line request. PostgreSQL revalidates each command under lock."""
from decimal import Decimal
import json
from uuid import uuid4

import psycopg
from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from apps.test_transactions import storage
from .runtime import checked_connection, verify

PAGE = "purchasing/synthetic_formal_order_inspection.html"


def quantity(label, *, positive=False):
    minimum = Decimal("0.0001") if positive else Decimal("0")
    return forms.DecimalField(label=label, min_value=minimum, max_digits=20, decimal_places=4)


class Command(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)


class Submission(Command):
    previous = forms.UUIDField(widget=forms.HiddenInput, required=False)
    q1 = quantity("الكمية المطلوبة للبند الأول", positive=True)
    q2 = quantity("الكمية المطلوبة للبند الثاني", positive=True)
    reference = forms.CharField(required=False, max_length=160, strip=False)


class Decision(Command):
    version = forms.UUIDField(widget=forms.HiddenInput)
    fingerprint = forms.CharField(max_length=64, strip=False, widget=forms.HiddenInput)
    reason = forms.CharField(label="سبب الإرجاع", max_length=240, required=False)
    action = forms.ChoiceField(choices=[("return", "إرجاع"), ("approve", "اعتماد")])


class Inspection(Command):
    version = forms.UUIDField(widget=forms.HiddenInput)
    received1 = quantity("الوارد", positive=True)
    accepted1 = quantity("المقبول")
    rejected1 = quantity("المرفوض")
    reason1 = forms.CharField(label="سبب رفض البند الأول", max_length=240, required=False)
    received2 = quantity("الوارد", positive=True)
    accepted2 = quantity("المقبول")
    rejected2 = quantity("المرفوض")
    reason2 = forms.CharField(label="سبب رفض البند الثاني", max_length=240, required=False)
    pdf = forms.FileField(label="أصل المحضر الاصطناعي", widget=forms.FileInput(attrs={"accept": "application/pdf"}))


def access(request, project, role=None):
    s = settings.FO_SCOPE
    actor = request.user.pk
    if (not request.is_secure() or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS
            or (project is not None and str(project) != s["project"])
            or actor not in (s["proposer"], s["manager"], s["inspector"])
            or (role and actor != s[role])):
        raise Http404
    try:
        with connection.cursor() as cursor:
            verify(cursor, s, "fo_web")
            cursor.execute("SELECT fo.read_scope(%s::jsonb,%s)::text", [json.dumps(s), actor])
            raw, = cursor.fetchone()
    except DatabaseError as exc:
        if isinstance(exc.__cause__, psycopg.errors.InsufficientPrivilege):
            raise Http404 from None
        raise
    if raw is None:
        raise Http404
    data = json.loads(raw, parse_float=Decimal)
    if data["role"] not in ("proposer", "manager", "inspector") or s[data["role"]] != actor:
        raise Http404
    return data


class InspectionUpload:
    """Opt in only this authorised view before CSRF parses its multipart body.

    The existing TransactionRequestMiddleware owns private_pdf_upload cleanup.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, args, kwargs):
        if view_func is inspect and request.method == "POST":
            data = access(request, kwargs["project"], "inspector")
            if data["status"] not in ("APPROVED", "INSPECTED"):
                raise Http404
            request.private_pdf_upload = storage.PrivatePDFUploadHandler(request)
            request.upload_handlers = [request.private_pdf_upload]


def display(request, data, *, menu=False, error="", status=200):
    s = settings.FO_SCOPE
    ctx = dict(data=data, project=s["project"], menu=menu, error=error,
               comparison=s["comparison"], fingerprint=s["fingerprint"])
    if not menu and not error:
        role, stage = data["role"], data["status"]
        if role == "proposer" and stage in ("EMPTY", "RETURNED"):
            ctx["submission"] = Submission(initial={"previous": data.get("version")})
        elif role == "manager" and stage == "SUBMITTED":
            ctx["decision"] = Decision(initial={"version": data["version"], "fingerprint": s["fingerprint"]})
        elif role == "inspector" and stage == "APPROVED":
            ctx["inspection"] = Inspection(initial={"version": data["version"]})
    return render(request, PAGE, ctx, status=status)


@never_cache
@login_required
@require_safe
def workspace(request, project=None):
    return display(request, access(request, project), menu=project is None)


def write(form, actor):
    """Login, routine and SQL arguments are server-selected, never posted ACLs."""
    scope = settings.FO_SCOPE
    values = form.cleaned_data
    args = [json.dumps(scope), actor, values["key"]]
    db = settings.DATABASES["default"]
    if isinstance(form, Submission):
        with connection.cursor() as cursor:
            verify(cursor, scope, "fo_web")
            cursor.execute("SELECT fo.submit(%s::jsonb,%s,%s,%s,%s,%s,%s)",
                           [*args, values["previous"], values["q1"], values["q2"], values["reference"]])
            return cursor.fetchone()[0]
    args.append(values["version"])
    if isinstance(form, Decision):
        with checked_connection(db, scope, "fo_approve", settings.FO_APPROVE_PASSWORD) as cursor:
            cursor.execute("SELECT fo.decide(%s::jsonb,%s,%s,%s,%s,%s,%s)",
                           [*args, values["fingerprint"], values["action"], values["reason"]])
            return cursor.fetchone()[0]
    with storage.stage_pdf(values["pdf"]) as staged:
        staged.temporary.stream.seek(0)
        body = staged.temporary.stream.read()
    rows = [[values[field + "1"], values[field + "2"]]
            for field in ("received", "accepted", "rejected", "reason")]
    with checked_connection(db, scope, "fo_inspect", settings.FO_INSPECT_PASSWORD) as cursor:
        cursor.execute("SELECT fo.inspect(%s::jsonb,%s,%s,%s,%s::numeric[],%s::numeric[],%s::numeric[],%s::text[],%s)",
                       [*args, *rows, body])
        return cursor.fetchone()[0]


def process(request, project, role, form_type):
    access(request, project, role)
    form = form_type(request.POST, request.FILES)
    if (getattr(request, "unexpected_file_upload", False)
            or any(k not in {*form.fields, "csrfmiddlewaretoken"} or k == "pdf" or len(v) != 1
                   for k, v in request.POST.lists())
            or any(form_type is not Inspection or k != "pdf" or len(v) != 1 for k, v in request.FILES.lists())):
        raise Http404
    try:
        if not form.is_valid() or (form_type is Inspection and request.private_pdf_upload.error):
            raise ValidationError("Invalid input")
        if not write(form, request.user.pk):
            raise Http404
    except ValidationError:
        message, status = "راجع الحقول المطلوبة وصحة المرفق إن لزم.", 400
    except storage.PrivateStorageError:
        message, status = "تعذرت تهيئة أصل المحضر.", 503
    except (DatabaseError, psycopg.Error) as exc:
        cause = exc.__cause__ if isinstance(exc, DatabaseError) else exc
        if isinstance(cause, psycopg.errors.InsufficientPrivilege):
            raise Http404 from None
        if not isinstance(cause, (psycopg.errors.UniqueViolation, psycopg.errors.CheckViolation,
                                  psycopg.errors.SerializationFailure)):
            raise
        message, status = "لم يُحفظ الطلب. راجع الإصدار والدليل والكميات قبل إعادة المحاولة.", 409
    else:
        return redirect("fo-project", project)
    return display(request, access(request, project, role), error=message, status=status)


@never_cache
@login_required
@require_POST
def submit(request, project):
    return process(request, project, "proposer", Submission)


@never_cache
@login_required
@require_POST
def decision(request, project):
    return process(request, project, "manager", Decision)


@never_cache
@login_required
@require_POST
def inspect(request, project):
    return process(request, project, "inspector", Inspection)
