# The owner interface is introduced separately after its access gate.
urlpatterns = []


from django.conf import settings
from django.urls import include, path


if getattr(settings,"ERP_STAGING_PROGRESS_OWNER_PROJECTION",False):
    urlpatterns += [path("reports/",include("apps.progress_reports.owner_urls"))]
