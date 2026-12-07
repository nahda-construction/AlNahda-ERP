from django.contrib.auth.views import LoginView
from django.urls import path

from apps.contracts.technical_history import entry
from apps.test_transactions.forms import EmployeeAuthenticationForm
from config.urls import healthz

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("employees/login/", LoginView.as_view(template_name="test_transactions/login.html",
        authentication_form=EmployeeAuthenticationForm), name="synthetic_technical_history_login"),
    path("employees/contracts/technical-history/", entry, name="synthetic_technical_history"),
]
