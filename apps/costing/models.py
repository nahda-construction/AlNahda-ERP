import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class ServiceScope(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    reference = models.CharField(max_length=160)
    agreement_evidence = models.CharField(max_length=240)
    unit = models.CharField(max_length=24)
    ceiling = models.DecimalField(max_digits=20, decimal_places=4)
    indivisible = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "reference"), name="cst_scope_project_reference"),
            models.CheckConstraint(condition=Q(ceiling__gt=0), name="cst_scope_positive_ceiling"),
        ]


class AnalysisWindow(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    starts_on = models.DateField()
    ends_on = models.DateField()
    closed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(starts_on__lt=F("ends_on")), name="cst_window_nonempty"),
        ]


class CostRequest(models.Model):
    class Kind(models.TextChoices):
        PROOF = "PROOF", "Proof"
        INVOICE = "INVOICE", "Invoice settlement"
        ALLOCATE = "ALLOCATE", "Allocation"
        CORRECT = "CORRECT", "Quantity correction"
        REVERSE = "REVERSE", "Reversal"

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        SUBMITTED = "SUBMITTED", "Submitted"
        APPROVED = "APPROVED", "Approved"
        HELD = "HELD", "Held"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scope = models.ForeignKey(ServiceScope, on_delete=models.PROTECT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=8, choices=Kind)
    status = models.CharField(max_length=10, choices=Status, default=Status.DRAFT)
    revision = models.PositiveIntegerField(default=1)
    payload = models.JSONField()
    reason = models.TextField(blank=True, default="")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=("PROOF", "INVOICE", "ALLOCATE", "CORRECT", "REVERSE")), name="cst_request_kind"),
            models.CheckConstraint(condition=Q(status__in=("DRAFT", "SUBMITTED", "APPROVED", "HELD", "REJECTED", "CANCELLED")), name="cst_request_status"),
            models.CheckConstraint(condition=Q(revision__gt=0), name="cst_request_positive_revision"),
        ]


class PeriodAuthorization(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request = models.ForeignKey(CostRequest, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    window = models.ForeignKey(AnalysisWindow, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reason = models.TextField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("request", "revision"), name="cst_authorization_revision"),
        ]


class CostEffect(models.Model):
    class Classification(models.TextChoices):
        ORIGINAL = "ORIGINAL", "Original proof"
        LATE = "LATE", "Late proof"
        SETTLEMENT = "SETTLEMENT", "Subsequent effect"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request = models.OneToOneField(CostRequest, on_delete=models.PROTECT)
    scope = models.ForeignKey(ServiceScope, on_delete=models.PROTECT)
    window = models.ForeignKey(AnalysisWindow, on_delete=models.PROTECT)
    original = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="derivatives")
    proof = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="related_effects")
    sequence = models.PositiveBigIntegerField()
    invoice_series = models.CharField(max_length=160, blank=True)
    invoice_revision = models.CharField(max_length=160, blank=True)
    coverage_start = models.DecimalField(max_digits=20, decimal_places=4, null=True)
    coverage_end = models.DecimalField(max_digits=20, decimal_places=4, null=True)
    quantity = models.DecimalField(max_digits=20, decimal_places=4)
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    performance_date = models.DateField()
    approved_at = models.DateTimeField()
    classification = models.CharField(max_length=10, choices=Classification)
    snapshot = models.JSONField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(classification__in=("ORIGINAL", "LATE", "SETTLEMENT")), name="cst_effect_classification",
            ),
            models.CheckConstraint(
                condition=(
                    Q(coverage_start__isnull=True, coverage_end__isnull=True)
                    | (
                        Q(coverage_start__isnull=False, coverage_end__isnull=False)
                        & Q(coverage_start__gte=0, coverage_end__gt=F("coverage_start"))
                    )
                ),
                name="cst_effect_coverage",
            ),
            models.UniqueConstraint(fields=("scope", "sequence"), name="cst_effect_scope_sequence"),
            models.UniqueConstraint(
                fields=("proof", "invoice_series", "invoice_revision"),
                condition=~Q(invoice_series=""),
                name="cst_effect_invoice_revision",
            ),
        ]


class CostMovement(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    effect = models.ForeignKey(CostEffect, on_delete=models.PROTECT, related_name="movements")
    destination = models.ForeignKey("projects.WorkNode", null=True, on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=20, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("effect", "destination"), nulls_distinct=False, name="cst_movement_destination",
            ),
        ]


class CostReceipt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scope = models.ForeignKey(ServiceScope, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request = models.ForeignKey(CostRequest, on_delete=models.PROTECT)
    key = models.UUIDField()
    operation = models.CharField(max_length=10)
    fingerprint = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("scope", "actor", "key"), name="cst_receipt_once"),
        ]


class CostAudit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request = models.ForeignKey(CostRequest, on_delete=models.PROTECT, related_name="audit_events")
    scope = models.ForeignKey(ServiceScope, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    event = models.CharField(max_length=24)
    revision = models.PositiveIntegerField()
    reason = models.TextField()
    occurred_at = models.DateTimeField()
    snapshot = models.JSONField()


class ReportSnapshot(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    window = models.OneToOneField(AnalysisWindow, on_delete=models.PROTECT)
    cut_at = models.DateTimeField()


class ReportMembership(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    snapshot = models.ForeignKey(ReportSnapshot, on_delete=models.PROTECT, related_name="memberships")
    effect = models.ForeignKey(CostEffect, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("snapshot", "effect"), name="cst_report_once"),
        ]


class ServiceAccrualCandidate(models.Model):
    """Immutable source event; eligibility to post is decided separately."""

    effect = models.OneToOneField(CostEffect, on_delete=models.PROTECT, primary_key=True)
    source_revision = models.PositiveIntegerField()
    source_fingerprint = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(source_revision__gt=0, source_fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="cst_accrual_candidate_source",
            ),
        ]
