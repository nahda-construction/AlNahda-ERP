from django.conf import settings
from django.contrib.auth.views import LoginView
from django.urls import path

from apps.purchasing import invoice_workflow
from apps.test_transactions.forms import EmployeeAuthenticationForm
from config.urls import healthz

BASE = "employees/purchasing/invoice-workflow/"
urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("employees/login/", LoginView.as_view(template_name="test_transactions/login.html",
        authentication_form=EmployeeAuthenticationForm), name="invoice_entry_login"),
]

if getattr(settings, "ERP_SYNTHETIC_INVOICE_REVIEW_CYCLE", False):
    from apps.purchasing import invoice_review

    urlpatterns += [
        path(BASE, invoice_review.entry, name="invoice_workflow_entry"),
        path(BASE + "start/", invoice_review.landing, name="invoice_workflow_landing"),
        path(BASE + "review/", invoice_review.queue, name="invoice_workflow_queue"),
        path(BASE + "<uuid:invoice_id>/", invoice_review.detail, name="invoice_workflow_detail"),
    ]
else:
    urlpatterns += [
        path(BASE, invoice_workflow.entry, name="invoice_workflow_entry"),
        path(BASE + "start/", invoice_workflow.landing, name="invoice_workflow_landing"),
        path(BASE + "review/", invoice_workflow.queue, name="invoice_workflow_queue"),
        path(BASE + "<uuid:invoice_id>/post/", invoice_workflow.post, name="invoice_workflow_post"),
        path(BASE + "<uuid:invoice_id>/", invoice_workflow.detail, name="invoice_workflow_detail"),
    ]
