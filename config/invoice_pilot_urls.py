"""The pilot is deliberately absent from the default and staging URL trees."""
from django.urls import path

from apps.purchasing.invoice_pilot import invoice_pilot
from config.urls import urlpatterns as internal_patterns

urlpatterns = [
    *internal_patterns,
    path("employees/purchasing/invoice-pilot/", invoice_pilot, name="invoice_pilot"),
]
