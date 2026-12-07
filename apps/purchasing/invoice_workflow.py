"""Policy-bound synthetic invoice browser entry with no exposed approve-only action."""
from datetime import date
from uuid import UUID, uuid4

from django.conf import settings
from django.core import signing
from django.db import DatabaseError
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from .invoice_entry import EntryForm, REASONS, _call, _scope

TEMPLATE = "purchasing/invoice_workflow.html"
WITNESS = "erp.synthetic-invoice-workflow.post"
POST_REASONS = {
    "ACCOUNTING_PERMISSION": "صلاحية الاعتماد والترحيل المحاسبي غير كافية.",
    "PERIOD_UNAVAILABLE": "الفترة المحاسبية غير متاحة.",
    "STALE_EVIDENCE": "تغيّر دليل الفاتورة بعد العرض.",
    "PRIOR_PAYABLE_AMBIGUOUS": "يوجد أثر مالي سابق لا يمكن فصله عن الفاتورة.",
    "LEGACY_SAMPLE_OVERLAP": "تتداخل الفاتورة مع نطاق العينة القديمة.",
    "ALREADY_POSTED": "الفاتورة لها قيد بالفعل.",
    "PRIOR_APPROVAL": "يوجد اعتماد سابق يحتاج إلى مراجعة.",
    "EVIDENCE_HELD": "لم تجتز أدلة الفاتورة شروط الترحيل.",
    "OUTSIDE_SCOPE": "الفاتورة خارج سياسة الاختبار.",
    "WRITE_FAILED": "لم يُحفظ الاعتماد أو القيد. راجع حالة الفاتورة والفترة ثم أعد المحاولة.",
}


def _policy_scope(request):
    policy = getattr(settings, "ERP_INVOICE_WORKFLOW_POLICY", None)
    if not policy:
        raise Http404
    return policy, _scope(request), request.user.pk


def _sources(scope):
    return _call("SELECT public.purch_workflow_sources(%s,%s,%s)::text", scope)


def _queue(scope):
    return _call("SELECT public.purch_workflow_queue(%s,%s,%s)::text", scope)


@never_cache
@require_GET
def landing(request):
    scope = _policy_scope(request)
    try:
        _queue(scope)
    except Http404:
        _sources(scope)
        return redirect("invoice_workflow_entry")
    return redirect("invoice_workflow_queue")


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def entry(request):
    scope = _policy_scope(request)
    form = EntryForm(_sources(scope), request.POST if request.method == "POST" else None,
                     initial={"replay_key": uuid4()})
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
            saved = _call("SELECT public.purch_workflow_create(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)::text", (
                *scope, fields["replay_key"], UUID(fields["acceptance"]), fields["supplier_reference"],
                fields["quantity"], fields["price"], fields["net"], fields["document"],
            ))
        except DatabaseError as exc:
            state = getattr(exc.__cause__, "sqlstate", None)
            if state not in {"22023", "23505"}:
                raise
            form.add_error(None, "راجع مستندات نطاق الاختبار والكمية والصافي، أو تحقّق من عدم تكرار الفاتورة.")
        else:
            return redirect("invoice_workflow_detail", invoice_id=saved["id"])
    return render(request, TEMPLATE, {"form": form}, status=400 if request.method == "POST" else 200)


@never_cache
@require_GET
def queue(request):
    return render(request, TEMPLATE, {"queue": _queue(_policy_scope(request))})


def _display(request, invoice_id, scope, override=None):
    row = _call("SELECT public.purch_workflow_read(%s,%s,%s,%s)::text", (*scope, invoice_id))
    reasons = dict.fromkeys((row.get("reasons") or []) + [
        line["current_reason"] for line in (row.get("lines") or []) if line["current_reason"] != "MATCHED"
    ])
    context = {"entry": row, "reasons": [REASONS.get(reason, "يحتاج الدليل إلى تحقق إضافي.") for reason in reasons]}
    if override is None:
        try:
            offer = _call("SELECT public.purch_workflow_offer(%s,%s,%s,%s)::text", (*scope, invoice_id))
        except Http404:
            offer = {}
        if offer.get("fingerprint"):
            context["witness"] = signing.dumps(
                [scope[0], str(scope[1]), scope[2], str(invoice_id), str(uuid4()), offer["fingerprint"], offer["day"]],
                salt=WITNESS,
            )
    else:
        offer = override
    context["receipt"] = offer.get("receipt")
    context["posting_feedback"] = POST_REASONS.get(offer.get("reason"))
    return render(request, TEMPLATE, context, status=409 if override and not context["receipt"] else 200)


@never_cache
@require_GET
def detail(request, invoice_id):
    return _display(request, invoice_id, _policy_scope(request))


@never_cache
@require_POST
@csrf_protect
def post(request, invoice_id):
    scope = _policy_scope(request)
    token = request.POST.get("witness", "")
    try:
        if not token or len(token) > 768 or request.GET or set(request.POST) != {"csrfmiddlewaretoken", "witness"}:
            raise ValueError
        if any(len(values) != 1 for _, values in request.POST.lists()):
            raise ValueError
        policy, project, actor, invoice, key, fingerprint, day = signing.loads(token, salt=WITNESS, max_age=1800)
        if (policy, project, actor, invoice) != (scope[0], str(scope[1]), scope[2], str(invoice_id)):
            raise ValueError
        payload = (*scope, invoice_id, UUID(key), fingerprint, date.fromisoformat(day))
    except (signing.BadSignature, ValueError, TypeError, AttributeError):
        raise Http404 from None
    try:
        result = _call("SELECT public.purch_workflow_post(%s,%s,%s,%s,%s,%s,%s)::text", payload)
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) not in {"22023", "23505", "23514", "40001"}:
            raise
        result = {"reason": "WRITE_FAILED"}
    return _display(request, invoice_id, scope, override=result)
