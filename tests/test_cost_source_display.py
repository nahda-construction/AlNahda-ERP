"""Source reuse stays inside authorized costing and does not create effects."""
from unittest.mock import patch
from uuid import uuid4

from django.test import Client, TransactionTestCase
from django.urls import reverse

from apps.access_control.models import ProjectAccess
from apps.costing import models, services
from tests import test_s2_cst_01_acceptance as existing


class CostSourceReviewDisplayTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]
    setUp = existing.CostSourceAcceptanceTests.setUp
    employee = existing.CostSourceAcceptanceTests.employee
    make_window = existing.CostSourceAcceptanceTests.make_window
    proof = existing.CostSourceAcceptanceTests.proof
    invoice = existing.CostSourceAcceptanceTests.invoice
    prepare = existing.CostSourceAcceptanceTests.prepare
    decide = existing.CostSourceAcceptanceTests.decide
    effect = existing.CostSourceAcceptanceTests.effect
    approved = existing.CostSourceAcceptanceTests.approved

    def detail(self, request):
        return reverse("costing:request", args=[self.project.pk, request.pk])

    def test_existing_proof_and_exact_invoice_previous_are_shown_without_mutation(self):
        source = self.approved("PROOF", self.proof(part="NATIVE-SOURCE-ONCE", net="300.00"))
        operator = Client()
        operator.force_login(self.operator)
        form_response = operator.get(reverse("costing:draft", args=[self.project.pk, self.scope.pk, "INVOICE"]))
        self.assertContains(form_response, "NATIVE-SOURCE-ONCE")
        self.assertContains(form_response, "صافي الإثبات: 300.00")
        self.assertEqual(form_response.context["form"]["net"].value(), None)
        first = self.prepare("INVOICE", self.invoice(source, "320.00"))
        manager = Client()
        manager.force_login(self.manager)
        rows_before = models.CostEffect.objects.count()
        response = manager.get(self.detail(first))
        self.assertContains(response, reverse("costing:request", args=[self.project.pk, source.request_id]))
        self.assertContains(response, "ACTUAL-PERFORMANCE")
        self.assertContains(response, "AGREED-PRICE")
        self.assertContains(response, "2026-11-20")
        self.assertContains(response, '<dd data-cost-source-difference><bdi>20.00</bdi></dd>', html=True)
        self.assertEqual(models.CostEffect.objects.count(), rows_before)
        self.assertEqual(models.CostRequest.objects.get(pk=first.pk).status, models.CostRequest.Status.SUBMITTED)
        prior = self.effect(self.decide(first))
        revision = self.prepare("INVOICE", self.invoice(
            source, "270.00", line="  INV-LINE-1  ", revision="2", previous_invoice_id=prior.pk,
        ))
        self.assertEqual(revision.payload["invoice_line_reference"], "INV-LINE-1")
        response = manager.get(self.detail(revision))
        self.assertContains(response, reverse("costing:request", args=[self.project.pk, prior.request_id]))
        self.assertContains(response, '<dd data-cost-source-difference><bdi>-50.00</bdi></dd>', html=True)
        self.assertEqual(response.context["linked_cost_source"]["comparison"]["reference"], "320.00")
        self.assertEqual(response.context["linked_cost_source"]["unit"], "H")
        self.assertFalse(models.CostEffect.objects.filter(request=revision).exists())

    def test_cross_scope_source_and_unknown_previous_not_replaced(self):
        proof = self.approved("PROOF", self.proof(part="SEPARATE-SCOPE-DOCUMENT"))
        scope_b = services.create_scope(self.manager, self.project.pk, reference="OTHER-SCOPE",
                                        agreement_revision="B-FAKE", unit="M", cap="1")
        wrong_scope = self.prepare("INVOICE", self.invoice(proof, "30.00"), scope=scope_b)
        bad_previous = self.prepare("INVOICE", self.invoice(proof, "90.00", previous_invoice_id=uuid4()))
        manager = Client()
        manager.force_login(self.manager)
        r = manager.get(self.detail(wrong_scope))
        self.assertContains(r, "لا يوجد إثبات معتمد يمكن عرضه")
        self.assertNotContains(r, "SEPARATE-SCOPE-DOCUMENT")
        self.assertNotContains(r, "data-cost-source-difference")
        r = manager.get(self.detail(bad_previous))
        self.assertContains(r, "تعذّر عرض الفرق من المرجع المحفوظ")
        self.assertNotContains(r, "data-cost-source-difference")
        other_client = Client()
        other_client.force_login(self.employee("other-reviewer", ProjectAccess.Role.MANAGER, project=self.other_project))
        self.assertEqual(other_client.get(self.detail(bad_previous)).status_code, 404)
        self.assertEqual(models.CostEffect.objects.count(), 1)


    def test_prior_hint_with_same_proof_but_other_invoice_series_is_not_compared(self):
        proof = self.approved("PROOF", self.proof())
        prior = self.approved("INVOICE", self.invoice(proof, "320.00"))
        # Case is part of the canonical series; the costing approval also compares exact text.
        request = self.prepare("INVOICE", self.invoice(
            proof, "270.00", line="inv-line-1", revision="2", previous_invoice_id=prior.pk,
        ))
        manager = Client()
        manager.force_login(self.manager)
        response = manager.get(self.detail(request))
        self.assertContains(response, "تعذّر عرض الفرق من المرجع المحفوظ")
        self.assertNotContains(response, "data-cost-source-difference")
        self.assertNotContains(response, reverse("costing:request", args=[self.project.pk, prior.request_id]))
        self.assertFalse(models.CostEffect.objects.filter(request=request).exists())

    def test_self_referencing_prior_hint_is_not_compared(self):
        proof = self.approved("PROOF", self.proof())
        own = self.approved("INVOICE", self.invoice(proof, "320.00"))
        request = own.request
        request.payload = request.payload | {"previous_invoice_id": str(own.pk)}
        manager = Client()
        manager.force_login(self.manager)
        # Exercise the real view with a malformed in-memory record, without changing
        # immutable database history or relaxing the authoritative write path.
        with patch("apps.costing.views._request", return_value=request):
            response = manager.get(self.detail(request))
        self.assertContains(response, "تعذّر عرض الفرق من المرجع المحفوظ")
        self.assertNotContains(response, "data-cost-source-difference")
        self.assertNotContains(response, "إصدار الفاتورة السابق المشار إليه")
        request.refresh_from_db()
        self.assertIsNone(request.payload["previous_invoice_id"])
        self.assertEqual(models.CostEffect.objects.filter(request=request).count(), 1)
