"""Employee views for the opt-in synthetic invoice entry scope."""
import json
from decimal import Decimal
from uuid import UUID, uuid4

from django import forms
from django.conf import settings
from django.db import DatabaseError, connection
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods

from apps.access_control.policies import is_internal_employee

REASONS = {
    "SUPPLIER_UNAVAILABLE": "المورّد غير متاح.",
    "LINE_HOLD": "مطابقة بند الخدمة غير مكتملة.",
    "PRICE_DIFFERENCE": "سعر الفاتورة مختلف عن مستند الشراء.",
    "ACCEPTED_QUANTITY": "الكمية المقبولة المتاحة لا تكفي.",
    "ORDER_QUANTITY": "الكمية المتاحة في مستند الشراء لا تكفي.",
    "ACCRUAL_OVERLAP": "توجد تغطية استحقاق أخرى أو غير محسومة.",
    "INVALID_COVERAGE": "تغيّرت تغطية قبول الخدمة.",
    "STALE_NET_EVIDENCE": "تغيرت نسخة بنود الفاتورة المثبتة.",
}


class EntryForm(forms.Form):
    acceptance = forms.ChoiceField(label="مستند الشراء وقبول الخدمة")
    supplier_reference = forms.CharField(label="رقم فاتورة المورد", max_length=160)
    quantity = forms.RegexField(r"^[0-9]{1,16}(\.[0-9]{1,4})?$", label="الكمية")
    price = forms.RegexField(r"^[0-9]{1,16}(\.[0-9]{1,4})?$", label="سعر الوحدة بالجنيه")
    net = forms.RegexField(r"^[0-9]{1,18}\.[0-9]{2}$", label="صافي المستند بالجنيه (منزلتان عشريتان)")
    document = forms.CharField(label="مرجع مستند الفاتورة", max_length=160)
    replay_key = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, sources, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["acceptance"].choices = [
            ("", "اختر دليل الشراء وقبول الخدمة"),
            *((item["id"], f'{item["purchase"]} / {item["receipt"]} · {item["item"]} ({item["unit"]})')
              for item in sources),
        ]


def _scope(request):
    project = getattr(settings, "ERP_INVOICE_ENTRY_PROJECT", None)
    if not project or not is_internal_employee(request.user):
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
        db["NAME"], db["USER"], "127.0.0.1", int(db["PORT"]), settings.ERP_INVOICE_ENTRY_DB_OID, 18,
    ):
        raise Http404
    return project


def _call(command, params):
    # Commands are fixed literals in this module, never supplied by the browser.
    try:
        with connection.cursor() as cursor:
            cursor.execute(command, params)
            return json.loads(cursor.fetchone()[0], parse_float=Decimal)
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) == "42501":
            raise Http404 from None
        raise


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def entry(request):
    project = _scope(request)
    scope = (project, request.user.pk)
    sources = _call("SELECT public.purch_entry_sources(%s,%s)::text", scope)
    form = EntryForm(sources, request.POST if request.method == "POST" else None, initial={"replay_key": uuid4()})
    if request.method == "POST" and (
        request.FILES or request.content_type != "application/x-www-form-urlencoded"
        or set(request.POST) - (set(form.fields) | {"csrfmiddlewaretoken"})
        or any(len(values) != 1 for _, values in request.POST.lists())
    ):
        form.is_valid()
        form.add_error(None, "طلب غير مطابق لنموذج إدخال الفاتورة.")
    if request.method == "POST" and form.is_valid():
        fields = form.cleaned_data
        try:
            saved = _call("SELECT public.purch_entry_create(%s,%s,%s,%s,%s,%s,%s,%s,%s)::text", (
                *scope, fields["replay_key"], UUID(fields["acceptance"]), fields["supplier_reference"],
                fields["quantity"], fields["price"], fields["net"], fields["document"],
            ))
        except DatabaseError as exc:
            state = getattr(exc.__cause__, "sqlstate", None)
            if state not in {"22023", "23505"}:
                raise
            form.add_error(None, {
                "22023": "راجع إثبات الشراء والقبول والكمية والصافي قبل الحفظ.",
                "23505": "توجد فاتورة بنفس الرقم أو تغيّرت بيانات طلب محفوظ. افتح نموذجًا جديدًا للمحاولة.",
            }[state])
        else:
            return redirect("invoice_entry_detail", invoice_id=saved["id"])
    invalid = request.method == "POST"
    return render(request, "purchasing/invoice_entry.html", {"form": form}, status=400 if invalid else 200)


@never_cache
@require_GET
def detail(request, invoice_id):
    row = _call("SELECT public.purch_entry_read(%s,%s,%s)::text", (_scope(request), request.user.pk, invoice_id))
    reasons = dict.fromkeys((row.get("reasons") or []) + [
        line["current_reason"] for line in (row.get("lines") or []) if line["current_reason"] != "MATCHED"
    ])
    return render(request, "purchasing/invoice_entry.html", {
        "entry": row, "reasons": [REASONS.get(reason, "يحتاج الدليل إلى تحقق إضافي.") for reason in reasons],
    })


@never_cache
@require_GET
def review_queue(request):
    rows = _call("SELECT public.purch_entry_queue(%s,%s)::text", (_scope(request), request.user.pk))
    return render(request, "purchasing/invoice_entry.html", {"queue": rows})


@never_cache
@require_GET
def landing(request):
    scope = (_scope(request), request.user.pk)
    try:
        _call("SELECT public.purch_entry_queue(%s,%s)::text", scope)
    except Http404:
        # A denied manager command is not evidence of operator permission.
        _call("SELECT public.purch_entry_sources(%s,%s)::text", scope)
        return redirect("invoice_entry")
    return redirect("invoice_entry_queue")
