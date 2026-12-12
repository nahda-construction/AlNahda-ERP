from django.urls import path

from apps.purchasing.synthetic_multiline_invoice_review import views
from .urls import urlpatterns as ordinary

prefix = "employees/projects/<uuid:project_id>/service-review/<uuid:invoice>/"
urlpatterns = [
    *ordinary,
    path(prefix, views.document, name="ml-document"),
    path(prefix + "file/<str:slot>/<str:ticket>/", views.attachment, name="ml-file"),
]
