from django.contrib.auth.views import LoginView
from django.urls import path

from apps.inventory import c02_specific_allocation_lab_views as views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

root = "employees/projects/"
prefix = root + "<uuid:project_id>/specific-allocations/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="sp-login"),
    path(root, views.projects, name="sp-projects"),
    path(prefix, views.projects, name="sp-list"),
    path(prefix + "new/", views.send, name="sp-new"),
    path(prefix + "<uuid:document_id>/", views.detail, name="sp-detail"),
]
