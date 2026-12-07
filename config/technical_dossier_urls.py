from django.contrib.auth.views import LoginView
from django.urls import path

from apps.contracts.technical_dossier import entry
from apps.test_transactions.forms import EmployeeAuthenticationForm
from config.urls import healthz

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("employees/login/", LoginView.as_view(template_name="test_transactions/login.html",
        authentication_form=EmployeeAuthenticationForm), name="synthetic_technical_dossier_login"),
    path("employees/contracts/technical-dossier/", entry, name="synthetic_technical_dossier"),
]
