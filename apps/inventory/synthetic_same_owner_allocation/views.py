"""C02-07. Same-owner allocation in a signed, disposable lab only."""
import json
from decimal import Decimal
from uuid import uuid4

import psycopg
from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

PAGE = "inventory/synthetic_same_owner_allocation.html"


class Send(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput)
    quantity = forms.DecimalField(label="كمية التخصيص", min_value=Decimal("0.0001"), max_digits=14, decimal_places=4)


class Confirm(Send):
    version = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["quantity"].widget = forms.HiddenInput()


def access(request, project_id, document_id=None):
    scope = settings.A07_SCOPE
    actor = request.user.pk
    if (not request.is_secure() or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS
            or actor not in (scope["sender"], scope["receiver"])
            or (project_id is not None and str(project_id) != scope["project"])):
        raise Http404
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT a07.read_scope(%s::jsonb,%s)::text", [json.dumps(scope), actor])
            payload, = cursor.fetchone()
    except DatabaseError as exc:
        if isinstance(exc.__cause__, psycopg.errors.InsufficientPrivilege):
            raise Http404 from None
        raise
    if payload is None:
        raise Http404
    data = json.loads(payload, parse_float=Decimal)
    if data["role"] != ("sender" if actor == scope["sender"] else "receiver"):
        raise Http404
    document = None
    if document_id is not None:
        document = next((d for d in data["documents"] if d["id"] == str(document_id)), None)
        if not document:
            raise Http404
    sites = (("src", "المخزون العام", data["source_name"], data["src"]),
             ("dst", "مخزون المشروع", data["destination_name"], data["dst"]))
    return dict(data=data, project=scope["project"], document=document, unit=scope["unit"], sites=sites)


@never_cache
@login_required
@require_safe
def projects(request, project_id=None):
    return render(request, PAGE, dict(access(request, project_id), menu=project_id is None))


def submit(request, project_id, form, document_id=None):
    if request.FILES or getattr(request, "unexpected_file_upload", False):
        raise Http404
    if any(k not in {*form.fields, "csrfmiddlewaretoken"} or len(v) != 1
           for k, v in request.POST.lists()):
        raise Http404
    if not form.is_valid():
        return render(request, PAGE, dict(access(request, project_id, document_id),
                      error="راجع بيانات الطلب.", form=form if not document_id else None), status=400)
    values = form.cleaned_data
    args = [json.dumps(settings.A07_SCOPE), request.user.pk, values["key"]]
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            if document_id is None:
                cursor.execute("SELECT a07.send(%s::jsonb,%s,%s,%s)", [*args, values["quantity"]])
            else:
                cursor.execute("SELECT a07.confirm(%s::jsonb,%s,%s,%s,%s,%s)",
                               [*args, document_id, values["version"], values["quantity"]])
            saved, = cursor.fetchone()
    except DatabaseError as exc:
        if isinstance(exc.__cause__, psycopg.errors.InsufficientPrivilege):
            raise Http404 from None
        retry = isinstance(exc.__cause__, psycopg.errors.SerializationFailure)
        if retry:
            error = "تعذر إتمام العملية. أعد المحاولة بنفس الطلب."
        elif isinstance(exc.__cause__, psycopg.errors.UniqueViolation):
            error = "الطلب لا يطابق البيانات أو النسخة المسجلة."
        elif isinstance(exc.__cause__, psycopg.errors.CheckViolation):
            error = "تعذر التخصيص. راجع الكمية ورصيد الموقع وإثبات القيمة."
        else:
            raise
        # Re-read under the current assignment after the failed transaction.
        ctx = access(request, project_id, document_id)
        if retry and document_id is None:
            ctx["form"] = form
        elif retry and ctx["document"]["status"] == "PENDING_RECEIPT":
            ctx["confirm"] = Confirm(initial={"key": values["key"], "version": ctx["document"]["version"],
                                              "quantity": ctx["document"]["quantity"]})
        return render(request, PAGE, dict(ctx, error=error), status=409)
    return redirect("a07-detail", project_id, saved)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def send(request, project_id):
    ctx = access(request, project_id)
    if ctx["data"]["role"] != "sender":
        raise Http404
    if request.method == "POST":
        return submit(request, project_id, Send(request.POST))
    return render(request, PAGE, dict(ctx, form=Send(initial={"key": uuid4()})))


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def detail(request, project_id, document_id):
    ctx = access(request, project_id, document_id)
    document = ctx["document"]
    if request.method == "POST":
        if ctx["data"]["role"] != "receiver":
            raise Http404
        # The same confirmation key may be replayed after completion. The
        # database compares the original payload under lock before returning.
        return submit(request, project_id, Confirm(request.POST), document_id)
    if ctx["data"]["role"] == "receiver" and document["status"] == "PENDING_RECEIPT":
        ctx["confirm"] = Confirm(initial={
            "key": uuid4(), "version": document["version"], "quantity": document["quantity"],
        })
    return render(request, PAGE, ctx)
