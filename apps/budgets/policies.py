from enum import StrEnum

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db.models import Exists, Q

from apps.access_control.models import ProjectAccess
from apps.access_control.policies import EMPLOYEE_GROUP


class BudgetPermission(StrEnum):
    VIEW_DRAFT = "VIEW_DRAFT"
    VIEW_APPROVED = "VIEW_APPROVED"
    VIEW_SCHEDULED = "VIEW_SCHEDULED"
    VIEW_CANCELLED = "VIEW_CANCELLED"
    VIEW_AUDIT = "VIEW_AUDIT"
    COMPARE = "COMPARE"
    PREPARE = "PREPARE"
    SUBMIT = "SUBMIT"
    REVIEW = "REVIEW"
    RETURN = "RETURN"
    APPROVE = "APPROVE"
    CANCEL_DRAFT = "CANCEL_DRAFT"
    CANCEL_FUTURE = "CANCEL_FUTURE"
    MANAGE_COST_REFERENCE = "MANAGE_COST_REFERENCE"

    @property
    def codename(self):
        return f"budget_{self.value.lower()}"


_MANAGER_ACTIONS = {BudgetPermission.APPROVE, BudgetPermission.CANCEL_FUTURE}


def _employees(actor):
    accounts = get_user_model()._default_manager
    if not getattr(actor, "is_authenticated", False) or actor.pk is None:
        return accounts.none()
    return accounts.filter(pk=actor.pk, is_active=True, groups__name=EMPLOYEE_GROUP)


def _grants(employees, permission):
    # Read stored grants on every call. A Django superuser shortcut or a permission
    # cached before the budget lock does not satisfy a budget authorization.
    return Permission.objects.filter(
        Q(user__in=employees) | Q(group__user__in=employees),
        content_type__app_label="budgets",
        content_type__model="budgetscope",
        codename=permission.codename,
    )


def budget_membership(actor, project_id, permission):
    """Return the active membership proving the current action's project scope."""
    permission = BudgetPermission(permission)
    employees = _employees(actor)
    memberships = ProjectAccess.objects.filter(
        Exists(_grants(employees, permission)),
        user__in=employees, project_id=project_id, active=True,
    )
    if permission in _MANAGER_ACTIONS:
        memberships = memberships.filter(role=ProjectAccess.Role.MANAGER)
    return memberships.order_by("pk").first()


def has_budget_permission(actor, project_id, permission):
    return budget_membership(actor, project_id, permission) is not None


def can_manage_budget_reference(actor):
    return _grants(_employees(actor), BudgetPermission.MANAGE_COST_REFERENCE).exists()


def budget_view_permission(version, now):
    if version.status in {"DRAFT", "IN_REVIEW"}:
        return BudgetPermission.VIEW_DRAFT
    if version.status == "CANCELLED":
        return BudgetPermission.VIEW_CANCELLED
    if version.status == "APPROVED" and version.approval.effective_at > now:
        return BudgetPermission.VIEW_SCHEDULED
    return BudgetPermission.VIEW_APPROVED
