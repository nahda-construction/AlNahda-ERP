from django.core.exceptions import ImproperlyConfigured
from django.http import Http404
from django.urls import path

from apps.inventory.synthetic_stock_issue import views
from apps.inventory.synthetic_stock_issue.scope import commission, writer
from .urls import urlpatterns as ordinary

try:
    commission()
    with writer():
        pass
except Http404 as exc:
    raise ImproperlyConfigured("Wrong SU lab identity") from exc

prefix = "employees/projects/<uuid:project_id>/stock-issues/"
urlpatterns = [
    *ordinary,
    path(prefix, views.index, name="su-list"),
    path(prefix + "new/", views.create, name="su-new"),
    path(prefix + "<uuid:issue_id>/", views.detail, name="su-detail"),
]
