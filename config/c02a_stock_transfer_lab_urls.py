from django.contrib.auth.views import LoginView
from django.urls import path

from apps.inventory.synthetic_stock_transfer import views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

root = "employees/projects/"
prefix = root + "<uuid:project_id>/stock-transfers/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="st-login"),
    path(root, views.projects, name="st-projects"),
    path(prefix, views.projects, name="st-list"),
    path(prefix + "new/", views.send, name="st-new"),
    path(prefix + "<uuid:document_id>/", views.detail, name="st-detail"),
]
