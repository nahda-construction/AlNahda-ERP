from django.contrib.auth.views import LoginView
from django.urls import path

from apps.purchasing.synthetic_preinvoice_goods_receipt import views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

root = "employees/preinvoice-goods/"
line = root + "<uuid:project>/<uuid:line>/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="gr-login"),
    path(root, views.menu, name="gr-menu"),
    path(root + "<uuid:project>/", views.menu, name="gr-project"),
    path(line, views.detail, name="gr-line"),
    path(line + "direct/<str:digest>/", views.pdf, name="gr-direct"),
    path(line + "receipt/<uuid:receipt>/<int:version>/<str:digest>/", views.pdf, name="gr-file"),
]
