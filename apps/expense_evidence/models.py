"""Isolated staging voucher evidence, not cash or accounting instructions."""
from uuid import uuid4

from django.conf import settings
from django.db import models


class FixtureExpenseScope(models.Model):
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    lane = models.CharField(max_length=12)
    active = models.BooleanField(default=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=models.Q(lane__in=("PREPARE","REVIEW")), name="expense_fixture_lane"),
            models.UniqueConstraint(fields=("employee","project","lane"), name="expense_fixture_scope_once"),
        ]


class FixtureExpenseVoucher(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    scope = models.ForeignKey(FixtureExpenseScope, on_delete=models.PROTECT)
    request_key = models.UUIDField(editable=False)
    evidence_date = models.DateField()
    evidence_amount = models.DecimalField(max_digits=16, decimal_places=2)
    reason = models.CharField(max_length=400)
    document_reference = models.CharField(max_length=56)
    recorded_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=models.Q(evidence_amount__gt=0)
                & ~models.Q(reason__regex=r"^\s*$")
                & models.Q(document_reference__regex=r"^SYN-EXP-[A-Z0-9-]{1,48}$"), name="expense_fixture_valid_voucher"),
            models.UniqueConstraint(fields=("scope","request_key"), name="expense_fixture_draft_replay"),
        ]


class FixtureExpenseEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    voucher = models.ForeignKey(FixtureExpenseVoucher, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=12)
    occurred_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=models.Q(kind__in=("SUBMITTED","ADMIN_OK")), name="expense_fixture_event_kind"),
            models.UniqueConstraint(fields=("voucher","kind"), name="expense_fixture_event_once"),
        ]
