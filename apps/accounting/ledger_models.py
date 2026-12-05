from decimal import Decimal
from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import Q

from .draft_models import JournalLine


class LedgerPosting(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    journal = models.OneToOneField("accounting.JournalDraft", on_delete=models.PROTECT, related_name="posting")
    revision = models.OneToOneField("accounting.JournalRevision", on_delete=models.PROTECT)
    window = models.ForeignKey("accounting.AnalysisWindow", on_delete=models.PROTECT)
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    entry_date = models.DateField()
    posted_at = models.DateTimeField()
    reversal_of = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="reversal",
    )


class LedgerLine(models.Model):
    Side = JournalLine.Side

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    posting = models.ForeignKey(LedgerPosting, on_delete=models.PROTECT, related_name="lines")
    source_line = models.OneToOneField("accounting.JournalLine", on_delete=models.PROTECT)
    position = models.PositiveSmallIntegerField()
    account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT)
    currency = models.CharField(max_length=3)
    side = models.CharField(max_length=6, choices=Side)
    amount = models.DecimalField(max_digits=20, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("posting", "position"), name="acc_ledger_position_once"),
            models.CheckConstraint(condition=Q(position__gte=1, position__lte=1000), name="acc_ledger_position"),
            models.CheckConstraint(condition=Q(currency="EGP"), name="acc_ledger_currency"),
            models.CheckConstraint(condition=Q(side__in=("DEBIT", "CREDIT")), name="acc_ledger_side"),
            models.CheckConstraint(
                condition=Q(amount__gte=Decimal("0.01"), amount__lte=10**12), name="acc_ledger_amount",
            ),
        ]


class SupplierMovement(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    ledger_line = models.OneToOneField(LedgerLine, on_delete=models.PROTECT, related_name="supplier_movement")
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    project = models.ForeignKey("projects.Project", null=True, on_delete=models.PROTECT)
    supplier = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT)
    currency = models.CharField(max_length=3)
    signed_amount = models.DecimalField(max_digits=20, decimal_places=2)
    payable_reference = models.CharField(max_length=160)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(currency="EGP"), name="acc_movement_currency"),
            models.CheckConstraint(
                condition=Q(signed_amount__gte=-(10**12), signed_amount__lte=10**12) & ~Q(signed_amount=0),
                name="acc_movement_amount",
            ),
            models.CheckConstraint(condition=~Q(payable_reference=""), name="acc_movement_reference"),
        ]


class PostingReceipt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    posting = models.OneToOneField(LedgerPosting, on_delete=models.PROTECT, related_name="receipt")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    combined = models.BooleanField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("actor", "key"), name="acc_receipt_actor_key_once"),
            models.CheckConstraint(
                condition=Q(fingerprint__regex="^[0-9a-f]{64}$"), name="acc_receipt_fingerprint",
            ),
        ]


class ReversalIntent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    journal = models.OneToOneField("accounting.JournalDraft", on_delete=models.PROTECT, related_name="reversal_intent")
    original = models.ForeignKey(LedgerPosting, on_delete=models.PROTECT, related_name="reversal_intents")
    reason = models.CharField(max_length=500)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(reason=""), name="acc_reversal_intent_reason"),
        ]
