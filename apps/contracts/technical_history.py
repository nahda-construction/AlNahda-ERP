"""Two checked sequential snapshots, never a financial acceptance."""
from decimal import Decimal
import json
from uuid import uuid4

from django import forms
from django.conf import settings
from django.db import DatabaseError, connection
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from apps.access_control.policies import is_internal_employee


class RecordForm(forms.Form):
    ordinal = forms.IntegerField(min_value=1,max_value=2,widget=forms.HiddenInput)
    predecessor = forms.UUIDField(required=False,widget=forms.HiddenInput)
    source = forms.CharField(label="مرجع مستند القياس الفني", max_length=160, strip=False)
    quantity = forms.RegexField(r"^[0-9]{1,16}(\.[0-9]{1,4})?$", label="الكمية الحالية (م²)", strip=False)
    execution_document_date = forms.DateField(
        label="تاريخ التنفيذ الوارد في المستند (اختياري)", required=False,
        input_formats=["%Y-%m-%d"], widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    request_key = forms.UUIDField(widget=forms.HiddenInput)


class CheckForm(forms.Form):
    snapshot = forms.UUIDField(widget=forms.HiddenInput)
    request_key = forms.UUIDField(widget=forms.HiddenInput)


def _scope(request):
    project = getattr(settings, "ERP_TECHNICAL_HISTORY_PROJECT", None)
    assignment = getattr(settings, "ERP_TECHNICAL_HISTORY_ENTITLEMENT", None)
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
        db["NAME"], db["USER"], "127.0.0.1", int(db["PORT"]), settings.ERP_TECHNICAL_HISTORY_OID, 18,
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
    state = json.loads(_sql("SELECT public.contracts_history_read(%s,%s,%s)::text", scope),
                       parse_float=Decimal, parse_int=Decimal)
    posted = request.method == "POST"
    action = request.POST.get("action") if posted else None
    if posted and not ((action == "record" and state["for_recorder"]) or (action == "check" and not state["for_recorder"])):
        raise Http404
    selected = action or ("record" if state["for_recorder"] else "check")
    form_type = RecordForm if selected == "record" else CheckForm
    form = form_type(request.POST if posted else None,
        initial={"request_key":uuid4(),"ordinal":state["next_ordinal"],
                 "predecessor":state["predecessor"],"snapshot":state["pending"]})
    status = 200
    if posted:
        if (request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
            or set(request.POST) - (set(form.fields) | {"action", "csrfmiddlewaretoken"})
            or any(len(values) != 1 for _, values in request.POST.lists())):
            form.is_valid()
            form.add_error(None, "الطلب لا يطابق نموذج الحصر الفني.")
        if form.is_valid():
            fields = form.cleaned_data
            try:
                if action == "record":
                    documentary_date = fields["execution_document_date"]
                    quantity_abi = fields["quantity"]
                    if documentary_date is not None:
                        quantity_abi = f"{documentary_date.isoformat()}|{quantity_abi}"
                    snapshot = _sql("SELECT public.contracts_history_record(%s,%s,%s,%s,%s::smallint,%s,%s,%s)",
                        (*scope,fields["request_key"],fields["ordinal"],fields["predecessor"],fields["source"],quantity_abi))
                else:
                    _sql("SELECT public.contracts_history_check(%s,%s,%s,%s,%s)",
                         (*scope,fields["snapshot"],fields["request_key"]))
                    snapshot = fields["snapshot"]
            except DatabaseError as exc:
                code = getattr(exc.__cause__, "sqlstate", None)
                if code not in {"22023","23505"}:
                    raise
                status = 409 if code=="23505" else 400
                form.add_error(None, "الحصر أو نسخته أو تسلسله غير متاح للتسجيل." if status==409 else
                    "راجع الكمية والمرجع. الحد الفني في هذا الاختبار ١٠٠ م² تراكميًا.")
            else:
                return redirect(f"{reverse('synthetic_technical_history')}?saved={snapshot}")
        if status == 200:
            status = 400
    # Render action timestamps already returned by the authoritative scoped SQL reader.
    # Execution-document dates remain independent historical claims, not action times.
    for item in state["history"]:
        item["recorded_display"] = parse_datetime(item["recorded_at"])
        item["checked_display"] = parse_datetime(item["checked_at"]) if item["checked_at"] else None
    saved = request.GET.get("saved")
    saved_in_history = next((item for item in state["history"] if item["id"]==saved),None)
    # The URL selects a visible history row; it is never evidence of a new action.
    context={"state":state,"form":form,"action":selected,"saved":saved_in_history}
    return render(request, "contracts/technical_history.html", context, status=status)
