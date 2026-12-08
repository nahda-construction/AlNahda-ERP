from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.forms import formset_factory
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.access_control.policies import Action, can_access_accounting_scope, projects_for
from apps.projects.models import Party, Project, WorkNode

from . import forms, reporting, services
from .directory_models import Account, CostCenter
from .draft_models import JournalRevision, SupplierEnrollment


SAMPLE_LINE_ACCOUNT_CODES = ("T-210", "T-510", "T-520", "T-530")


STATUSES = {
    "DRAFT": "مسودة",
    "SUBMITTED": "مقدمة للمراجعة",
    "APPROVED": "معتمدة للمراجعة",
    "REJECTED": "مرفوضة",
    "WITHDRAWN": "مسحوبة",
    "POSTED": "مرحّلة",
}

AUDIT_EVENTS = {
    "PREPARED": "إعداد",
    "REVISED": "نسخة جديدة",
    "SUBMITTED": "تقديم",
    "APPROVED": "اعتماد",
    "REJECTED": "رفض",
    "WITHDRAWN": "سحب",
    "POSTED": "ترحيل",
}


def _scopes(actor, action):
    projects = projects_for(actor, action)
    if action != Action.ACC_VIEW:
        projects = projects.filter(pk__in=projects_for(actor, Action.ACC_VIEW), status=Project.Status.ACTIVE)
    company = can_access_accounting_scope(actor, action, None) and can_access_accounting_scope(
        actor, Action.ACC_VIEW, None,
    )
    return projects, company


def _check_scope(actor, action, project_id):
    projects, company = _scopes(actor, action)
    return company if project_id is None else projects.filter(pk=project_id).exists()


def _require_reader(actor):
    projects, company = _scopes(actor, Action.ACC_VIEW)
    if not company and not projects.exists():
        raise Http404


def _company():
    return get_object_or_404(Party, identity_kind=Party.Kind.COMPANY, active=True)


def _render(request, template, **context):
    return render(request, f"accounting/{template}.html", context)


@login_required
@never_cache
@require_safe
def register(request):
    _require_reader(request.user)
    projects, company = _scopes(request.user, Action.ACC_PREPARE)
    page = Paginator(services.journals_for(request.user).order_by("pk"), 50).get_page(request.GET.get("page"))
    source_review = False
    if getattr(settings, "ERP_ACCOUNTING_SOURCE_REVIEW", False):
        from .source_review import visible

        source_review = visible(request)
    return _render(
        request, "register", page=page, can_prepare=company or projects.exists(), source_review=source_review,
        entries=[(entry, STATUSES[entry.status]) for entry in page],
    )


@login_required
@never_cache
@require_safe
def directory(request):
    _require_reader(request.user)
    company = _company()
    projects, company_scope = _scopes(request.user, Action.ACC_VIEW)
    center_scope = Q(project__in=projects)
    if company_scope:
        center_scope |= Q(project__isnull=True)
    return _render(
        request, "directory",
        accounts=Account.objects.filter(company=company).select_related("parent").order_by("code"),
        centers=CostCenter.objects.filter(center_scope, company=company).order_by("code"),
    )


def _current(journal):
    return get_object_or_404(JournalRevision, journal=journal, number=journal.revision)


def _initial(version):
    header_fields = ("document_date", "entry_date", "service_date", "accepted_on", "evidence_reference",
                     "recognition_reason", "rule_version", "payable_reference")
    fields = ("side", "amount", "cost_element", "payable_reference")
    header = {field: getattr(version, field) for field in header_fields}
    header.update(
        voucher_reference=version.journal.voucher_reference,
        project=version.journal.project_id, supplier=version.supplier_id, expected_revision=version.number,
    )
    rows = []
    for line in version.lines.order_by("position"):
        row = {field: getattr(line, field) for field in fields}
        row.update({name: getattr(line, f"{name}_id") for name in ("account", "center", "project", "work_node", "vendor")})
        rows.append(row)
    return header, rows


def _line_choices(company, projects, company_scope, suppliers):
    centers = Q(project__in=projects)
    if company_scope:
        centers |= Q(project__isnull=True)
    return {
        "account": Account.objects.filter(
            company=company, active=True, posting=True, code__in=SAMPLE_LINE_ACCOUNT_CODES,
        ).order_by("code"),
        "center": CostCenter.objects.filter(centers, company=company, active=True).order_by("code"),
        "project": projects.order_by("code"),
        "work_node": WorkNode.objects.filter(
            project__in=projects, status=Project.Status.ACTIVE, node_type=WorkNode.NodeType.ITEM,
        ).order_by("code"),
        "vendor": suppliers,
    }


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def edit(request, journal_id=None):
    projects, company_scope = _scopes(request.user, Action.ACC_PREPARE)
    if not company_scope and not projects.exists():
        raise Http404
    company = _company()
    journal = services.journal_for(request.user, journal_id) if journal_id is not None else None
    if journal and not (
        not hasattr(journal, "reversal_intent")
        and journal.created_by_id == request.user.pk and journal.status in {"DRAFT", "REJECTED", "WITHDRAWN"}
        and _check_scope(request.user, Action.ACC_PREPARE, journal.project_id)
    ):
        raise Http404
    initial_header, initial_lines = _initial(_current(journal)) if journal else ({}, [])
    suppliers = Party.objects.filter(
        pk__in=SupplierEnrollment.objects.filter(company=company, active=True).values("party_id"),
        active=True, identity_kind=Party.Kind.EXTERNAL,
    ).order_by("code")
    data = request.POST if request.method == "POST" else None
    try:
        line_data = forms.line_form_data(data) if data is not None else None
    except ValidationError:
        return HttpResponseBadRequest("تعذر قراءة بيانات السطور.")
    form = forms.JournalForm(data, initial=initial_header, projects=projects, suppliers=suppliers)
    if journal:
        form.fields["project"].disabled = True
        form.fields["voucher_reference"].disabled = True
    factory = formset_factory(
        forms.LineForm, formset=forms.EntryLines, min_num=0, extra=2 if not journal else 0,
        max_num=1000, absolute_max=1000, validate_max=True, can_delete=True,
    )
    lines = factory(
        line_data, initial=initial_lines, prefix="lines",
        form_kwargs={"choices": _line_choices(company, projects, company_scope, suppliers)},
    )
    if data is not None and form.is_valid() and lines.is_valid():
        values = form.cleaned_data.copy()
        project = values.pop("project")
        supplier = values.pop("supplier")
        if not _check_scope(request.user, Action.ACC_PREPARE, project.pk if project else None):
            raise Http404
        try:
            entry = services.prepare(
                request.user, company_id=company.pk, project_id=project.pk if project else None,
                supplier_id=supplier.pk, lines=lines.payload(), draft_id=journal_id, **values,
            )
        except (ValueError, ValidationError) as error:
            form.add_error(None, str(error.messages[0]) if isinstance(error, ValidationError) else "راجع بيانات القيد.")
        else:
            return redirect("accounting:detail", journal_id=entry.pk)
    return _render(request, "edit", form=form, lines=lines, journal=journal)


@login_required
@never_cache
@require_safe
def detail(request, journal_id):
    journal = services.journal_for(request.user, journal_id)
    version = _current(journal)
    reversal_intent = getattr(journal, "reversal_intent", None)
    owns = journal.created_by_id == request.user.pk
    prepare = owns and _check_scope(request.user, Action.ACC_PREPARE, journal.project_id)
    review = not owns and _check_scope(request.user, Action.ACC_REVIEW, journal.project_id)
    publish = not owns and _check_scope(request.user, Action.ACC_POST, journal.project_id)
    history = list(journal.audit_events.select_related("actor", "revision").order_by("occurred_at", "pk"))
    approval = None
    if journal.status in {"APPROVED", "POSTED"} and journal.approved_fingerprint == version.fingerprint:
        approval = next((
            event for event in history
            if event.event == "APPROVED" and event.revision_id == version.pk
            and event.actor_id == journal.approved_by_id
        ), None)
    return _render(
        request, "detail", journal=journal, status=STATUSES[journal.status], version=version,
        lines=version.lines.order_by("position"),
        approval=approval, reversal_intent=reversal_intent,
        history=[(item, AUDIT_EVENTS.get(item.event, item.event)) for item in history],
        can_edit=prepare and reversal_intent is None and journal.status in {"DRAFT", "REJECTED", "WITHDRAWN"},
        can_submit=prepare and journal.status == "DRAFT",
        can_withdraw=prepare and journal.status in {"DRAFT", "SUBMITTED", "APPROVED"},
        can_review=review and journal.status == "SUBMITTED",
        can_post=publish and journal.status == "APPROVED" and bool(approval and approval.approval_witnessed)
            and journal.approved_by_id != request.user.pk,
        can_approve_and_post=publish and review and journal.status == "SUBMITTED",
        action_form=forms.ActionForm(initial={"expected_revision": journal.revision, "request_key": uuid4()}),
    )


@login_required
@never_cache
@require_POST
def action(request, journal_id):
    services.journal_for(request.user, journal_id)
    form = forms.ActionForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("بيانات الإجراء غير صالحة.")
    revision = form.cleaned_data["expected_revision"]
    reason = form.cleaned_data["reason"]
    operation = request.POST.get("operation")
    try:
        if operation == "SUBMIT":
            services.submit(request.user, journal_id, expected_revision=revision)
        elif operation == "WITHDRAW":
            services.withdraw(request.user, journal_id, expected_revision=revision, reason=reason)
        elif operation in {"POST", "APPROVE_AND_POST"}:
            command = services.post if operation == "POST" else services.approve_and_post
            receipt = command(
                request.user, journal_id, expected_revision=revision, request_key=form.cleaned_data["request_key"],
            )
            return redirect("accounting:receipt", receipt_id=receipt.pk)
        elif operation in {"APPROVE", "REJECT"}:
            services.review(
                request.user, journal_id, expected_revision=revision, approve=operation == "APPROVE", reason=reason,
            )
        else:
            raise Http404
    except (ValueError, ValidationError):
        return HttpResponseBadRequest("تعذر تطبيق الإجراء. راجع حالة القيد وإصدار محتواه.")
    return redirect("accounting:detail", journal_id=journal_id)


@login_required
@never_cache
@require_safe
@transaction.atomic
def receipt(request, receipt_id):
    result = services.receipt_for(request.user, receipt_id)
    journal = result.posting.journal
    return _render(
        request, "receipt", receipt=result, journal=journal,
        reversal_receipt=services.reversal_receipt_for(request.user, result),
        can_prepare_reversal=result.posting.reversal_of_id is None
            and _check_scope(request.user, Action.ACC_PREPARE, journal.project_id),
        reversal_form=forms.ReversalForm(),
    )


@login_required
@never_cache
@require_POST
def reversal(request, receipt_id):
    result = services.receipt_for(request.user, receipt_id)
    form = forms.ReversalForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("راجع مرجع العكس وتاريخه وسببه.")
    try:
        journal = services.prepare_reversal(request.user, result.posting_id, **form.cleaned_data)
    except (ValidationError, ValueError):
        return HttpResponseBadRequest("تعذر إعداد العكس وفق حالة القيد والفترة.")
    return redirect("accounting:detail", journal_id=journal.pk)


def _cutoff_scope(request):
    _require_reader(request.user)
    projects, company_scope = _scopes(request.user, Action.ACC_VIEW)
    project = None
    selected_project = request.GET.get("project")
    if selected_project:
        try:
            project_id = UUID(selected_project)
        except ValueError:
            raise Http404 from None
        project = get_object_or_404(projects, pk=project_id)
    return project, projects.order_by("code"), company_scope


@login_required
@never_cache
@require_safe
@transaction.atomic
def cutoffs(request):
    reporting._lock_read_authorization(request.user)
    project, projects, company_scope = _cutoff_scope(request)
    results = []
    if project or company_scope:
        results = reporting.cutoffs_for(request.user, _company().pk, project.pk if project else None)
    page = Paginator(results, 50).get_page(request.GET.get("page"))
    return _render(request, "cutoffs", cutoffs=page, project=project, projects=projects, company_scope=company_scope)


@login_required
@never_cache
@require_safe
def cutoff_detail(request, cutoff_id):
    project, _, company_scope = _cutoff_scope(request)
    if not project and not company_scope:
        raise Http404
    result = reporting.report_at_cutoff(request.user, cutoff_id, project.pk if project else None)
    return _render(request, "cutoff_detail", report=result, project=project)
