"""Synthetic-only identity evidence; deliberately not a claim or an entitlement."""
from uuid import uuid4

from django.conf import settings
from django.db import models


class FixtureScope(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    component = models.ForeignKey("contracts.ContractComponent", on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("employee", "project", "component"),
                                               name="claim_fixture_employee_scope")]


class FixtureSource(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    revision = models.ForeignKey("contracts.ContractRevision", on_delete=models.PROTECT)
    component = models.ForeignKey("contracts.ContractComponent", on_delete=models.PROTECT)
    reference = models.CharField(max_length=80)
    source_type = models.CharField(max_length=20)
    source_date = models.DateField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(source_type__in=("COST_DOCUMENT", "MEASURE_DOCUMENT"))
                                   & ~models.Q(reference__regex=r"^\s*$"), name="claim_fixture_source_shape"),
            models.UniqueConstraint(fields=("project", "revision", "component", "reference"),
                                    name="claim_fixture_document_reference"),
        ]


class FixtureEvidence(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    scope = models.ForeignKey(FixtureScope, on_delete=models.PROTECT)
    source = models.ForeignKey(FixtureSource, on_delete=models.PROTECT)
    identity_snapshot = models.JSONField()
    recorded_at = models.DateTimeField()
    status = models.CharField(max_length=20, default="EVIDENCE_REVIEW")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("scope", "source"), name="claim_fixture_evidence_once"),
            models.CheckConstraint(condition=models.Q(status="EVIDENCE_REVIEW"),
                                   name="claim_fixture_evidence_review_only"),
        ]
