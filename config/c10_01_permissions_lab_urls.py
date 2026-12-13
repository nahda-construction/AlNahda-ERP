"""The setup connection has no HTTP routes."""
from django.conf import settings
from django.contrib.auth.signals import user_logged_in
from django.contrib.auth.views import LoginView
from django.urls import path


urlpatterns = []
if settings.SETTINGS_MODULE == "config.c10_01_permissions_lab_settings" and not settings.C10_SETUP:
    from apps.access_control.synthetic_c10 import views
    from apps.test_transactions.forms import EmployeeAuthenticationForm

    # Preserve account row versions used to detect eligibility changes.
    user_logged_in.disconnect(dispatch_uid="update_last_login")
    urlpatterns = [
        path("employees/login/", LoginView.as_view(
            template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
        ), name="c10-login"),
        path("employees/projects/", views.home, name="c10-home"),
        path("employees/tasks/<str:task>/", views.draft, name="c10-draft"),
    ]
