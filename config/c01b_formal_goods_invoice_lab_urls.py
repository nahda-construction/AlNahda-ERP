from django.contrib.auth.views import LoginView
from django.urls import path

from apps.purchasing.synthetic_formal_goods_invoice import views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

menu = "employees/formal-goods-invoices/"
detail = menu + "<uuid:project>/<uuid:invoice>/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="gi-login"),
    path(menu, views.menu, name="gi-menu"),
    path(detail, views.document, name="gi-document"),
    path(detail + "file/<str:kind>/<str:digest>/", views.file, name="gi-file"),
]
