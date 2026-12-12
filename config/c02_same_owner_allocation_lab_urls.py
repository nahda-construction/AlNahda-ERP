from django.contrib.auth.views import LoginView
from django.urls import path

from apps.inventory.synthetic_same_owner_allocation import views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

root = "employees/projects/"
prefix = root + "<uuid:project_id>/stock-allocations/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="a07-login"),
    path(root, views.projects, name="a07-projects"),
    path(prefix, views.projects, name="a07-list"),
    path(prefix + "new/", views.send, name="a07-new"),
    path(prefix + "<uuid:document_id>/", views.detail, name="a07-detail"),
]
