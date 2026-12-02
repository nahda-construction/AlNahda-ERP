import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class BudgetScope(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.OneToOneField("projects.Project", on_delete=models.PROTECT)
    budget_type = models.CharField(max_length=20, default="INTERNAL_COST")
    next_version_number = models.PositiveIntegerField(default=1)
    original_version = models.ForeignKey(
        "BudgetVersion", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
    )

    class Meta:
        default_permissions = ()
        permissions = [
            ("budget_view_draft", "View draft and in-review budgets"),
            ("budget_view_approved", "View approved budgets"),
            ("budget_view_scheduled", "View scheduled budgets"),
            ("budget_view_cancelled", "View cancelled budgets"),
            ("budget_view_audit", "View budget audit"),
            ("budget_compare", "Compare budgets"),
            ("budget_prepare", "Prepare budgets"),
            ("budget_submit", "Submit budgets"),
            ("budget_review", "Review budgets"),
            ("budget_return", "Return budgets"),
            ("budget_approve", "Approve budgets"),
            ("budget_cancel_draft", "Cancel draft budgets"),
            ("budget_cancel_future", "Cancel scheduled budgets"),
            ("budget_manage_cost_reference", "Manage budget cost references"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(budget_type="INTERNAL_COST"), name="budget_scope_internal_only"),
            models.UniqueConstraint(fields=("id", "project"), name="budget_scope_project_key"),
        ]


class BudgetVersion(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        IN_REVIEW = "IN_REVIEW", "In review"
        APPROVED = "APPROVED", "Approved"
        CANCELLED = "CANCELLED", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scope = models.ForeignKey(BudgetScope, on_delete=models.PROTECT, related_name="versions")
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=Status, default=Status.DRAFT)
    revision = models.PositiveIntegerField(default=0)
    fingerprint = models.CharField(max_length=64, blank=True, default="")
    reference_snapshot = models.JSONField(default=dict)
    cloned_from_version = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
    )
    based_on_effective_version = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
    )
    reason = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("scope", "number"), name="budget_version_number_unique"),
            models.UniqueConstraint(fields=("id", "scope"), name="budget_version_scope_key"),
            models.UniqueConstraint(fields=("id", "project"), name="budget_version_project_key"),
            models.CheckConstraint(condition=Q(number__gt=0), name="budget_version_number_positive"),
            models.CheckConstraint(
                condition=Q(status__in=("DRAFT", "IN_REVIEW", "APPROVED", "CANCELLED")),
                name="budget_version_status_valid",
            ),
        ]


class BudgetReference(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=24, unique=True)
    meaning = models.CharField(max_length=240)
    description = models.TextField(blank=True, default="")
    reference_version = models.PositiveIntegerField(default=1)
    active = models.BooleanField(default=True)

    class Meta:
        abstract = True
        default_permissions = ()


class CostElement(BudgetReference):
    pass


class BudgetUnit(BudgetReference):
    fractional = models.BooleanField(null=True)


class BudgetLine(models.Model):
    class Bucket(models.TextChoices):
        DISTRIBUTED = "DISTRIBUTED", "Distributed"
        SHARED = "SHARED", "Shared"
        CONTINGENCY = "CONTINGENCY", "Contingency"

    class Method(models.TextChoices):
        DIRECT = "DIRECT", "Direct"
        RESOURCE = "RESOURCE", "Resource analysis"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    version = models.ForeignKey(BudgetVersion, on_delete=models.PROTECT, related_name="lines")
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    work_node = models.ForeignKey("projects.WorkNode", null=True, blank=True, on_delete=models.PROTECT)
    cost_element = models.ForeignKey(CostElement, on_delete=models.PROTECT)
    bucket_kind = models.CharField(max_length=12, choices=Bucket)
    method = models.CharField(max_length=8, choices=Method)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    unit = models.ForeignKey(BudgetUnit, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    purchase_unit = models.ForeignKey(BudgetUnit, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    estimate = models.JSONField(null=True, blank=True)
    component_key = models.CharField(max_length=120, blank=True, default="")
    snapshot = models.JSONField(default=dict)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("version", "work_node", "cost_element"),
                condition=Q(bucket_kind="DISTRIBUTED"), name="budget_distributed_line_unique",
            ),
            models.UniqueConstraint(
                fields=("version", "bucket_kind", "cost_element"),
                condition=Q(bucket_kind__in=("SHARED", "CONTINGENCY")), name="budget_bucket_line_unique",
            ),
            models.CheckConstraint(
                condition=(
                    Q(bucket_kind="DISTRIBUTED", work_node__isnull=False)
                    | Q(bucket_kind__in=("SHARED", "CONTINGENCY"), work_node__isnull=True)
                ),
                name="budget_line_bucket_matches_node",
            ),
            models.CheckConstraint(
                condition=(
                    Q(method="DIRECT", estimate__isnull=False, amount__lte=10_000_000)
                    | Q(method="RESOURCE", estimate__isnull=True, unit__isnull=True, purchase_unit__isnull=True)
                ),
                name="budget_line_method_valid",
            ),
            models.CheckConstraint(
                condition=Q(amount__gte=0, amount__lte=50_000_000), name="budget_line_amount_valid",
            ),
        ]


class BudgetResource(models.Model):
    class Method(models.TextChoices):
        DIRECT = "DIRECT", "Direct"
        COMPUTED = "COMPUTED", "Computed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    line = models.ForeignKey(BudgetLine, on_delete=models.PROTECT, related_name="resources")
    position = models.PositiveIntegerField()
    description = models.CharField(max_length=240)
    method = models.CharField(max_length=8, choices=Method)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    unit = models.ForeignKey(BudgetUnit, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    purchase_unit = models.ForeignKey(BudgetUnit, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    estimate = models.JSONField()
    snapshot = models.JSONField(default=dict)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("line", "position"), name="budget_resource_position_unique"),
            models.UniqueConstraint(fields=("id", "line"), name="budget_resource_line_key"),
            models.CheckConstraint(condition=Q(position__gt=0), name="budget_resource_position_positive"),
            models.CheckConstraint(
                condition=Q(method__in=("DIRECT", "COMPUTED")), name="budget_resource_method_valid",
            ),
            models.CheckConstraint(
                condition=Q(amount__gte=0, amount__lte=10_000_000), name="budget_resource_amount_valid",
            ),
        ]


class BudgetCoverage(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    line = models.ForeignKey(BudgetLine, on_delete=models.PROTECT, related_name="coverage")
    resource = models.ForeignKey(BudgetResource, null=True, blank=True, on_delete=models.PROTECT)
    component_key = models.CharField(max_length=120)
    share_key = models.CharField(max_length=120)
    category = models.CharField(max_length=12)
    contribution = models.CharField(max_length=24)
    plan_ref = models.CharField(max_length=240)
    material_key = models.CharField(max_length=120, blank=True, default="")
    unit = models.ForeignKey(BudgetUnit, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    required_quantity = models.DecimalField(max_digits=11, decimal_places=4, null=True)
    quantity = models.DecimalField(max_digits=11, decimal_places=4, null=True)
    dimensions = models.JSONField(default=dict)
    snapshot = models.JSONField(default=dict)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(category__in=("MATERIAL", "LABOR", "EQUIPMENT", "TRANSPORT")),
                name="budget_coverage_category_valid",
            ),
            models.CheckConstraint(
                condition=Q(contribution__in=("CONTRACTOR_INCLUDED", "COMPANY_SEPARATE", "OWNER_SEPARATE")),
                name="budget_coverage_contribution_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(category="MATERIAL", unit__isnull=False, required_quantity__gte=0, quantity__gte=0,
                      required_quantity__lte=1_000_000, quantity__lte=1_000_000,
                      required_quantity__isnull=False, quantity__isnull=False)
                    | (~Q(category="MATERIAL") & Q(required_quantity__isnull=True, quantity__isnull=True))
                ),
                name="budget_coverage_quantity_valid",
            ),
            models.UniqueConstraint(
                fields=("line", "component_key", "share_key"), name="budget_coverage_share_unique",
            ),
        ]


class BudgetReview(models.Model):
    version = models.ForeignKey(BudgetVersion, on_delete=models.PROTECT, related_name="reviews")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()
    fingerprint = models.CharField(max_length=64)
    decision_at = models.DateTimeField()
    permission_context = models.JSONField(default=dict)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("version", "revision"), name="budget_review_revision_unique"),
        ]


class BudgetApproval(models.Model):
    version = models.OneToOneField(BudgetVersion, on_delete=models.PROTECT, related_name="approval")
    scope = models.ForeignKey(BudgetScope, on_delete=models.PROTECT, related_name="approvals")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    review = models.OneToOneField(BudgetReview, on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()
    fingerprint = models.CharField(max_length=64)
    decision_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    local_effective_date = models.DateField(null=True, blank=True)
    effective_zone = models.CharField(max_length=40, default="Africa/Cairo")
    policy_version = models.CharField(max_length=16, default="ECM-2")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("scope", "effective_at"), name="budget_approval_effective_unique"),
            models.CheckConstraint(
                condition=Q(effective_at__gte=models.F("decision_at")), name="budget_approval_not_backdated",
            ),
        ]


class BudgetCancellation(models.Model):
    version = models.OneToOneField(BudgetVersion, on_delete=models.PROTECT, related_name="cancellation")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    decision_at = models.DateTimeField()
    reason = models.TextField()

    class Meta:
        default_permissions = ()


class BudgetAuditEvent(models.Model):
    scope = models.ForeignKey(BudgetScope, null=True, on_delete=models.PROTECT, related_name="audit_events")
    version = models.ForeignKey(BudgetVersion, null=True, on_delete=models.PROTECT, related_name="audit_events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    operation = models.CharField(max_length=24)
    request_key = models.CharField(max_length=128, blank=True, default="")
    revision = models.PositiveIntegerField(null=True)
    fingerprint = models.CharField(max_length=64, blank=True, default="")
    reason = models.TextField(blank=True, default="")
    decision_at = models.DateTimeField()
    details = models.JSONField(default=dict)

    class Meta:
        default_permissions = ()
        indexes = [models.Index(fields=("scope", "decision_at", "id"), name="budget_audit_scope_time_idx")]


class BudgetRequest(models.Model):
    scope = models.ForeignKey(BudgetScope, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    operation = models.CharField(max_length=24)
    request_key = models.CharField(max_length=128)
    fingerprint = models.CharField(max_length=64)
    result = models.JSONField()
    decision_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("scope", "actor", "operation", "request_key"), name="budget_request_once",
            ),
        ]
