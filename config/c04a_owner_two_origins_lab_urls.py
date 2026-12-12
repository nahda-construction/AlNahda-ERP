"""Keep the existing progress journey. Only the original text release changes."""
from django.urls import include, path
from django.views.generic import RedirectView

from apps.progress_reports import c04a_lab_views as lab, owner_views, urls
from apps.test_transactions import urls as employees
from .urls import healthz


staff = [
    path("publication-record/<uuid:draft_id>/owner-projection/", lab.release, name="release_owner_projection"),
    *(route for route in urls.urlpatterns if route.name != "release_owner_projection"),
]
urlpatterns = [
    path("healthz/", healthz),
    path("employees/", include(([route for route in employees.urlpatterns
                                 if route.name in {"login", "logout"}] + [
        path("projects/", RedirectView.as_view(pattern_name="progress_reports:my_drafts"), name="projects"),
    ], employees.app_name))),
    path("employees/progress/", include((staff, urls.app_name))),
]

# No comments, downloads, history, or other owner operations in this mode.
owner = [
    path("", owner_views.reports, name="reports"),
    path("login/", owner_views.owner_login, name="login"),
    path("logout/", owner_views.owner_logout, name="logout"),
    path("<uuid:projection_id>/", lab.receipt, name="detail"),
]
owner_patterns = (path("reports/", include((owner, "synthetic_owner_reports"))),)
