from django.contrib.auth.views import LoginView
from django.urls import path

from apps.purchasing.synthetic_direct_goods_invoice import views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

menu = "employees/direct-goods/"
detail = menu + "<uuid:project>/<uuid:invoice>/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="dg-login"),
    path(menu, views.menu, name="dg-menu"),
    path(menu + "<uuid:project>/record/", views.writer, {"role": "buyer"}, name="dg-record"),
    path(menu + "<uuid:project>/inspect/", views.writer, {"role": "inspector"}, name="dg-inspect"),
    path(detail, views.document, name="dg-document"),
    path(detail + "file/<str:kind>/<str:digest>/", views.file, name="dg-file"),
]
