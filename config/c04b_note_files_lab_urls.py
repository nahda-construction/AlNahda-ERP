"""Scoped follow-up links and original note intake on separate hosts."""
from django.urls import include, path

from apps.progress_reports import c04b_note_files_lab_views as lab, owner_views, urls
from . import c04a_owner_two_origins_lab_urls as base


staff = [
    path("", lab.inbox, name="my_drafts"),
    path("publication-record/<uuid:draft_id>/", lab.publication, name="publication_detail"),
    path("publication-record/<uuid:draft_id>/follow/<uuid:note_id>/", lab.follow, name="follow"),
    *(route for route in base.staff if route.name not in {"my_drafts", "publication_detail"}),
]
urlpatterns = [
    *(route for route in base.urlpatterns if getattr(route, "namespace", None) != urls.app_name),
    path("employees/progress/", include((staff, urls.app_name))),
]

owner = [
    *(route for route in base.owner if route.name != "detail"),
    path("<uuid:projection_id>/", lab.report, name="detail"),
    path("<uuid:projection_id>/notes/<uuid:note_id>/files/<uuid:image_id>/", lab.download, name="note_file"),
    path("<uuid:projection_id>/note/", owner_views.record_note, name="note"),
]
owner_patterns = (path("reports/", include((owner, "synthetic_owner_reports"))),)
