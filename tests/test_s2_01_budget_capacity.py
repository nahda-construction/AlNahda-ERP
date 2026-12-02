import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter
from unittest import skipUnless
from uuid import UUID, uuid4

from django.db import connection, connections
from django.test import TransactionTestCase

from apps.budgets.models import BudgetLine, BudgetResource, BudgetUnit, CostElement
from apps.budgets.reads import budget_page, compare_budget_versions
from apps.projects.models import Party, WorkNode

from .test_s2_01_budget_acceptance import BudgetFixture


@skipUnless(os.environ.get("ERP_RUN_S2_01_CAPACITY_PROBE") == "1", "Explicit S2-01 capacity probe")
class BudgetCapacityProbe(BudgetFixture, TransactionTestCase):
    """Exercise maximum-size versions on synthetic data and report timings."""

    def setUp(self):
        # TransactionTestCase suites may flush migration-seeded catalogs.
        if not CostElement.objects.exists() and not BudgetUnit.objects.exists():
            seed = Path(__file__).resolve().parents[1] / "apps" / "budgets" / "sql" / "0002_seed.sql"
            with connection.cursor() as cursor:
                cursor.execute(seed.read_text(encoding="utf-8"))

    def material_lines(self):
        scope = self.node.parent
        nodes = WorkNode.objects.bulk_create([
            WorkNode(
                project=self.project, parent=scope, parent_type=WorkNode.NodeType.SCOPE,
                node_type=WorkNode.NodeType.ITEM, code=f"CAP-{i:04d}", name=f"Synthetic item {i}",
            )
            for i in range(1000)
        ])
        company = Party.objects.get(identity_kind=Party.Kind.COMPANY)
        contractor = self.other_project.owner_party
        lines = []
        for i, node in enumerate(nodes):
            component = f"SYN-MATERIAL-{i}"
            for cost, party, contribution in (
                ("MAT", company, "COMPANY_SEPARATE"),
                ("SUB", contractor, "CONTRACTOR_INCLUDED"),
            ):
                estimates = [
                    self.computed_estimate("1.0000", "2.0000", unit=self.ea,
                                           reference=f"{node.code}-{cost}-{position}")
                    for position in range(10)
                ]
                line = self.resource_line(estimates, cost=cost, node=node)
                resource = line["resources"][0]
                resource["id"] = str(uuid4())
                line["coverage"] = [{
                    "resource_id": resource["id"],
                    "component_key": component,
                    "share_key": cost,
                    "category": "MATERIAL",
                    "contribution": contribution,
                    "plan_ref": f"SYN-PLAN-{i}",
                    "material_key": component,
                    "unit_id": self.ea,
                    "required_quantity": "2.0000",
                    "quantity": "1.0000",
                    "dimensions": {
                        "supply": {"status": "KNOWN", "party_id": str(party.pk), "evidence_ref": f"SYN-{cost}-{i}"},
                        "ownership": {"status": "KNOWN", "party_id": str(party.pk),
                                      "evidence_ref": f"SYN-{cost}-{i}"},
                    },
                }]
                lines.append(line)
        return lines

    @staticmethod
    def timed(action):
        start = perf_counter()
        result = action()
        return result, (perf_counter() - start) * 1000

    def approve_with_timings(self, draft):
        submitted, submit_ms = self.timed(lambda: self.on_version("SUBMIT", draft))
        reviewed, review_ms = self.timed(lambda: self.on_version(
            "REVIEW", submitted, {"review_fingerprint": submitted["fingerprint"]}, actor=self.reviewer,
        ))
        approved, approval_ms = self.timed(lambda: self.approve({**reviewed, "fingerprint": submitted["fingerprint"]}))
        return approved, {
            "submit_ms": round(submit_ms, 2), "review_ms": round(review_ms, 2), "approval_ms": round(approval_ms, 2),
        }

    def test_maximum_catalog_and_preliminary_read_timings(self):
        self.setup_budget_fixture()
        lines = self.material_lines()
        draft = self.create_draft()
        first, initial_load = self.timed(lambda: self.on_version("EDIT", draft, {"lines": lines}))
        first, first_cycle = self.approve_with_timings(first)
        second, clone = self.timed(lambda: self.create_draft(clone=first))
        # The cloned fixture exercises maximum-size comparison. Replacing one line
        # takes the same bounded write path as an ordinary employee edit.
        line = BudgetLine.objects.filter(version_id=second["id"]).order_by("id").first()
        matching = next(candidate for candidate in lines if
                        candidate["work_node_id"] == str(line.work_node_id) and
                        candidate["cost_element_id"] == str(line.cost_element_id))
        replacement = deepcopy(matching)
        replacement["id"] = str(line.id)
        resource_id = str(uuid4())
        replacement["resources"][0]["id"] = resource_id
        replacement["coverage"][0]["resource_id"] = resource_id
        second, edit_ms = self.timed(lambda: self.on_version("EDIT", second, {"line": replacement}))
        second, second_cycle = self.approve_with_timings(second)

        for version in (first, second):
            self.assertEqual(BudgetLine.objects.filter(version_id=version["id"]).count(), 2000)
            self.assertEqual(BudgetResource.objects.filter(line__version_id=version["id"]).count(), 20000)
        cold_page, cold_page_ms = self.timed(lambda: budget_page(self.manager, self.project.pk))
        self.assertEqual(cold_page["totals"]["economic_budget_total"], Decimal("40000.00"))

        def sample(_):
            try:
                reads, comparisons = [], []
                for _ in range(10):
                    page, elapsed = self.timed(lambda: budget_page(self.manager, self.project.pk))
                    self.assertEqual(len(page["items"]), 50)
                    reads.append(elapsed)
                    result, elapsed = self.timed(lambda: compare_budget_versions(
                        self.manager, self.project.pk, UUID(str(first["id"])), UUID(str(second["id"])),
                    ))
                    self.assertEqual(result["totals"]["delta"]["economic_budget_total"], Decimal("0.00"))
                    comparisons.append(elapsed)
                return reads, comparisons
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(sample, range(4)))
        for label, samples in zip(("current_page", "comparison"), zip(*results, strict=True), strict=True):
            times = [elapsed for worker in samples for elapsed in worker]
            print(f"S2-01_CAPACITY_PREPARATORY {label} n={len(times)} "
                  f"p50_ms={median(times):.2f} p95_ms={quantiles(times, n=100, method='inclusive')[94]:.2f}")
        print(f"S2-01_CAPACITY_PREPARATORY initial_load_ms={initial_load:.2f} clone_ms={clone:.2f} "
              f"edit_ms={edit_ms:.2f} cold_page_ms={cold_page_ms:.2f} "
              f"first={first_cycle} second={second_cycle}")
