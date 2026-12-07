"""This route set deliberately replaces, never edits, the deployed URLConfs."""
from django.urls import path

from tests import owner_probe_reader as reader

urlpatterns = [
    path("synthetic-owner/login/", reader.login, name="owner_probe_login"),
    path("synthetic-owner/reports/", reader.reports, name="owner_probe_reports"),
    path("synthetic-owner/reports/<slug:report_id>/", reader.reports, name="owner_probe_report"),
    path("synthetic-owner/reports/<slug:report_id>/versions/<slug:snapshot_id>/", reader.reports, name="owner_probe_version"),
]
