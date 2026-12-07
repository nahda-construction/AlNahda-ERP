from django.contrib.auth.views import LoginView
from django.urls import path

from apps.purchasing.direct_purchase_proof import entry
from apps.test_transactions.forms import EmployeeAuthenticationForm
from config.urls import healthz

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("employees/login/", LoginView.as_view(template_name="test_transactions/login.html",
        authentication_form=EmployeeAuthenticationForm), name="synthetic_direct_purchase_proof_login"),
    path("employees/purchasing/direct-purchase-proof/", entry, name="synthetic_direct_purchase_proof"),
]
