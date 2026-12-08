from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Max
from django.forms import formset_factory
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.access_control.policies import Action, COST_APPROVAL_ACTIONS, projects_for
from . import forms, services
from .models import CostEffect, CostRequest, PeriodAuthorization, ServiceScope
from .source_display import approved_parts, linked_source


def _project(actor, project_id, action=Action.COST_VIEW):
    return get_object_or_404(projects_for(actor, action), pk=project_id)


def _can(actor, project_id, action):
    return projects_for(actor, action).filter(pk=project_id).exists()


def _request(project, request_id):
    return get_object_or_404(CostRequest.objects.select_related("scope"), pk=request_id, scope__project=project)


def _render(request, template, context, status=200):
    context.update(kinds=forms.KINDS, statuses=forms.STATUSES)
    return render(request, f"costing/{template}.html", context, status=status)


@login_required
@never_cache
@require_safe
def projects(request):
    employee_projects = projects_for(request.user, Action.COST_VIEW).order_by("code")
    return _render(request, "projects", {"projects": employee_projects})


@login_required
@never_cache
@require_safe
def register(request, project_id):
    project = _project(request.user, project_id)
    scopes = ServiceScope.objects.filter(project=project).order_by("reference", "pk")
    return _render(request, "register", {
        "project": project, "scopes": Paginator(scopes, 50).get_page(request.GET.get("page")),
        "can_create_scope": _can(request.user, project_id, Action.COST_SCOPE),
    })


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def scope_create(request, project_id):
    project = _project(request.user, project_id)
    _project(request.user, project_id, Action.COST_SCOPE)
    form = forms.ScopeForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            scope = services.create_scope(request.user, project_id, **form.cleaned_data)
        except (ValueError, ValidationError, services.TransitionConflict):
            form.add_error(None, "تعذر إنشاء نطاق الخدمة. راجع المرجع والوحدة والسقف.")
        else:
            return redirect("costing:scope_detail", project_id=project_id, scope_id=scope.pk)
    return _render(request, "form", {"project": project, "form": form, "heading": "ربط نطاق خدمة"})


@login_required
@never_cache
@require_safe
def scope_detail(request, project_id, scope_id):
    project = _project(request.user, project_id)
    scope = get_object_or_404(ServiceScope, project=project, pk=scope_id)
    requests = CostRequest.objects.filter(scope=scope).annotate(
        recent_activity=Max("audit_events__occurred_at"),
    ).order_by("-recent_activity", "-pk")
    page = Paginator(requests, 50).get_page(request.GET.get("page"))
    return _render(request, "scope", {
        "project": project, "scope": scope, "requests": page,
        "displayed_requests": [(entry, forms.KINDS[entry.kind], forms.STATUSES[entry.status]) for entry in page],
        "can_prepare": _can(request.user, project_id, Action.COST_PREPARE),
    })


def _destinations(request, project, kind, payload):
    if kind not in {"ALLOCATE", "INVOICE"}:
        return None
    allocation = kind == "ALLOCATE"
    form_class = forms.WeightForm if allocation else forms.DeductionForm
    field = "weights" if allocation else "negative_assignments"
    initial = [
        {"destination": key, "value": value} for key, value in payload.get(field, {}).items()
        if key not in {"unallocated", "0"}
    ]
    if not allocation:
        for key in {"unallocated", "0"} & payload.get(field, {}).keys():
            initial.append({"unallocated": True, "value": payload[field][key]})
    factory = formset_factory(form_class, extra=1, max_num=32, validate_max=True, can_delete=True)
    nodes = services.eligible_work_nodes(project.pk).order_by("code")
    return factory(
        request.POST if request.method == "POST" else None,
        prefix="destinations", initial=initial, form_kwargs={"work_nodes": nodes},
    )


def _payload(form, kind, destinations):
    payload = {
        key: value if isinstance(value, bool) else str(value)
        for key, value in form.cleaned_data.items() if value is not None
    }
    if destinations is None:
        return payload
    values = {}
    for row in destinations.cleaned_data:
        if not row or row.get("DELETE"):
            continue
        target = "unallocated" if row["unallocated"] else str(row["destination"].pk)
        if target in values or (kind == "ALLOCATE" and row["unallocated"]):
            raise ValueError
        values[target] = row["value"]
    payload["weights" if kind == "ALLOCATE" else "negative_assignments"] = values
    return payload


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def draft(request, project_id, scope_id=None, kind=None, request_id=None):
    project = _project(request.user, project_id)
    _project(request.user, project_id, Action.COST_PREPARE)
    entry = None
    if request_id is not None:
        entry = _request(project, request_id)
        if entry.status != "DRAFT" or entry.created_by_id != request.user.pk:
            raise Http404
        scope, kind = entry.scope, entry.kind
    else:
        scope = get_object_or_404(ServiceScope, project=project, pk=scope_id)
    if kind not in forms.REQUEST_FORMS:
        raise Http404
    initial = entry.payload if entry else {}
    data = request.POST if request.method == "POST" else None
    form_class = forms.REQUEST_FORMS[kind]
    form_kwargs = {}
    if issubclass(form_class, forms.PartForm):
        form_kwargs["proof_effects"] = approved_parts(scope).order_by("coverage_start", "id")
    form = form_class(data, initial=initial, **form_kwargs)
    version = forms.RequestVersionForm(data, initial={"expected_revision": entry.revision}) if entry else None
    destinations = _destinations(request, project, kind, initial)
    if request.method == "POST" and form.is_valid() and (version is None or version.is_valid()):
        if destinations is None or destinations.is_valid():
            try:
                updated = services.save_draft(
                    request.user, project_id, scope.pk, kind=kind,
                    content=_payload(form, kind, destinations),
                    draft_id=entry.pk if entry else None,
                    expected_revision=version.cleaned_data["expected_revision"] if version else None,
                )
            except (ValueError, ValidationError, services.TransitionConflict):
                form.add_error(None, "تعذر حفظ المسودة. راجع البيانات أو أعد فتح النسخة الحالية.")
            else:
                return redirect("costing:request", project_id=project_id, request_id=updated.pk)
    return _render(request, "form", {
        "project": project, "scope": scope, "form": form, "heading": forms.KINDS[kind],
        "version": version, "destinations": destinations,
        "linked_cost_source": linked_source(entry) if entry else None,
    })


@login_required
@never_cache
@require_safe
def request_detail(request, project_id, request_id):
    project = _project(request.user, project_id)
    entry = _request(project, request_id)
    labels = forms.REQUEST_FORMS[entry.kind].base_fields
    displayed_fields = [
        (labels[key].label, ("نعم" if value else "لا") if isinstance(value, bool) else value)
        for key, value in entry.payload.items() if key in labels
    ]
    effect = CostEffect.objects.filter(request=entry).select_related("window", "original").first()
    audit_events = entry.audit_events.select_related("actor").order_by("occurred_at", "pk")
    breakdown = {
        "weights": "أوزان التوزيع",
        "negative_assignments": "إسناد الخصم",
    }
    for key, label in breakdown.items():
        if entry.payload.get(key):
            displayed_fields.append((label, "، ".join(
                f"{'غير موزع' if destination == 'unallocated' else destination}: {value}"
                for destination, value in entry.payload[key].items()
            )))
    can_decide = (
        entry.status == "SUBMITTED"
        or entry.status == "HELD"
        and PeriodAuthorization.objects.filter(request=entry, revision=entry.revision).exists()
    )
    return _render(request, "request", {
        "project": project, "scope": entry.scope, "entry": entry,
        "displayed_fields": displayed_fields,
        "linked_cost_source": linked_source(entry),
        "effect": effect,
        "movements": effect.movements.select_related("destination").order_by("destination_id") if effect else (),
        "history": [(item, forms.AUDIT_EVENTS.get(item.event, item.event)) for item in audit_events],
        "status": forms.STATUSES[entry.status], "kind": forms.KINDS[entry.kind],
        "can_edit": entry.status == "DRAFT" and entry.created_by_id == request.user.pk
            and _can(request.user, project_id, Action.COST_PREPARE),
        "can_approve": can_decide and entry.created_by_id != request.user.pk
            and _can(request.user, project_id, COST_APPROVAL_ACTIONS[entry.kind]),
        "can_reject": entry.status in {"SUBMITTED", "HELD"} and entry.created_by_id != request.user.pk
            and _can(request.user, project_id, Action.COST_REJECT),
        "can_return": entry.status == "SUBMITTED" and entry.created_by_id == request.user.pk
            and _can(request.user, project_id, Action.COST_PREPARE),
        "can_authorize_period": entry.status in {"SUBMITTED", "HELD"} and _can(request.user, project_id, Action.COST_PERIOD),
        "decision_form": forms.DecisionForm(initial={"expected_revision": entry.revision, "request_key": uuid4()}),
        "period_form": forms.AlternatePeriodForm(initial={"expected_revision": entry.revision}),
        "version": forms.RequestVersionForm(initial={"expected_revision": entry.revision}),
        "return_form": forms.ReturnForm(initial={"expected_revision": entry.revision}),
    })


@login_required
@never_cache
@require_POST
def action(request, project_id, request_id):
    project = _project(request.user, project_id, Action.COST_VIEW)
    entry = _request(project, request_id)
    operation = request.POST.get("operation")
    form_class = {
        "SUBMIT": forms.RequestVersionForm, "PERIOD": forms.AlternatePeriodForm,
        "RETURN": forms.ReturnForm,
        "APPROVE": forms.DecisionForm, "REJECT": forms.DecisionForm, "CANCEL": forms.DecisionForm,
    }.get(operation)
    if form_class is None:
        raise Http404
    form = form_class(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("مدخلات الإجراء غير صالحة.")
    try:
        if operation == "SUBMIT":
            services.submit(request.user, project_id, entry.pk, **form.cleaned_data)
        elif operation == "RETURN":
            services.return_for_edit(request.user, project_id, entry.pk, **form.cleaned_data)
        elif operation == "PERIOD":
            services.authorize_alternate_period(request.user, project_id, entry.pk, **form.cleaned_data)
        else:
            services.decide(request.user, project_id, entry.pk, decision=operation, **form.cleaned_data)
    except (ValueError, ValidationError, services.TransitionConflict):
        return HttpResponseBadRequest("تعذّر تطبيق الإجراء على هذه النسخة. راجع حالة الطلب ومدخلاته.")
    return redirect("costing:request", project_id=project_id, request_id=entry.pk)
