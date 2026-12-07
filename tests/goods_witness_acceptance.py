"""Opt-in acceptance of a saved witness in a disposable PostgreSQL 18 test schema."""

from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

from apps.access_control.policies import EMPLOYEE_GROUP
from apps.accounting import models as accounting
from apps.costing import models as costing
from apps.inventory import models as inventory
from apps.projects.models import Party, Project
from apps.purchasing import models as purchasing
from tests.goods_witness_entry import MAX_AGE_SECONDS, SALT, record_goods_witness
from tests.test_s2_purchasing_match_01 import PurchasingMatchTests


class GoodsWitnessTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]
    purchase = PurchasingMatchTests.purchase
    receipt = PurchasingMatchTests.receipt

    def test_scoped_goods_witness_replays_without_operational_effects(self):
        # Install the fixture guard before creating any admissions or roles.
        fixture = Path(__file__).with_name("fixtures") / "goods_witness.sql"
        with connection.cursor() as cursor:
            cursor.execute(fixture.read_text())
        role = f"goods_witness_{uuid4().hex}"
        password = uuid4().hex
        try:
            self._exercise_witness(role, password)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP SCHEMA goods_witness_test CASCADE")
                cursor.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))

    def _exercise_witness(self, role, password):
        self.project = Project.objects.get(code="DEMO-A")
        self.vendor = Party.objects.create(code="SYN-GOODS-SUP", name="Synthetic supplier", identity_kind="EXTERNAL")
        company = Party.objects.get(identity_kind="COMPANY")
        owner = self.project.owner_party
        actor = get_user_model().objects.create_user(username="synthetic-goods-witness-recorder")
        employee_group, _ = Group.objects.get_or_create(name=EMPLOYEE_GROUP)
        self.assertFalse(employee_group.permissions.exists())
        actor.groups.add(employee_group)
        source = self.receipt(self.purchase(kind="GOODS"), 40, rejected=10, received=55,
                              coverage="SYN-WITNESS-OWNER")
        other = self.receipt(self.purchase(kind="GOODS"), 15, rejected=5, coverage="SYN-WITNESS-COMPANY")
        material = inventory.Material.objects.create(
            code="SYN-ITEM", name="Synthetic goods", base_unit="EA", valuation_method="DEMO_METHOD",
        )
        warehouse = inventory.Warehouse.objects.create(code="SYN-WITNESS", name="Synthetic warehouse")
        owner_pool = inventory.ValuationPool.objects.create(
            scope_type="PROJECT_STOCK", project=self.project, owner=owner, material=material,
        )
        company_pool = inventory.ValuationPool.objects.create(
            scope_type="GENERAL_COMPANY", owner=company, material=material, general_owner_kind="COMPANY",
        )
        for pool in (owner_pool, company_pool):
            inventory.StockLocationBalance.objects.create(pool=pool, warehouse=warehouse)
        watched = (
            purchasing.PurchaseEvidence, purchasing.PurchaseLine, purchasing.ReceiptEvidence, purchasing.ReceiptLine,
            purchasing.SupplierInvoice, purchasing.SupplierInvoiceApproval, purchasing.MatchDecision, purchasing.MatchAllocation,
            inventory.ValuationPool, inventory.StockLocationBalance, inventory.StockMovement, inventory.StockIssue,
            costing.CostRequest, costing.CostEffect, costing.CostMovement, costing.CostReceipt,
            accounting.JournalDraft, accounting.LedgerPosting, accounting.LedgerLine, accounting.SupplierMovement,
            accounting.PostingReceipt, accounting.PostingDependency,
        )
        before = tuple(list(model.objects.order_by("pk").values()) for model in watched)

        admitted = {
            "company": str(company.pk), "project": str(self.project.pk), "line": str(source.pk),
            "pool": str(owner_pool.pk), "owner": str(owner.pk),
            "warehouse": str(warehouse.pk), "material": str(material.pk), "unit": source.unit,
        }
        params = connection.get_connection_params()
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT current_database(), oid::bigint, inet_server_port()
                FROM pg_database WHERE datname = current_database()
            """)
            database, oid, port = cursor.fetchone()
            permit = {
                "database": database, "oid": oid, "port": port, "role": role,
                "actor": actor.pk, "username": actor.username, "source": admitted,
            }
            token = signing.dumps(permit, salt=SALT)
            cursor.execute(
                "INSERT INTO goods_witness_test.admission(scope,token_digest,expires_at) VALUES (%s,%s,%s)",
                (Jsonb(permit), sha256(token.encode()).digest(),
                 timezone.now() + timedelta(seconds=MAX_AGE_SECONDS)),
            )
            name = sql.Identifier(role)
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                name, sql.Literal(password),
            ))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA goods_witness_test TO {}").format(name))
            cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION goods_witness_test.record(text,bigint,jsonb) TO {}")
                           .format(name))

        with psycopg.connect(**(params | {"user": role, "password": password}), autocommit=True) as runtime:
            self.assertEqual(runtime.execute("""
                SELECT has_table_privilege(current_user,'goods_witness_test.witness','INSERT,SELECT'),
                       has_table_privilege(current_user,'public.purchasing_receiptline','UPDATE,INSERT'),
                       has_table_privilege(current_user,'public.inventory_stocklocationbalance','UPDATE'),
                       has_table_privilege(current_user,'public.accounting_ledgerposting','INSERT'),
                       has_function_privilege(current_user,'public.purch_match_invoice(uuid,integer)','EXECUTE')
            """).fetchone(), (False,) * 5)
            saved = record_goods_witness(runtime, token=token, actor=actor, source=admitted)
            self.assertEqual(saved["evidence"], admitted | {
                "purchase_line": str(source.purchase_line_id), "receipt": str(source.receipt_id),
                "coverage_reference": "SYN-WITNESS-OWNER", "received": "55.0000", "accepted": "40.0000",
                "rejected": "10.0000", "remaining": "5.0000",
            })
            self.assertEqual(len(saved["fingerprint"]), 64)
            for conflict in (
                admitted | {"line": str(other.pk)},
                admitted | {"owner": str(company.pk), "pool": str(company_pool.pk)},
                admitted | {"line": str(other.pk), "owner": str(company.pk), "pool": str(company_pool.pk)},
            ):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    record_goods_witness(runtime, token=token, actor=actor, source=conflict)
            with self.assertRaises(PermissionDenied):
                record_goods_witness(runtime, token=token + "-invalid", actor=actor, source=admitted)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                runtime.execute("SELECT goods_witness_test.record(%s, %s, %s)",
                                (token, actor.pk + 1, Jsonb(admitted)))
            self.assertEqual(record_goods_witness(runtime, token=token, actor=actor, source=admitted), saved)

        with connection.cursor() as cursor:
            cursor.execute("SELECT id::text, source_line, fingerprint FROM goods_witness_test.witness")
            self.assertEqual(cursor.fetchall(), [(saved["id"], source.pk, saved["fingerprint"])])
        self.assertEqual(tuple(list(model.objects.order_by("pk").values()) for model in watched), before)
