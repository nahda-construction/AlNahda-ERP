"""Record one existing direct purchase reference; no new purchase or accounting."""
from uuid import uuid4

from django import forms
from django.conf import settings
from django.db import DatabaseError, connection
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from apps.access_control.policies import is_internal_employee

from ._internal_followup import build_direct_purchase_followup
from .invoice_entry import _call

QUANTITY = r"^[0-9]{1,16}(\.[0-9]{1,4})?$"


class DirectPurchaseProofForm(forms.Form):
    reference = forms.CharField(label="مرجع مستند الشراء الخارجي", max_length=160, strip=False)
    quantity = forms.RegexField(QUANTITY, label="الكمية", strip=False)
    price = forms.RegexField(QUANTITY, label="سعر الوحدة", strip=False)
    replay_key = forms.UUIDField(widget=forms.HiddenInput)


def _scope(request):
    project = getattr(settings, "ERP_DIRECT_PURCHASE_PROOF_PROJECT", None)
    entitlement = getattr(settings, "ERP_DIRECT_PURCHASE_PROOF_ENTITLEMENT", None)
    if not project or not entitlement or not is_internal_employee(request.user):
        raise Http404
    db = settings.DATABASES["default"]
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT current_database(), current_user, host(inet_server_addr()), inet_server_port(),
                   oid, current_setting('server_version_num')::int
            FROM pg_database WHERE datname = current_database()
        """)
        name, role, host, port, oid, version = cursor.fetchone()
    if (name, role, host, port, oid, version // 10000) != (
        db["NAME"], db["USER"], "127.0.0.1", int(db["PORT"]), settings.ERP_DIRECT_PURCHASE_PROOF_OID, 18,
    ):
        raise Http404
    return entitlement, project, request.user.pk


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def entry(request):
    scope = _scope(request)
    context = _call("SELECT public.purch_direct_proof_read(%s,%s,%s)::text", scope)
    posted = request.method == "POST"
    form = DirectPurchaseProofForm(request.POST if posted else None, initial={"replay_key": uuid4()})
    status = 200
    if posted:
        if (
            request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
            or set(request.POST) - (set(form.fields) | {"csrfmiddlewaretoken"})
            or any(len(values) != 1 for _, values in request.POST.lists())
        ):
            form.is_valid()
            form.add_error(None, "الطلب لا يطابق نموذج تسجيل الدليل.")
        if form.is_valid():
            fields = form.cleaned_data
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT public.purch_direct_proof_record(%s,%s,%s,%s,%s,%s,%s)", (
                        *scope, fields["replay_key"], fields["reference"], fields["quantity"], fields["price"],
                    ))
            except DatabaseError as exc:
                state = getattr(exc.__cause__, "sqlstate", None)
                if state == "42501":
                    raise Http404 from exc
                if state not in {"22023", "23505"}:
                    raise
                if state == "23505":
                    status = 409
                    form.add_error(None, "المرجع مستخدم أو الدليل مسجل بالفعل؛ لم يُعدل السجل.")
                else:
                    status = 400
                    form.add_error(None, "راجع المرجع والكمية وسعر الوحدة؛ الحد أربع منازل عشرية والرقم موجب في هذه التجربة.")
            else:
                return redirect("synthetic_direct_purchase_proof")
        if status == 200:
            status = 400
    return render(
        request,
        "purchasing/direct_purchase_proof.html",
        {"state": context, "form": form, "followup": build_direct_purchase_followup(context)},
        status=status,
    )
