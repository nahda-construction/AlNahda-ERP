"""Policy-bound synthetic invoice browser entry with no exposed approve-only action."""
from uuid import UUID, uuid4

from django.conf import settings
from django.db import DatabaseError
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods

from .invoice_entry import EntryForm, REASONS, _call, _scope

TEMPLATE = "purchasing/invoice_workflow.html"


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


@never_cache
@require_GET
def detail(request, invoice_id):
    row = _call("SELECT public.purch_workflow_read(%s,%s,%s,%s)::text", (*_policy_scope(request), invoice_id))
    reasons = dict.fromkeys((row.get("reasons") or []) + [
        line["current_reason"] for line in (row.get("lines") or []) if line["current_reason"] != "MATCHED"
    ])
    return render(request, TEMPLATE, {
        "entry": row, "reasons": [REASONS.get(reason, "يحتاج الدليل إلى تحقق إضافي.") for reason in reasons],
    })
