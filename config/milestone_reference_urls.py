from django.contrib.auth.views import LoginView
from django.urls import path

from apps.contracts.milestone_reference import entry
from apps.test_transactions.forms import EmployeeAuthenticationForm
from config.urls import healthz

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("employees/login/", LoginView.as_view(template_name="test_transactions/login.html",
        authentication_form=EmployeeAuthenticationForm), name="synthetic_milestone_reference_login"),
    path("employees/contracts/milestone-reference/", entry, name="synthetic_milestone_reference"),
]
