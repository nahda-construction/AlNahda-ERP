"""Read the two independent accounting records at one fixed cutoff."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import Exists, OuterRef
from django.http import Http404

from apps.access_control.policies import Action, can_access_accounting_scope, projects_for
from apps.projects.models import Party

from .ledger_models import LedgerLine, SupplierMovement
from .report_models import AnalysisCutoff, CutoffPayable, CutoffPosting


ZERO = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class TrialBalanceRow:
    account_id: UUID
    account_code: str
    currency: str
    opening_debit: Decimal
    opening_credit: Decimal
    debit: Decimal
    credit: Decimal

    @property
    def closing_balance(self):
        return self.opening_debit + self.debit - self.opening_credit - self.credit


@dataclass(frozen=True, slots=True)
class SupplierTotals:
    opening: Decimal
    debits: Decimal
    credits: Decimal

    @property
    def movement(self):
        return self.credits - self.debits

    @property
    def balance(self):
        return self.opening + self.movement


@dataclass(frozen=True, slots=True)
class SupplierReconciliationRow:
    account_id: UUID
    currency: str
    project_id: UUID | None
    supplier_id: UUID
    payable_reference: str
    ledger: SupplierTotals
    subledger: SupplierTotals

    @property
    def matches(self):
        return self.ledger == self.subledger

    @property
    def balance_difference(self):
        return self.ledger.balance - self.subledger.balance


@dataclass(frozen=True, slots=True)
class CutoffReport:
    cutoff: AnalysisCutoff
    project_id: UUID | None
    posting_count: int
    trial_balance: tuple[TrialBalanceRow, ...]
    activity: tuple[TrialBalanceRow, ...]
    reconciliation: tuple[SupplierReconciliationRow, ...]

    @property
    def matches(self):
        return all(row.matches for row in self.reconciliation)

    @property
    def total_debit(self):
        return sum((row.debit for row in self.activity), ZERO)

    @property
    def total_credit(self):
        return sum((row.credit for row in self.activity), ZERO)


def cutoffs_for(actor, company_id, project_id=None):
    """List only cutoffs whose reporting scope this employee may read."""
    cutoffs = AnalysisCutoff.objects.filter(
        company_id=company_id, company__identity_kind=Party.Kind.COMPANY, company__active=True, sealed=True,
    )
    postings = CutoffPosting.objects.filter(cutoff_id=OuterRef("pk"))
    payables = CutoffPayable.objects.filter(cutoff_id=OuterRef("pk"))

    if not can_access_accounting_scope(actor, Action.ACC_VIEW, project_id):
        return cutoffs.none()
    if project_id is not None:
        # Even an empty project result is valid at a company cutoff.
        return cutoffs.order_by("-captured_at", "-id")

    visible_projects = projects_for(actor, Action.ACC_VIEW)
    # Company totals are only available when every source project is visible.
    return cutoffs.filter(
        ~Exists(postings.filter(posting__journal__project__isnull=False).exclude(
            posting__journal__project__in=visible_projects,
        )),
        ~Exists(payables.filter(movement__project__isnull=False).exclude(
            movement__project__in=visible_projects,
        )),
        ~Exists(payables.filter(movement__ledger_line__posting__journal__project__isnull=False).exclude(
            movement__ledger_line__posting__journal__project__in=visible_projects,
        )),
    ).order_by("-captured_at", "-id")


def _record_supplier(totals, key, signed_amount, before_start):
    account = totals[key]
    if before_start:
        account[0] += signed_amount
    elif signed_amount < ZERO:
        account[1] -= signed_amount
    else:
        account[2] += signed_amount


def _lock_read_authorization(actor):
    if not actor.is_authenticated or actor.pk is None:
        raise PermissionDenied
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.acc_lock_report_access(%s)", [actor.pk])
        if not cursor.fetchone()[0]:
            raise PermissionDenied


@transaction.atomic
def report_at_cutoff(actor, cutoff_id, project_id=None):
    """Build a stable report without reusing general-ledger values as subledger data."""
    _lock_read_authorization(actor)
    company_id = AnalysisCutoff.objects.filter(pk=cutoff_id).values_list("company_id", flat=True).first()
    if company_id is None:
        raise Http404
    cutoff = cutoffs_for(actor, company_id, project_id).filter(pk=cutoff_id).first()
    if cutoff is None:
        raise Http404

    memberships = CutoffPosting.objects.filter(cutoff=cutoff)
    payable_memberships = CutoffPayable.objects.filter(cutoff=cutoff)
    if project_id is not None:
        memberships = memberships.filter(posting__journal__project_id=project_id)
        # The source posting scope is checked as well to prevent incorrect or
        # misattributed diagnostic records from exposing another project.
        payable_memberships = payable_memberships.filter(
            movement__project_id=project_id,
            movement__ledger_line__posting__journal__project_id=project_id,
        )

    activity_totals = defaultdict(lambda: [ZERO, ZERO, ZERO, ZERO])
    ledger_totals = defaultdict(lambda: [ZERO, ZERO, ZERO])
    subledger_totals = defaultdict(lambda: [ZERO, ZERO, ZERO])

    ledger_rows = LedgerLine.objects.filter(posting_id__in=memberships.values("posting_id")).values_list(
        "account_id", "source_line__account_code", "currency", "side", "amount",
        "source_line__vendor_id", "source_line__payable_reference", "posting__entry_date",
        "posting__journal__project_id",
    )
    for account, code, currency, side, amount, supplier, reference, entry_date, project in ledger_rows.iterator():
        credit = side == LedgerLine.Side.CREDIT
        before_start = entry_date < cutoff.starts_on
        activity_totals[(account, code, currency)][(0 if before_start else 2) + int(credit)] += amount
        if supplier is not None:
            _record_supplier(
                ledger_totals, (account, currency, project, supplier, reference), amount if credit else -amount, before_start,
            )

    movement_rows = SupplierMovement.objects.filter(
        pk__in=payable_memberships.values("movement_id")
    ).values_list(
        "account_id", "currency", "supplier_id", "payable_reference", "signed_amount",
        "ledger_line__posting__entry_date", "project_id",
    )
    for account, currency, supplier, reference, amount, entry_date, project in movement_rows.iterator():
        _record_supplier(
            subledger_totals, (account, currency, project, supplier, reference), amount, entry_date < cutoff.starts_on,
        )

    activity = tuple(
        TrialBalanceRow(*key, *activity_totals[key])
        for key in sorted(activity_totals, key=lambda key: (key[1], key[2], key[0]))
    )
    reconciliation = tuple(
        SupplierReconciliationRow(
            *key, SupplierTotals(*ledger_totals[key]), SupplierTotals(*subledger_totals[key]),
        )
        for key in sorted(ledger_totals.keys() | subledger_totals.keys(), key=lambda key: tuple(map(str, key)))
    )
    return CutoffReport(
        cutoff=cutoff, project_id=project_id, posting_count=memberships.count(),
        trial_balance=activity if project_id is None else (), activity=activity, reconciliation=reconciliation,
    )
