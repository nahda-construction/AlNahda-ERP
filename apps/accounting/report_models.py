"""Fixed synthetic accounting cutoff membership and downstream evidence."""

import uuid

from django.db import models
from django.db.models import Q


class AnalysisCutoff(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    window = models.ForeignKey("accounting.AnalysisWindow", on_delete=models.PROTECT, related_name="cutoffs")
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT)
    starts_on = models.DateField()
    ends_on = models.DateField()
    captured_at = models.DateTimeField()
    sealed = models.BooleanField(default=False, db_default=False, editable=False)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(starts_on__lt=models.F("ends_on")), name="acc_cutoff_positive_duration")]
        indexes = [models.Index(fields=("window", "-captured_at"), name="acc_cutoff_window_time")]


class CutoffPosting(models.Model):
    cutoff = models.ForeignKey(AnalysisCutoff, on_delete=models.PROTECT, related_name="posting_memberships")
    posting = models.ForeignKey("accounting.LedgerPosting", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("cutoff", "posting"), name="acc_cutoff_posting_unique"),
        ]


class CutoffPayable(models.Model):
    cutoff = models.ForeignKey(AnalysisCutoff, on_delete=models.PROTECT, related_name="payable_memberships")
    movement = models.ForeignKey("accounting.SupplierMovement", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("cutoff", "movement"), name="acc_cutoff_payable_unique"),
        ]


class PostingDependency(models.Model):
    class Kind(models.TextChoices):
        PAYMENT = "PAYMENT", "Synthetic payment evidence"
        ALLOCATION = "ALLOCATION", "Synthetic allocation evidence"
        DOWNSTREAM = "DOWNSTREAM", "Synthetic downstream effect"
        UNRESOLVED = "UNRESOLVED", "Unresolved dependency evidence"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    posting = models.ForeignKey("accounting.LedgerPosting", on_delete=models.PROTECT, related_name="dependencies")
    kind = models.CharField(max_length=12, choices=Kind)
    evidence_reference = models.CharField(max_length=160)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=("PAYMENT", "ALLOCATION", "DOWNSTREAM", "UNRESOLVED")),
                name="acc_dependency_known_kind",
            ),
            models.CheckConstraint(
                condition=~Q(evidence_reference__regex=r"^[[:space:]]*$"),
                name="acc_dependency_reference_not_blank",
            ),
            models.UniqueConstraint(
                fields=("posting", "kind", "evidence_reference"), name="acc_dependency_unique",
            ),
        ]
