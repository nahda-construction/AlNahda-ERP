"""Narrow synthetic technical measurement entry and exact-snapshot checking."""
from decimal import Decimal
import json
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


class RecordForm(forms.Form):
    source = forms.CharField(label="مرجع مستند القياس الفني", max_length=160, strip=False)
    quantity = forms.RegexField(r"^[0-9]{1,16}(\.[0-9]{1,4})?$", label="الكمية الحالية (م²)", strip=False)
    request_key = forms.UUIDField(widget=forms.HiddenInput)


class CheckForm(forms.Form):
    snapshot = forms.UUIDField(widget=forms.HiddenInput)
    request_key = forms.UUIDField(widget=forms.HiddenInput)


def _scope(request):
    project = getattr(settings, "ERP_TECHNICAL_MEASURE_PROJECT", None)
    assignment = getattr(settings, "ERP_TECHNICAL_MEASURE_ENTITLEMENT", None)
    if not project or not assignment or not is_internal_employee(request.user):
        raise Http404
    db = settings.DATABASES["default"]
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT current_database(), current_user, host(inet_server_addr()), inet_server_port(),
                   oid, current_setting('server_version_num')::int
            FROM pg_database WHERE datname=current_database()
        """)
        name, role, host, port, oid, version = cursor.fetchone()
    if (name, role, host, port, oid, version // 10000) != (
        db["NAME"], db["USER"], "127.0.0.1", int(db["PORT"]), settings.ERP_TECHNICAL_MEASURE_OID, 18,
    ):
        raise Http404
    return assignment, project, request.user.pk


def _sql(query, params):
    try:
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchone()[0]
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) == "42501":
            raise Http404 from exc
        raise


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def entry(request):
    scope = _scope(request)
    state = json.loads(
        _sql("SELECT public.contracts_technical_read(%s,%s,%s)::text", scope),
        parse_float=Decimal, parse_int=Decimal,
    )
    posted = request.method == "POST"
    action = request.POST.get("action") if posted else None
    if posted and not ((action == "record" and state["can_record"]) or (action == "check" and state["can_check"])):
        raise Http404
    selected = action or ("record" if state["can_record"] else "check")
    form_type = RecordForm if selected == "record" else CheckForm
    form = form_type(request.POST if posted else None, initial={"request_key": uuid4(), "snapshot": state["snapshot"]})
    status = 200
    if posted:
        if (request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
            or set(request.POST) - (set(form.fields) | {"action", "csrfmiddlewaretoken"})
            or any(len(values) != 1 for _, values in request.POST.lists())):
            form.is_valid()
            form.add_error(None, "الطلب لا يطابق نموذج القياس الفني.")
        if form.is_valid():
            fields = form.cleaned_data
            try:
                if action == "record":
                    _sql("SELECT public.contracts_technical_record(%s,%s,%s,%s,%s,%s)",
                         (*scope, fields["request_key"], fields["source"], fields["quantity"]))
                else:
                    _sql("SELECT public.contracts_technical_check(%s,%s,%s,%s,%s)",
                         (*scope, fields["snapshot"], fields["request_key"]))
            except DatabaseError as exc:
                state_code = getattr(exc.__cause__, "sqlstate", None)
                if state_code not in {"22023", "23505"}:
                    raise
                status = 409 if state_code == "23505" else 400
                form.add_error(None, "الإصدار غير مطابق أو سبق التسجيل." if status == 409 else
                               "راجع الكمية والمرجع. الحد الفني في هذه التجربة ١٠٠ م² تراكميًا.")
            else:
                return redirect("synthetic_technical_measure")
        if status == 200:
            status = 400
    return render(request, "contracts/technical_measure.html",
                  {"state": state, "form": form, "action": selected}, status=status)
