from django.contrib.auth.views import LoginView
from django.urls import path

from apps.purchasing import invoice_entry
from apps.test_transactions.forms import EmployeeAuthenticationForm
from config.urls import healthz

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("employees/login/", LoginView.as_view(template_name="test_transactions/login.html",
        authentication_form=EmployeeAuthenticationForm), name="invoice_entry_login"),
    path("employees/purchasing/invoice-entry/start/", invoice_entry.landing, name="invoice_entry_landing"),
    path("employees/purchasing/invoice-entry/", invoice_entry.entry, name="invoice_entry"),
    path("employees/purchasing/invoice-entry/review/", invoice_entry.review_queue, name="invoice_entry_queue"),
    path("employees/purchasing/invoice-entry/<uuid:invoice_id>/", invoice_entry.detail, name="invoice_entry_detail"),
]
