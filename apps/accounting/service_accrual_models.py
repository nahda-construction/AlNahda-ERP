"""Protected records for the explicitly registered synthetic service sample."""

from django.conf import settings
from django.db import models


class ServiceAccrualSample(models.Model):
    candidate = models.OneToOneField("costing.ServiceAccrualCandidate", on_delete=models.PROTECT, primary_key=True)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    supplier = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    work_node = models.ForeignKey("projects.WorkNode", on_delete=models.PROTECT)
    expense = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="+")
    payable = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="+")
    window = models.ForeignKey("accounting.AnalysisWindow", on_delete=models.PROTECT)
    payable_reference = models.CharField(max_length=160)
    login_name = models.CharField(max_length=63)
    login_oid = models.PositiveBigIntegerField()
    service_actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("company", "project"), name="acc_service_sample_scope"),
        ]


class ServiceAccrualWitness(models.Model):
    sample = models.OneToOneField(ServiceAccrualSample, on_delete=models.PROTECT, primary_key=True)
    revision = models.OneToOneField("accounting.JournalRevision", on_delete=models.PROTECT)
    approver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    source_fingerprint = models.CharField(max_length=64)
    journal_fingerprint = models.CharField(max_length=64)
    witnessed_at = models.DateTimeField()


class ServiceAccrualClaim(models.Model):
    # Sample pins company and original service part. This card only permits the
    # first service accrual kind; transport keys never select this row.
    sample = models.OneToOneField(ServiceAccrualSample, on_delete=models.PROTECT, primary_key=True)
    posting = models.OneToOneField("accounting.LedgerPosting", on_delete=models.PROTECT)
