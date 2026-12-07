"""One predefined stage reference, not technical completion or financial acceptance."""
from decimal import Decimal
import json
from uuid import uuid4

from django import forms
from django.conf import settings
from django.db import DatabaseError, connection
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from apps.access_control.policies import is_internal_employee


class RecordForm(forms.Form):
    source = forms.CharField(label="مرجع المستند الموجود للمرحلة",max_length=160,strip=False)
    request_key = forms.UUIDField(widget=forms.HiddenInput)


class CheckForm(forms.Form):
    snapshot = forms.UUIDField(widget=forms.HiddenInput)
    version = forms.RegexField(r"^V[1-9][0-9]*$",max_length=40,widget=forms.HiddenInput)
    request_key = forms.UUIDField(widget=forms.HiddenInput)


def _scope(request):
    project = getattr(settings, "ERP_MILESTONE_REFERENCE_PROJECT", None)
    assignment = getattr(settings, "ERP_MILESTONE_REFERENCE_ENTITLEMENT", None)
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
        db["NAME"], db["USER"], "127.0.0.1", int(db["PORT"]), settings.ERP_MILESTONE_REFERENCE_OID, 18,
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
    state = json.loads(_sql("SELECT public.contracts_milestone_read(%s,%s,%s)::text", scope),
                       parse_float=Decimal, parse_int=Decimal)
    posted = request.method == "POST"
    action = request.POST.get("action") if posted else None
    if posted and not ((action == "record" and state["for_recorder"]) or (action == "check" and not state["for_recorder"])):
        raise Http404
    selected = action or ("record" if state["for_recorder"] else "check")
    form_type = RecordForm if selected == "record" else CheckForm
    form = form_type(request.POST if posted else None,
        initial={"request_key":uuid4(),"snapshot":state["snapshot"],"version":state["version"]})
    status = 200
    if posted:
        if (request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
            or set(request.POST) - (set(form.fields) | {"action", "csrfmiddlewaretoken"})
            or any(len(values) != 1 for _, values in request.POST.lists())):
            form.is_valid()
            form.add_error(None, "الطلب لا يطابق نموذج توثيق مرجع المرحلة.")
        if form.is_valid():
            fields = form.cleaned_data
            try:
                if action == "record":
                    snapshot = _sql("SELECT public.contracts_milestone_record(%s,%s,%s,%s,%s)",
                        (*scope,fields["request_key"],fields["source"]))
                else:
                    snapshot = _sql("SELECT public.contracts_milestone_check(%s,%s,%s,%s,%s,%s)",
                         (*scope,fields["snapshot"],fields["version"],fields["request_key"]))
            except DatabaseError as exc:
                code = getattr(exc.__cause__, "sqlstate", None)
                if code not in {"22023","23505"}:
                    raise
                status = 409 if code=="23505" else 400
                form.add_error(None, "المرجع أو نسخته غير مطابقين، أو سبق تسجيل الطلب." if status==409 else
                    "راجع صيغة مرجع مستند المرحلة.")
            else:
                return redirect(f"{reverse('synthetic_milestone_reference')}?saved={snapshot}")
        if status == 200:
            status = 400
    context={"state":state,"form":form,"action":selected}
    return render(request, "contracts/milestone_reference.html", context, status=status)
