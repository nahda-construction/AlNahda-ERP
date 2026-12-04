"""Pre-posting accounting records for the approved synthetic supplier sample."""

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class AnalysisWindow(models.Model):
    """Setup-only company window; employee routes cannot change it."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT)
    starts_on = models.DateField()
    ends_on = models.DateField()
    closed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(starts_on__lt=F("ends_on")), name="acc_window_positive_duration",
            ),
        ]


class SupplierEnrollment(models.Model):
    """Setup-only evidence that an external Party acts as a sample supplier."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    party = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("company", "party"), name="acc_supplier_enrollment_unique",
            ),
            models.CheckConstraint(
                condition=~Q(company=F("party")), name="acc_supplier_enrollment_external",
            ),
        ]


class JournalDraft(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        SUBMITTED = "SUBMITTED", "Submitted"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        WITHDRAWN = "WITHDRAWN", "Withdrawn"
        POSTED = "POSTED", "Posted"

    class Kind(models.TextChoices):
        SUPPLIER_ACCRUAL = "SUPPLIER_ACCRUAL", "Synthetic supplier accrual"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT, null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=20, choices=Kind, default=Kind.SUPPLIER_ACCRUAL)
    voucher_reference = models.CharField(max_length=160)
    status = models.CharField(max_length=12, choices=Status, default=Status.DRAFT)
    revision = models.PositiveIntegerField(default=1)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True,
    )
    approved_fingerprint = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("company", "kind", "voucher_reference"), name="acc_voucher_identity_unique",
            ),
            models.CheckConstraint(
                condition=Q(kind="SUPPLIER_ACCRUAL"), name="acc_draft_synthetic_kind",
            ),
            models.CheckConstraint(
                condition=Q(status__in=("DRAFT", "SUBMITTED", "APPROVED", "REJECTED", "WITHDRAWN", "POSTED")),
                name="acc_draft_status",
            ),
            models.CheckConstraint(condition=Q(revision__gte=1), name="acc_draft_positive_revision"),
            models.CheckConstraint(
                condition=(
                    Q(status__in=("APPROVED", "POSTED"), approved_by__isnull=False,
                      approved_fingerprint__regex="^[0-9a-f]{64}$")
                    | (~Q(status__in=("APPROVED", "POSTED")) & Q(approved_by__isnull=True, approved_fingerprint=""))
                ),
                name="acc_draft_approval_shape",
            ),
            models.CheckConstraint(
                condition=Q(approved_by__isnull=True) | ~Q(approved_by=F("created_by")),
                name="acc_draft_no_self_approval",
            ),
        ]


class JournalRevision(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    journal = models.ForeignKey(JournalDraft, on_delete=models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    document_date = models.DateField()
    entry_date = models.DateField()
    service_date = models.DateField()
    accepted_on = models.DateField()
    evidence_reference = models.CharField(max_length=160)
    supplier = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    payable_reference = models.CharField(max_length=160)
    recognition_reason = models.CharField(max_length=500)
    rule_version = models.CharField(max_length=40)
    fingerprint = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("journal", "number"), name="acc_revision_number_unique"),
            models.CheckConstraint(condition=Q(number__gte=1), name="acc_revision_positive_number"),
            models.CheckConstraint(
                condition=Q(fingerprint__regex="^[0-9a-f]{64}$"), name="acc_revision_fingerprint_shape",
            ),
        ]


class JournalLine(models.Model):
    class Side(models.TextChoices):
        DEBIT = "DEBIT", "Debit"
        CREDIT = "CREDIT", "Credit"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    revision = models.ForeignKey(JournalRevision, on_delete=models.PROTECT, related_name="lines")
    position = models.PositiveSmallIntegerField()
    account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT)
    side = models.CharField(max_length=6, choices=Side)
    currency = models.CharField(max_length=3, default="EGP")
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT, null=True, blank=True)
    center = models.ForeignKey("accounting.CostCenter", on_delete=models.PROTECT, null=True, blank=True)
    work_node = models.ForeignKey("projects.WorkNode", on_delete=models.PROTECT, null=True, blank=True)
    vendor = models.ForeignKey("projects.Party", on_delete=models.PROTECT, null=True, blank=True)
    cost_element = models.CharField(max_length=20, blank=True, default="")
    payable_reference = models.CharField(max_length=160, blank=True, default="")
    account_code = models.CharField(max_length=40)
    account_name = models.CharField(max_length=160)
    center_code = models.CharField(max_length=40, blank=True, default="")
    center_name = models.CharField(max_length=160, blank=True, default="")
    work_node_code = models.CharField(max_length=40, blank=True, default="")
    work_node_name = models.CharField(max_length=160, blank=True, default="")
    vendor_code = models.CharField(max_length=40, blank=True, default="")
    vendor_name = models.CharField(max_length=160, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("revision", "position"), name="acc_line_position_unique"),
            models.CheckConstraint(condition=Q(position__range=(1, 1000)), name="acc_line_position_capacity"),
            models.CheckConstraint(condition=Q(side__in=("DEBIT", "CREDIT")), name="acc_line_single_side"),
            models.CheckConstraint(condition=Q(currency="EGP"), name="acc_line_egp_only"),
            models.CheckConstraint(
                condition=Q(amount__gte=Decimal("0.01"), amount__lte=1000000000000), name="acc_line_amount_capacity",
            ),
        ]


class JournalAudit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    journal = models.ForeignKey(JournalDraft, on_delete=models.PROTECT, related_name="audit_events")
    revision = models.ForeignKey(JournalRevision, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    event = models.CharField(max_length=12)
    reason = models.CharField(max_length=500, blank=True, default="")
    occurred_at = models.DateTimeField()
    approval_witnessed = models.BooleanField(default=False, db_default=False, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(approval_witnessed=False) | Q(event="APPROVED"),
                name="acc_witnessed_only_for_approval",
            ),
            models.UniqueConstraint(
                fields=("revision",), condition=Q(event="APPROVED"), name="acc_one_approval_per_revision",
            ),
            models.CheckConstraint(
                condition=Q(event__in=("PREPARED", "REVISED", "SUBMITTED", "APPROVED", "REJECTED", "WITHDRAWN", "POSTED")),
                name="acc_audit_event",
            ),
        ]
