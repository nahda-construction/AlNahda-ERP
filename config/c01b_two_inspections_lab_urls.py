from django.contrib.auth.views import LoginView
from django.urls import path

from apps.purchasing.synthetic_two_inspections import views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

menu = "employees/two-inspections/"
detail = menu + "<uuid:project>/<uuid:invoice>/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="ti-login"),
    path(menu, views.menu, name="ti-menu"),
    path(menu + "<uuid:project>/inspect/", views.inspect, name="ti-inspect"),
    path(detail, views.document, name="ti-document"),
    path(detail + "file/<str:kind>/<str:digest>/", views.file, name="ti-file"),
]
