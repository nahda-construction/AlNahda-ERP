from datetime import datetime
from functools import wraps
from typing import Any
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, JsonResponse
from django.http.request import split_domain_port
from ninja import Body, Header, Router, Schema
from pydantic import ConfigDict

from apps.internal_api.access import EmployeeSessionAuth, error_response

from .models import BudgetUnit, CostElement
from .policies import BudgetPermission, has_budget_permission
from .reads import (
    BudgetReadConflict, BudgetReadUnavailable, budget_audit, budget_page, budget_resources,
    budget_versions, compare_budget_versions,
)
from .services import BudgetCommandError, execute_budget_command, execute_budget_reference_command


def _response(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        host, _ = split_domain_port(request.get_host())
        if host not in settings.ERP_INTERNAL_HOSTS:
            return error_response(404)
        try:
            return JsonResponse(view(request, *args, **kwargs))
        except Http404:
            return error_response(404)
        except PermissionDenied:
            return error_response(403)
        except (ValidationError, ValueError, RecursionError):
            return error_response(422)
        except BudgetReadConflict:
            return error_response(409)
        except BudgetReadUnavailable:
            return _temporary_response()
        except BudgetCommandError as exc:
            if exc.code == "BUDGET_COVERAGE_RESOURCE_MISMATCH":
                return error_response(422, field_errors={
                    "coverage": ["مرجع المورد لا يطابق السطر أو موضع المورد المحدد."],
                })
            if exc.status == 503:
                return _temporary_response()
            if exc.status == 400:
                return error_response(422, field_errors=exc.field_errors)
            if exc.status in {401, 403, 404, 409, 422}:
                return error_response(exc.status)
            raise

    return wrapped


def _temporary_response():
    return JsonResponse(
        {"code": "budget_temporarily_unavailable", "message": "تعذّر إتمام الطلب مؤقتًا. أعد المحاولة."},
        status=503, headers={"Retry-After": "1"},
    )


router = Router(tags=["internal-budgets"], auth=EmployeeSessionAuth())


class CommandInput(Schema):
    model_config = ConfigDict(extra="forbid")
    operation: str
    data: dict[str, Any]


def _param(request, key, parse, default=None):
    values = request.GET.getlist(key)
    if len(values) > 1:
        raise ValidationError("Duplicate query parameter.")
    return parse(values[0]) if values else default


def _page(request):
    return {
        "page": _param(request, "page", int, 1),
        "page_size": _param(request, "page_size", int, 50),
    }


def _detail(request, project_id, version_id):
    return budget_page(
        request.auth, project_id, version_id,
        mode=_param(request, "mode", str, "current"),
        at=_param(request, "at", datetime.fromisoformat),
        revision=_param(request, "revision", int),
        work_node_id=_param(request, "work_node_id", UUID),
        cost_element_id=_param(request, "cost_element_id", UUID),
        **_page(request),
    )


@router.get("/{project_id}/", url_name="budget-current")
@_response
def current(request, project_id: UUID):
    return _detail(request, project_id, None)


@router.get("/{project_id}/versions/{version_id}/", url_name="budget-detail")
@_response
def detail(request, project_id: UUID, version_id: UUID):
    return _detail(request, project_id, version_id)


@router.get("/{project_id}/versions/", url_name="budget-versions")
@_response
def versions(request, project_id: UUID):
    return budget_versions(request.auth, project_id, **_page(request))


@router.get("/{project_id}/versions/{version_id}/lines/{line_id}/", url_name="budget-resources")
@_response
def resources(request, project_id: UUID, version_id: UUID, line_id: UUID):
    return budget_resources(
        request.auth, project_id, version_id, line_id,
        revision=_param(request, "revision", int), **_page(request),
    )


@router.get("/{project_id}/compare/", url_name="budget-compare")
@_response
def compare(request, project_id: UUID):
    return compare_budget_versions(
        request.auth, project_id, _param(request, "left", UUID), _param(request, "right", UUID),
        group_by=_param(request, "group_by", str, "line"),
        left_revision=_param(request, "left_revision", int),
        right_revision=_param(request, "right_revision", int), **_page(request),
    )


@router.get("/{project_id}/audit/{version_id}/", url_name="budget-audit")
@_response
def audit(request, project_id: UUID, version_id: UUID):
    return budget_audit(request.auth, project_id, version_id, **_page(request))


@router.get("/{project_id}/references/", url_name="budget-references")
@_response
def references(request, project_id: UUID):
    if not has_budget_permission(request.auth, project_id, BudgetPermission.PREPARE):
        raise PermissionDenied
    return {
        "elements": list(CostElement.objects.filter(active=True).order_by("code").values("id", "code", "meaning")),
        "units": list(BudgetUnit.objects.filter(active=True).order_by("code").values(
            "id", "code", "meaning", "fractional",
        )),
    }


@router.post("/{project_id}/commands/", url_name="budget-command")
@_response
def command(request, project_id: UUID, payload: CommandInput, idempotency_key: str = Header(..., alias="Idempotency-Key")):
    return execute_budget_command(request.auth, project_id, payload.operation, idempotency_key, payload.data)


@router.post("/references/{kind}/", url_name="budget-reference-command")
@_response
def reference_command(request, kind: str, payload: Body[dict[str, Any]]):
    return execute_budget_reference_command(request.auth, kind, payload)
