"""Internal lab only. Both source and draft commands use the same protected page."""
from django.contrib.auth.views import LoginView
from django.urls import path

from apps.contracts.synthetic_technical_draft_writer import views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

root = "employees/projects/"
project = root + "<uuid:project>/technical-drafts/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="tw-login"),
    path(root, views.display, name="tw-menu"),
    path(project, views.display, name="tw-project"),
    path(project + "<uuid:draft>/", views.display, name="tw-draft"),
]
