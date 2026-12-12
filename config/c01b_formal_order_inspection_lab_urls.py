from django.contrib.auth.views import LoginView
from django.urls import path

from apps.purchasing.synthetic_formal_order_inspection import views
from apps.test_transactions.forms import EmployeeAuthenticationForm
from .urls import healthz

root = "employees/formal-orders/"
project = root + "<uuid:project>/"
urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="fo-login"),
    path(root, views.workspace, name="fo-menu"),
    path(project, views.workspace, name="fo-project"),
    path(project + "submit/", views.submit, name="fo-submit"),
    path(project + "decision/", views.decision, name="fo-decision"),
    path(project + "inspect/", views.inspect, name="fo-inspect"),
]
