import uuid

from django.db import models
from django.db.models import F, Q


class Account(models.Model):
    class Kind(models.TextChoices):
        ASSET = "ASSET", "Asset"
        LIABILITY = "LIABILITY", "Liability"
        EQUITY = "EQUITY", "Equity"
        INCOME = "INCOME", "Income"
        EXPENSE = "EXPENSE", "Expense"

    class Nature(models.TextChoices):
        DEBIT = "DEBIT", "Debit"
        CREDIT = "CREDIT", "Credit"

    class ControlKind(models.TextChoices):
        NONE = "", "No subledger"
        SUPPLIER = "SUPPLIER", "Supplier"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT)
    company_kind = models.CharField(max_length=8, default="COMPANY", editable=False)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=160)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="children",
    )
    kind = models.CharField(max_length=9, choices=Kind)
    nature = models.CharField(max_length=6, choices=Nature)
    posting = models.BooleanField(default=False)
    control_kind = models.CharField(max_length=8, choices=ControlKind, blank=True, default="")
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("company", "code"), name="acc_account_company_code"),
            models.UniqueConstraint(fields=("id", "company"), name="acc_account_company_target"),
            models.CheckConstraint(condition=Q(company_kind="COMPANY"), name="acc_account_company_kind"),
            models.CheckConstraint(
                condition=Q(kind__in=("ASSET", "LIABILITY", "EQUITY", "INCOME", "EXPENSE")),
                name="acc_account_kind",
            ),
            models.CheckConstraint(condition=Q(nature__in=("DEBIT", "CREDIT")), name="acc_account_nature"),
            models.CheckConstraint(
                condition=Q(control_kind="") | Q(control_kind="SUPPLIER", posting=True),
                name="acc_account_control_postable",
            ),
            models.CheckConstraint(
                condition=~Q(code__regex=r"^\s*$") & ~Q(name__regex=r"^\s*$"),
                name="acc_account_identity_nonblank",
            ),
            models.CheckConstraint(
                condition=Q(parent__isnull=True) | ~Q(parent_id=F("id")),
                name="acc_account_parent_not_self",
            ),
        ]


class CostCenter(models.Model):
    class Kind(models.TextChoices):
        PROJECT = "PROJECT", "Project"
        DEPARTMENT = "DEPARTMENT", "Department"
        SHARED = "SHARED", "Undistributed shared costs"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT)
    company_kind = models.CharField(max_length=8, default="COMPANY", editable=False)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=10, choices=Kind)
    project = models.ForeignKey("projects.Project", null=True, blank=True, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("company", "code"), name="acc_center_company_code"),
            models.CheckConstraint(condition=Q(company_kind="COMPANY"), name="acc_center_company_kind"),
            models.CheckConstraint(
                condition=(
                    Q(kind="PROJECT", project__isnull=False)
                    | Q(kind__in=("DEPARTMENT", "SHARED"), project__isnull=True)
                ),
                name="acc_center_project_scope",
            ),
            models.CheckConstraint(
                condition=~Q(code__regex=r"^\s*$") & ~Q(name__regex=r"^\s*$"),
                name="acc_center_identity_nonblank",
            ),
        ]
