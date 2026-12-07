import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.projects.models import Project


class OwnerContract(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.OneToOneField(Project, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    status = models.CharField(max_length=8, choices=Project.Status, default=Project.Status.ACTIVE)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=("ACTIVE", "ARCHIVED")), name="ownercontract_status_valid",
            ),
        ]


class ContractRevision(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        APPROVED = "APPROVED", "Approved"
        SUPERSEDED = "SUPERSEDED", "Superseded"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contract = models.ForeignKey(OwnerContract, on_delete=models.PROTECT, related_name="revisions")
    revision_no = models.PositiveIntegerField()
    valid_from = models.DateField()
    status = models.CharField(max_length=10, choices=Status, default=Status.DRAFT)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("contract", "revision_no"), name="contract_revision_number_unique",
            ),
            models.CheckConstraint(
                condition=Q(revision_no__gt=0), name="contract_revision_number_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status="DRAFT", approved_by__isnull=True, approved_at__isnull=True)
                    | Q(
                        status__in=("APPROVED", "SUPERSEDED"),
                        approved_by__isnull=False,
                        approved_at__isnull=False,
                    )
                ),
                name="contract_revision_approval_valid",
            ),
        ]


class ContractComponent(models.Model):
    class PricingMethod(models.TextChoices):
        COST_PLUS = "COST_PLUS", "Cost plus"
        UNIT_PRICE = "UNIT_PRICE", "Unit price"
        LUMP_SUM = "LUMP_SUM", "Lump sum"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    revision = models.ForeignKey(ContractRevision, on_delete=models.PROTECT, related_name="components")
    component_code = models.CharField(max_length=40)
    name = models.CharField(max_length=160)
    pricing_method = models.CharField(max_length=10, choices=PricingMethod)
    fee_rate = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)
    unit_price = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    stage_amount = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("revision", "component_code"), name="contract_component_code_unique",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        pricing_method="COST_PLUS", fee_rate__isnull=False, fee_rate__gte=0,
                        unit_price__isnull=True, stage_amount__isnull=True,
                    )
                    | Q(
                        pricing_method="UNIT_PRICE", unit_price__isnull=False, unit_price__gt=0,
                        fee_rate__isnull=True, stage_amount__isnull=True,
                    )
                    | Q(
                        pricing_method="LUMP_SUM", stage_amount__isnull=False, stage_amount__gt=0,
                        fee_rate__isnull=True, unit_price__isnull=True,
                    )
                ),
                name="contract_component_pricing_valid",
            ),
        ]


class SyntheticTechnicalMeasureAssignment(models.Model):
    """Commissioned labor-only unit-price fixture: no price or commercial action."""
    project = models.OneToOneField(Project, on_delete=models.PROTECT)
    execution_item = models.ForeignKey("projects.WorkNode", on_delete=models.PROTECT)
    recorder = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    engineer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    assignment_reference = models.CharField(max_length=80)
    version = models.CharField(max_length=40, default="SYN-LABOR-UP/v1")
    maximum = models.DecimalField(max_digits=20, decimal_places=4, default=100)
    previous = models.DecimalField(max_digits=20, decimal_places=4, default=20)
    unit = models.CharField(max_length=10, default="m²")

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(version="SYN-LABOR-UP/v1",maximum=100,previous=20,
            unit="m²") & ~Q(recorder=models.F("engineer")) & ~Q(assignment_reference__regex=r"^\s*$"),
            name="contracts_synthetic_meas_assignment")]


class SyntheticTechnicalMeasurement(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assignment = models.OneToOneField(SyntheticTechnicalMeasureAssignment, on_delete=models.PROTECT)
    source = models.CharField(max_length=160)
    current = models.DecimalField(max_digits=20, decimal_places=4)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField()
    replay_key = models.UUIDField()

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(current__gt=0,current__lte=80) & ~Q(source__regex=r"^\s*$"),
            name="contracts_synthetic_meas_current")]


class SyntheticTechnicalMeasureCheck(models.Model):
    measurement = models.OneToOneField(SyntheticTechnicalMeasurement, on_delete=models.PROTECT)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    checked_at = models.DateTimeField()
    replay_key = models.UUIDField()


class SyntheticTechnicalHistoryMeasurement(models.Model):
    """One immutable stage on a distinct opt-in two-measurement test lane."""
    execution_document_date = models.DateField(null=True)
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assignment = models.ForeignKey(SyntheticTechnicalMeasureAssignment, on_delete=models.PROTECT)
    ordinal = models.PositiveSmallIntegerField()
    predecessor = models.OneToOneField("self", on_delete=models.PROTECT, null=True)
    source = models.CharField(max_length=160)
    current = models.DecimalField(max_digits=20, decimal_places=4)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField()
    replay_key = models.UUIDField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("assignment","ordinal"),name="contracts_syn_hist_stage"),
            models.UniqueConstraint(fields=("assignment","source"),name="contracts_syn_hist_source"),
            models.UniqueConstraint(fields=("assignment","replay_key"),name="contracts_syn_hist_replay"),
            models.CheckConstraint(condition=(
                (Q(ordinal=1,predecessor__isnull=True) | Q(ordinal=2,predecessor__isnull=False))
                & Q(current__gt=0,current__lte=100) & ~Q(source__regex=r"^\s*$")
            ),name="contracts_syn_hist_bounds"),
        ]


class SyntheticTechnicalHistoryCheck(models.Model):
    measurement = models.OneToOneField(SyntheticTechnicalHistoryMeasurement, on_delete=models.PROTECT)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    checked_at = models.DateTimeField()
    replay_key = models.UUIDField()


class SyntheticMilestoneAssignment(models.Model):
    """One predefined test-stage for a synthetic lump-sum subcontract, without valuation."""
    project = models.OneToOneField(Project, on_delete=models.PROTECT)
    execution_item = models.ForeignKey("projects.WorkNode", on_delete=models.PROTECT)
    recorder = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    engineer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    milestone_code = models.CharField(max_length=80)
    evidence_version = models.CharField(max_length=40)

    class Meta:
        constraints = [models.CheckConstraint(condition=(
            ~Q(recorder=models.F("engineer")) & Q(milestone_code__regex=r"^SYN-[A-Z0-9-]+$")
            & Q(evidence_version__regex=r"^V[1-9][0-9]*$")
        ),name="contracts_syn_milestone_scope")]


class SyntheticMilestoneReference(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assignment = models.OneToOneField(SyntheticMilestoneAssignment, on_delete=models.PROTECT)
    source = models.CharField(max_length=160)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField()
    replay_key = models.UUIDField()

    class Meta:
        constraints = [models.CheckConstraint(condition=~Q(source__regex=r"^\s*$"),
                                             name="contracts_syn_milestone_source")]


class SyntheticMilestoneReview(models.Model):
    reference = models.OneToOneField(SyntheticMilestoneReference, on_delete=models.PROTECT)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField()
    replay_key = models.UUIDField()
