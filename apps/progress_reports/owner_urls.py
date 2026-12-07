from django.urls import path

from . import owner_views

app_name = "synthetic_owner_reports"

urlpatterns = [
    path("",owner_views.reports,name="reports"),
    path("login/",owner_views.owner_login,name="login"),
    path("<uuid:projection_id>/",owner_views.report,name="detail"),
]
