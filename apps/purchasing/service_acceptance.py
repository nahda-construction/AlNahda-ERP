"""A single synthetic service-acceptance document, without finance or matching."""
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

from .invoice_entry import _call

QUANTITY = r"^[0-9]{1,16}(\.[0-9]{1,4})?$"


class AcceptanceEvidenceForm(forms.Form):
    reference = forms.CharField(label="مرجع محضر الخدمة الخارجي", max_length=160)
    received = forms.RegexField(QUANTITY, label="الكمية المستلمة")
    accepted = forms.RegexField(QUANTITY, label="الكمية المقبولة")
    rejected = forms.RegexField(QUANTITY, label="الكمية المرفوضة")
    reason = forms.CharField(label="سبب الرفض عند وجود كمية مرفوضة", max_length=240, required=False)
    replay_key = forms.UUIDField(widget=forms.HiddenInput)


def _scope(request):
    project = getattr(settings, "ERP_SERVICE_ACCEPTANCE_PROJECT", None)
    entitlement = getattr(settings, "ERP_SERVICE_ACCEPTANCE_ENTITLEMENT", None)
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
        db["NAME"], db["USER"], "127.0.0.1", int(db["PORT"]), settings.ERP_SERVICE_ACCEPTANCE_OID, 18,
    ):
        raise Http404
    return entitlement, project, request.user.pk


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def entry(request):
    scope = _scope(request)
    context = _call("SELECT public.purch_service_acceptance_read(%s,%s,%s)::text", scope)
    posted = request.method == "POST"
    form = AcceptanceEvidenceForm(request.POST if posted else None, initial={"replay_key": uuid4()})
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
                _call("SELECT public.purch_service_acceptance_record(%s,%s,%s,%s,%s,%s,%s,%s,%s)::text", (
                    *scope, fields["replay_key"], fields["reference"], fields["received"], fields["accepted"],
                    fields["rejected"], fields["reason"],
                ))
            except DatabaseError as exc:
                state = getattr(exc.__cause__, "sqlstate", None)
                if state not in {"22023", "23505"}:
                    raise
                if state == "23505":
                    status = 409
                    form.add_error(None, "المرجع مستخدم أو يوجد دليل سابق لهذا البند؛ لم يُعدل السجل.")
                else:
                    status = 400
                    form.add_error(None, "راجع الكميات والمرجع. اكتب سببًا للرفض عند وجود كمية مرفوضة.")
            else:
                return redirect("synthetic_service_acceptance")
        if status == 200:
            status = 400
    from ._direct_purchase_journey import build_service_acceptance_followup

    return render(
        request,
        "purchasing/service_acceptance.html",
        {
            "state": context,
            "form": form,
            "followup": build_service_acceptance_followup(context),
        },
        status=status,
    )
