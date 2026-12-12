from django.contrib.auth.views import LoginView
from django.urls import path

from apps.inventory import c02_transit_lab_views as views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="tr-login"),
    path("employees/projects/", views.projects, name="tr-projects"),
    path("employees/projects/<uuid:project_id>/stock-transit/", views.transfer, name="tr-transfer"),
]
