from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class PurchaseEvidence(models.Model):
    class Route(models.TextChoices):
        FORMAL = "FORMAL", "Purchase order"
        DIRECT = "DIRECT", "Direct purchase"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    supplier = models.ForeignKey("projects.Party", on_delete=models.PROTECT)
    identity = models.CharField(max_length=160)
    document_reference = models.CharField(max_length=160)
    route = models.CharField(max_length=6, choices=Route)
    currency = models.CharField(max_length=3)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "supplier", "identity"), name="purch_evidence_identity_once"),
            models.CheckConstraint(
                condition=Q(route__in=("FORMAL", "DIRECT")) & Q(currency__regex=r"^[A-Z]{3}$")
                & ~Q(identity__regex=r"^\s*$") & ~Q(document_reference__regex=r"^\s*$"),
                name="purch_evidence_shape",
            ),
        ]


class PurchaseLine(models.Model):
    class Kind(models.TextChoices):
        GOODS = "GOODS", "Goods"
        SERVICE = "SERVICE", "Service"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    purchase = models.ForeignKey(PurchaseEvidence, on_delete=models.PROTECT)
    number = models.PositiveIntegerField()
    item_code = models.CharField(max_length=80)
    kind = models.CharField(max_length=7, choices=Kind)
    work_node = models.ForeignKey("projects.WorkNode", null=True, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=20, decimal_places=4)
    unit = models.CharField(max_length=40)
    unit_price = models.DecimalField(max_digits=20, decimal_places=4)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("purchase", "number"), name="purch_source_line_once"),
            models.CheckConstraint(
                condition=Q(kind__in=("GOODS", "SERVICE"), number__gt=0,
                            quantity__gt=0, quantity__lt=10**16, unit_price__gte=0, unit_price__lt=10**16)
                & ~Q(item_code__regex=r"^\s*$") & ~Q(unit__regex=r"^\s*$"),
                name="purch_source_line_shape",
            ),
        ]


class ReceiptEvidence(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    purchase = models.ForeignKey(PurchaseEvidence, on_delete=models.PROTECT)
    document_reference = models.CharField(max_length=160, unique=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(document_reference__regex=r"^\s*$"), name="purch_receipt_reference_present"),
        ]


class ReceiptLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    receipt = models.ForeignKey(ReceiptEvidence, on_delete=models.PROTECT)
    purchase_line = models.ForeignKey(PurchaseLine, on_delete=models.PROTECT)
    coverage_reference = models.CharField(max_length=160, unique=True)
    received = models.DecimalField(max_digits=20, decimal_places=4)
    accepted = models.DecimalField(max_digits=20, decimal_places=4)
    rejected = models.DecimalField(max_digits=20, decimal_places=4)
    unit = models.CharField(max_length=40)
    service_effect = models.ForeignKey("costing.CostEffect", null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(received__gt=0, received__lt=10**16, accepted__gte=0, rejected__gte=0)
                & Q(received__gte=F("accepted") + F("rejected")) & ~Q(unit__regex=r"^\s*$") & ~Q(coverage_reference__regex=r"^\s*$"),
                name="purch_receipt_quantities",
            ),
        ]


class SupplierInvoice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    supplier = models.ForeignKey("projects.Party", on_delete=models.PROTECT)
    supplier_reference = models.CharField(max_length=160)
    currency = models.CharField(max_length=3)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("supplier", "supplier_reference"), name="purch_supplier_invoice_once"),
            models.CheckConstraint(
                condition=~Q(supplier_reference__regex=r"^\s*$") & Q(currency__regex=r"^[A-Z]{3}$"), name="purch_invoice_shape",
            ),
        ]


class InvoiceLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    invoice = models.ForeignKey(SupplierInvoice, on_delete=models.PROTECT, related_name="lines")
    number = models.PositiveIntegerField()
    purchase_line = models.ForeignKey(PurchaseLine, null=True, on_delete=models.PROTECT)
    item_code = models.CharField(max_length=80)
    quantity = models.DecimalField(max_digits=20, decimal_places=4)
    unit = models.CharField(max_length=40)
    unit_price = models.DecimalField(max_digits=20, decimal_places=4)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("invoice", "number"), name="purch_invoice_line_once"),
            models.CheckConstraint(
                condition=Q(number__gt=0, quantity__gt=0, quantity__lt=10**16, unit_price__gte=0, unit_price__lt=10**16)
                & ~Q(item_code__regex=r"^\s*$") & ~Q(unit__regex=r"^\s*$"), name="purch_invoice_line_shape",
            ),
        ]


class MatchDecision(models.Model):
    class Reason(models.TextChoices):
        MATCHED = "MATCHED", "مطابق"
        MISSING_PURCHASE = "MISSING_PURCHASE", "دليل الشراء غير متوفر"
        WRONG_SCOPE = "WRONG_SCOPE", "المشروع أو المورد غير مطابق"
        WRONG_ITEM = "WRONG_ITEM", "الصنف غير مطابق"
        WRONG_UNIT = "WRONG_UNIT", "وحدة القياس غير مطابقة"
        WRONG_CURRENCY = "WRONG_CURRENCY", "العملة غير مطابقة"
        PRICE_DIFFERENCE = "PRICE_DIFFERENCE", "سعر الوحدة غير مطابق"
        ACCEPTED_QUANTITY = "ACCEPTED_QUANTITY", "الكمية المستلمة والمقبولة والمتبقية غير كافية"
        ORDER_QUANTITY = "ORDER_QUANTITY", "كمية مستند الشراء المتبقية غير كافية"
        ACCRUAL_OVERLAP = "ACCRUAL_OVERLAP", "تغطية استحقاق خدمة قائمة أو غير محسومة"

    invoice_line = models.OneToOneField(InvoiceLine, on_delete=models.PROTECT, primary_key=True)
    reason = models.CharField(max_length=20, choices=Reason)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    checked_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__in=(
                    "MATCHED", "MISSING_PURCHASE", "WRONG_SCOPE", "WRONG_ITEM", "WRONG_UNIT",
                    "WRONG_CURRENCY", "PRICE_DIFFERENCE", "ACCEPTED_QUANTITY", "ORDER_QUANTITY", "ACCRUAL_OVERLAP",
                )), name="purch_decision_reason",
            ),
        ]


class MatchAllocation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    decision = models.ForeignKey(MatchDecision, on_delete=models.PROTECT, related_name="allocations")
    receipt_line = models.ForeignKey(ReceiptLine, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=20, decimal_places=4)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("decision", "receipt_line"), name="purch_receipt_usage_once"),
            models.CheckConstraint(
                condition=Q(quantity__gt=0, quantity__lt=10**16), name="purch_allocation_quantity",
            ),
        ]


class InvoiceNetEvidence(models.Model):
    """Append-only synthetic invoice-net documentation for a specific line set."""

    class Shape(models.TextChoices):
        LINE_NET_ONLY = "LINE_NET_ONLY", "صافي البنود فقط"
        UNCLASSIFIED = "UNCLASSIFIED", "مبلغ خارج التصنيف"

    invoice = models.ForeignKey(SupplierInvoice, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    reference = models.CharField(max_length=160)
    shape = models.CharField(max_length=14, choices=Shape)
    # Keep documented cents verbatim; a numeric typmod could round at insertion.
    documented_net = models.CharField(max_length=21)
    content_fingerprint = models.CharField(max_length=64, editable=False)
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("invoice", "revision"), name="purch_net_revision_once"),
            models.CheckConstraint(
                condition=Q(revision__gt=0, shape__in=("LINE_NET_ONLY", "UNCLASSIFIED"))
                & ~Q(reference__regex=r"^\s*$")
                & Q(documented_net__regex=r"^[0-9]{1,18}\.[0-9]{2}$")
                & Q(content_fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="purch_net_evidence_shape",
            ),
        ]


class SupplierInvoiceApproval(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    invoice = models.ForeignKey(SupplierInvoice, on_delete=models.PROTECT)
    evidence = models.ForeignKey(InvoiceNetEvidence, on_delete=models.PROTECT)
    approver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    readiness_fingerprint = models.CharField(max_length=64)
    approved_at = models.DateTimeField()
    same_preparer_and_approver = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("invoice", "readiness_fingerprint"), name="purch_approve_version_once"),
            models.CheckConstraint(
                condition=Q(readiness_fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="purch_approve_fingerprint_shape",
            ),
        ]


class InvoicePayableWitness(models.Model):
    """A synthetic finance rule pinned to one immutable approval version."""

    approval = models.OneToOneField(SupplierInvoiceApproval, on_delete=models.PROTECT, primary_key=True)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT)
    expense = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="+")
    payable = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="+")
    center = models.ForeignKey("accounting.CostCenter", on_delete=models.PROTECT)
    window = models.ForeignKey("accounting.AnalysisWindow", on_delete=models.PROTECT)
    entry_date = models.DateField()
    rule_reference = models.CharField(max_length=160)
    login_name = models.CharField(max_length=63)
    login_oid = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~Q(rule_reference__regex=r"^\s*$") & ~Q(login_name__regex=r"^\s*$")
                & ~Q(expense=F("payable")) & Q(login_oid__gt=0),
                name="purch_payable_witness_shape",
            ),
        ]


class AtomicInvoiceRule(models.Model):
    """One isolated synthetic purchase scope, with an explicit frozen finance rule."""

    invoice = models.OneToOneField(SupplierInvoice, on_delete=models.PROTECT, primary_key=True)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    project = models.OneToOneField("projects.Project", on_delete=models.PROTECT)
    supplier = models.OneToOneField("projects.Party", on_delete=models.PROTECT, related_name="+")
    expense = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="+")
    payable = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="+")
    center = models.ForeignKey("accounting.CostCenter", on_delete=models.PROTECT)
    window = models.ForeignKey("accounting.AnalysisWindow", on_delete=models.PROTECT)
    document_date = models.DateField()
    service_date = models.DateField()
    accepted_on = models.DateField()
    entry_date = models.DateField()
    readiness_fingerprint = models.CharField(max_length=64)
    rule_version = models.CharField(max_length=40)
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    publisher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(readiness_fingerprint__regex=r"^[0-9a-f]{64}$",
                            rule_version="S2-PURCH-INVOICE-PAYABLE-01/v1")
                & ~Q(maker=F("publisher")),
                name="purch_atomic_rule_shape",
            ),
        ]


class AtomicInvoicePosting(models.Model):
    """An append-only bridge shared by the source event and the accounting bundle."""

    rule = models.OneToOneField(AtomicInvoiceRule, on_delete=models.PROTECT, primary_key=True)
    approval = models.OneToOneField(SupplierInvoiceApproval, on_delete=models.PROTECT)
    journal = models.OneToOneField("accounting.JournalDraft", on_delete=models.PROTECT)


class ManualInvoiceBinding(models.Model):
    """The purchasing approval selected in an exact accounting draft revision."""

    revision = models.OneToOneField("accounting.JournalRevision", on_delete=models.PROTECT, primary_key=True)
    approval = models.ForeignKey(SupplierInvoiceApproval, on_delete=models.PROTECT)


class ManualInvoicePosting(models.Model):
    """One first manual payable for an independently approved supplier invoice."""

    invoice = models.OneToOneField(SupplierInvoice, on_delete=models.PROTECT, primary_key=True)
    posting = models.OneToOneField("accounting.LedgerPosting", on_delete=models.PROTECT)


class SyntheticInvoiceEntry(models.Model):
    """Scope and replay witness for one isolated browser-entered service invoice."""

    invoice = models.OneToOneField(SupplierInvoice, on_delete=models.PROTECT, primary_key=True)
    receipt_line = models.ForeignKey(ReceiptLine, on_delete=models.PROTECT)
    preparer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_key = models.UUIDField()
    request_digest = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("preparer", "request_key"), name="purch_entry_replay_once"),
            models.CheckConstraint(condition=Q(request_digest__regex=r"^[0-9a-f]{64}$"),
                                   name="purch_entry_digest_shape"),
        ]


class SyntheticInvoiceWorkflowPolicy(models.Model):
    """One explicit test-only accounting policy for a single project."""

    project = models.OneToOneField("projects.Project", on_delete=models.PROTECT)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT)
    expense = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="+")
    payable = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="+")
    center = models.ForeignKey("accounting.CostCenter", on_delete=models.PROTECT)
    version = models.CharField(max_length=40, default="SYNTHETIC-INV-POLICY/v1")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(version="SYNTHETIC-INV-POLICY/v1") & ~Q(expense=F("payable")),
                                   name="purch_workflow_policy_v1"),
        ]


class SyntheticInvoiceWorkflowDraft(models.Model):
    """Proof that the draft was entered through a particular workflow policy."""

    invoice = models.OneToOneField(SyntheticInvoiceEntry, on_delete=models.PROTECT, primary_key=True)
    policy = models.ForeignKey(SyntheticInvoiceWorkflowPolicy, on_delete=models.PROTECT)


class SyntheticWorkflowPostIntent(models.Model):
    """Private SQL intent. Included in Django state for correct isolated DB flush."""

    invoice = models.OneToOneField(SyntheticInvoiceWorkflowDraft, primary_key=True, on_delete=models.PROTECT)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT, db_index=False)
    journal_id = models.UUIDField(unique=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, db_index=False)
    request_key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    transaction_id = models.BigIntegerField()
    login_role = models.CharField(max_length=63)

    class Meta:
        db_table = "purchasing_workflow_post_intent"
        constraints = [models.CheckConstraint(condition=Q(fingerprint__regex=r"^[a-f0-9]{64}$"),
                                              name="purch_workflow_intent_fingerprint")]


class SyntheticWorkflowFirstPayable(models.Model):
    """An immutable company/invoice identity and the genuine accounting outcome."""

    pk = models.CompositePrimaryKey("company_id", "invoice_id")
    invoice = models.OneToOneField(SyntheticInvoiceWorkflowDraft, on_delete=models.PROTECT)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT, db_index=False)
    approval = models.OneToOneField(SupplierInvoiceApproval, on_delete=models.PROTECT)
    journal = models.OneToOneField("accounting.JournalDraft", on_delete=models.PROTECT)
    posting = models.OneToOneField("accounting.LedgerPosting", on_delete=models.PROTECT)
    receipt = models.OneToOneField("accounting.PostingReceipt", on_delete=models.PROTECT)

    class Meta:
        db_table = "purchasing_workflow_first_payable"


class SyntheticServiceAcceptanceEntitlement(models.Model):
    """Opt-in disposable test fixture, not an operational approval permission."""

    project = models.OneToOneField("projects.Project", on_delete=models.PROTECT)
    purchase_line = models.OneToOneField(PurchaseLine, on_delete=models.PROTECT)
    recorder = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.CharField(max_length=40, default="SYN-SERVICE-ACCEPT/v1")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(version="SYN-SERVICE-ACCEPT/v1"), name="purch_service_evidence_v1"),
        ]


class SyntheticServiceAcceptanceRecord(models.Model):
    """Append-only provenance for the first isolated partial acceptance evidence."""

    entitlement = models.OneToOneField(SyntheticServiceAcceptanceEntitlement, on_delete=models.PROTECT)
    receipt_line = models.OneToOneField(ReceiptLine, on_delete=models.PROTECT)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField()
    request_key = models.UUIDField()
    request_digest = models.CharField(max_length=64)
    rejection_reason = models.CharField(max_length=240, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(request_digest__regex=r"^[a-f0-9]{64}$"),
                                   name="purch_service_record_digest"),
        ]


class SyntheticDirectPurchaseEntitlement(models.Model):
    project = models.OneToOneField("projects.Project", on_delete=models.PROTECT)
    company = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    supplier = models.ForeignKey("projects.Party", on_delete=models.PROTECT, related_name="+")
    work_node = models.ForeignKey("projects.WorkNode", on_delete=models.PROTECT)
    recorder = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    item_code = models.CharField(max_length=80)
    unit = models.CharField(max_length=40)
    version = models.CharField(max_length=40, default="SYN-DIRECT-PROOF/v1")


class SyntheticDirectPurchaseRecord(models.Model):
    entitlement = models.OneToOneField(SyntheticDirectPurchaseEntitlement, on_delete=models.PROTECT)
    purchase_line = models.OneToOneField(PurchaseLine, on_delete=models.PROTECT)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField()
    request_key = models.UUIDField()
    request_digest = models.CharField(max_length=64)
