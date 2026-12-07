from django.urls import path

from . import owner_views

app_name = "synthetic_owner_reports"

urlpatterns = [
    path("",owner_views.reports,name="reports"),
    path("login/",owner_views.owner_login,name="login"),
    path("logout/",owner_views.owner_logout,name="logout"),
    path("<uuid:projection_id>/xlsx/",owner_views.report_xlsx,name="xlsx"),
    path("<uuid:projection_id>/pdf/",owner_views.report_pdf,name="pdf"),
    path("<uuid:projection_id>/images/<uuid:image_id>/",owner_views.download,name="download"),
    path("<uuid:projection_id>/note/",owner_views.record_note,name="note"),
    path("<uuid:projection_id>/",owner_views.report,name="detail"),
]
