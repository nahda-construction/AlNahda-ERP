"""Synthetic supplier invoice review, through the existing signed entry scope."""
import json
from uuid import UUID, uuid4

from django import forms
from django.core import signing
from django.db import DatabaseError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods

from .invoice_entry import EntryForm, _call
from .invoice_workflow import _policy_scope, _sources

TEMPLATE = "purchasing/invoice_workflow.html"
FIELDS = {
    "quantity": "الكمية",
    "price": "سعر الوحدة",
    "net": "صافي المستند",
    "document": "مرجع مستند الفاتورة",
}


class SourceValuesForm(forms.Form):
    quantity = EntryForm.base_fields["quantity"]
    price = EntryForm.base_fields["price"]
    net = EntryForm.base_fields["net"]
    document = EntryForm.base_fields["document"]
    quote_token = forms.CharField(widget=forms.HiddenInput, max_length=4096)
    confirm_source = forms.BooleanField(
        label="أؤكد أن القيم المتروكة فارغة تطابق الأرقام المعروضة من المصدر", required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ("quantity", "price", "net"):
            self.fields[field].required = False


class SubmissionForm(SourceValuesForm):
    supplier_reference = EntryForm.base_fields["supplier_reference"]
    acceptance = forms.UUIDField(widget=forms.HiddenInput)
    replay_key = EntryForm.base_fields["replay_key"]


class CorrectionForm(SourceValuesForm):
    correction_reason = forms.CharField(label="سبب تغيّر مرجع المستند", required=False, max_length=500)
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class RevisionForm(forms.Form):
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class ApprovalForm(RevisionForm):
    approval_token = forms.CharField(widget=forms.HiddenInput, max_length=2048)


class DecisionForm(RevisionForm):
    action = forms.ChoiceField(choices=(("return", "إرجاع للمعِد"), ("review", "إتمام المراجعة")))
    note = forms.CharField(label="سبب الإرجاع", required=False, max_length=500, widget=forms.Textarea)


def _review(scope, command, invoice=None, expected=None, data=None):
    return _call("SELECT coalesce(public.synthetic_invoice_review(%s,%s,%s,%s,%s,%s,%s::jsonb)::text, 'null')",
                 (*scope, command, invoice, expected, json.dumps(data)))


def _form_valid(request, form):
    valid = form.is_valid()
    if (request.FILES or request.content_type != "application/x-www-form-urlencoded"
        or set(request.POST) - (set(form.fields) | {"csrfmiddlewaretoken"})
        or any(len(values) != 1 for _, values in request.POST.lists())):
        form.add_error(None, "طلب غير مطابق للنموذج.")
        return False
    return valid


def _quote(scope, source_id, bound_to):
    value = _review(scope, "quote", source_id)
    if value is None:
        return None, None
    token = signing.dumps([str(part) for part in (*scope, source_id, bound_to)] + [value],
                          salt="erp.synthetic-invoice-review-quote", compress=True)
    return value, token


def _bind_quote(data, scope, source_id, bound_to, form):
    try:
        snapshot = signing.loads(data.pop("quote_token"), salt="erp.synthetic-invoice-review-quote", max_age=1800)
        if snapshot[:-1] != [str(part) for part in (*scope, source_id, bound_to)]:
            raise signing.BadSignature
    except signing.BadSignature:
        form.add_error(None, "أعد عرض المصدر قبل تأكيد قيم الفاتورة.")
        return False
    data["quote"] = snapshot[-1]
    return True


def _approval_subject(scope, invoice_id, sequence):
    return [str(part) for part in (*scope, invoice_id, sequence)]


def _bind_approval(token, scope, invoice_id, sequence, form):
    try:
        subject, binding = signing.loads(token, salt="erp.synthetic-invoice-review-approval", max_age=1800)
        if subject != _approval_subject(scope, invoice_id, sequence):
            raise signing.BadSignature
    except (signing.BadSignature, TypeError, ValueError):
        form.add_error(None, "أعد فتح تفاصيل الفاتورة لمراجعة دليل الاعتماد.")
        return None
    return binding


def _save(scope, command, target, expected, data, form):
    try:
        _review(scope, command, target, expected, data)
    except DatabaseError as exc:
        messages = {
            "22023": "راجع حقول الفاتورة أو سبب الإرجاع أو نتيجة المطابقة.",
            "23505": "توجد فاتورة محفوظة بهذا الرقم.",
            "40001": "تغيّرت حالة الفاتورة أو بيانات المصدر. أعد فتح الصفحة وراجع القيم.",
        }
        state = getattr(exc.__cause__, "sqlstate", None)
        message = messages.get(state)
        if command == "approve" and state == "23514":
            message = "تعذّر حفظ الاستحقاق. لم يُسجّل اعتماد أو قيد."

        if not message:
            raise
        form.add_error(None, message)
        return False
    return True


def _attachment(scope, command, target):
    payload = _review(scope, command, target)
    if payload is None:
        raise Http404
    return HttpResponse(
        bytes.fromhex(payload), content_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="service-acceptance.pdf"',
                 "X-Content-Type-Options": "nosniff"},
    )


def _page(request, context, status=200):
    return render(request, TEMPLATE, {"review_cycle": True, **context}, status=status)


@never_cache
@require_GET
def landing(request):
    role = _review(_policy_scope(request), "scope")
    return redirect("invoice_workflow_entry" if role == "OPERATOR" else "invoice_workflow_queue")


@never_cache
@require_GET
def queue(request):
    scope = _policy_scope(request)
    return _page(request, {"items": _review(scope, "list"), "role": _review(scope, "scope")})


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def entry(request):
    scope = _policy_scope(request)
    if _review(scope, "scope") != "OPERATOR":
        raise Http404
    sources = _sources(scope)
    candidate = request.GET.get("acceptance") if request.method == "GET" else request.POST.get("acceptance")
    if not candidate:
        if request.method == "POST":
            raise Http404
        return _page(request, {"source_options": EntryForm(sources)["acceptance"]})
    if not any(item["id"] == candidate for item in sources):
        raise Http404
    source_id = UUID(candidate)
    if request.method == "GET" and request.GET.get("attachment") == "1":
        return _attachment(scope, "source_attachment", source_id)
    quote, token = _quote(scope, source_id, "new")
    form = SubmissionForm(request.POST if request.method == "POST" else None,
                          initial={"acceptance": source_id, "replay_key": uuid4(), "quote_token": token})
    if request.method == "POST" and _form_valid(request, form):
        data = form.cleaned_data.copy()
        target = data.pop("replay_key")
        data["acceptance"] = str(data["acceptance"])
        if _bind_quote(data, scope, source_id, "new", form) and _save(scope, "submit", target, 0, data, form):
            return redirect("invoice_workflow_detail", invoice_id=target)
    status = 400 if request.method == "POST" else 200 if quote else 409
    return _page(request, {"entry_form": form, "quote": quote, "source_id": source_id}, status=status)


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def detail(request, invoice_id):
    scope = _policy_scope(request)
    if request.method == "GET" and request.GET.get("attachment") == "1":
        return _attachment(scope, "attachment", invoice_id)
    events = _review(scope, "read", invoice_id)
    role = _review(scope, "scope")
    latest = events[-1]
    original = events[0]["snapshot"]
    submissions = [event["snapshot"] for event in events if event["state"] == "SUBMITTED"]
    previous = submissions[-2] if len(submissions) >= 2 else original
    current = latest["snapshot"]
    template_rows = [
        {"field": field, "label": label, "original": original[field], "before": previous[field],
         "after": current[field], "changed": previous[field] != current[field]}
        for field, label in FIELDS.items()
    ]
    data = request.POST if request.method == "POST" else None
    form = return_form = quote = command = None
    approval_unavailable = False
    if role == "OPERATOR" and latest["state"] == "RETURNED":
        source_id = UUID(latest["source_id"])
        quote, token = _quote(scope, source_id, invoice_id)
        if quote:
            form = CorrectionForm(data, initial={"document": current["document"], "revision": latest["sequence"],
                                                 "quote_token": token})
        command = "correct"
    if role == "MANAGER" and latest["state"] in {"SUBMITTED", "REVIEWED"}:
        form = DecisionForm(data, initial={"revision": latest["sequence"]})
        if latest["state"] == "REVIEWED":
            form.fields["action"].choices = [("return", "إرجاع للمعِد")]
    if role == "OPERATOR" and latest["state"] == "REVIEWED":
        form = RevisionForm(data, initial={"revision": latest["sequence"]})
        command = "prepare"
    if role == "MANAGER" and latest["state"] == "PREPARED":
        return_form = DecisionForm(initial={"revision": latest["sequence"]})
        return_form.fields["action"].choices = [("return", "إرجاع للمعِد")]
        if request.method == "GET":
            offer = _review(scope, "approval_offer", invoice_id, latest["sequence"])
            approval_unavailable = offer is None
            if offer:
                token = signing.dumps(
                    [_approval_subject(scope, invoice_id, latest["sequence"]), offer],
                    salt="erp.synthetic-invoice-review-approval",
                )
                command = "approve"
                form = ApprovalForm(initial={"revision": latest["sequence"], "approval_token": token})
        elif "approval_token" not in request.POST:
            return_form = DecisionForm(data, initial={"revision": latest["sequence"]})
            return_form.fields["action"].choices = [("return", "إرجاع للمعِد")]
            form = return_form
    if role == "MANAGER" and request.method == "POST" and "approval_token" in request.POST:
        command = "approve"
        form = ApprovalForm(data)
    if request.method == "POST":
        if form is None:
            raise Http404
        if _form_valid(request, form):
            fields = form.cleaned_data.copy()
            expected = fields.pop("revision")
            action = command or fields.pop("action")
            if action == "correct" and not _bind_quote(fields, scope, source_id, invoice_id, form):
                fields = None
            if action == "approve":
                fields = _bind_approval(fields["approval_token"], scope, invoice_id, expected, form)
            if fields is not None and _save(scope, action, invoice_id, expected, fields, form):
                return redirect("invoice_workflow_detail", invoice_id=invoice_id)
        if command == "approve":
            approval_unavailable = True
    return _page(request, {
        "invoice": latest, "form": form, "rows": template_rows, "events": events,
        "quote": quote, "correcting": role == "OPERATOR", "resubmitted": len(submissions) >= 2,
        "command": command, "approval_unavailable": approval_unavailable,
        "return_form": return_form if return_form is not form else None,
    }, status=(409 if command == "approve" else 400) if request.method == "POST" else 200)
