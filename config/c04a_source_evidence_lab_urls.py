from django.urls import include, path

from apps.progress_reports import c04a_source_evidence_lab_views as lab, urls
from . import c04a_owner_two_origins_lab_urls as base

staff = [
    path("new/", lab.save, name="create"),
    path("<uuid:draft_id>/replacement/", lab.save, name="replacement"),
    *(r for r in base.staff if r.name not in {"create", "replacement"}),
]
urlpatterns = [
    *(r for r in base.urlpatterns if getattr(r, "namespace", None) != urls.app_name),
    path("employees/progress/", include((staff, urls.app_name))),
]
