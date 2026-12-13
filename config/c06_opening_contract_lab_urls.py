from django.contrib.auth.views import LoginView
from django.urls import path

from apps.accounting import c06_opening_contract_lab as lab
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="oc-login"),
    path("employees/projects/", lab.home, name="oc-home"),
    path("employees/openings/", lab.preview, name="oc-preview"),
    path("employees/openings/history/", lab.history, name="oc-history"),
]
