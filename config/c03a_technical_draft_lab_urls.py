from django.contrib.auth.views import LoginView
from django.urls import path

from apps.contracts.synthetic_technical_draft_handoff import views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

root = "employees/technical-drafts/"
project = root + "<uuid:project>/"
draft = project + "<uuid:draft>/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="td-login"),
    path(root, views.display, name="td-menu"),
    path(project, views.display, name="td-project"),
    path(draft, views.display, name="td-draft"),
    path(draft + "source/<uuid:measurement>/<int:check>/", views.display, name="td-source"),
]
