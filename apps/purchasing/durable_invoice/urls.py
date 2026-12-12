from django.urls import path

from . import source_views, views

urlpatterns = [
    path("source/", source_views.document, name="dur-source"),
    path("source/<uuid:version>/<str:digest>/", source_views.original, name="dur-source-pdf"),
    path("invoice/<uuid:invoice>/", views.document, name="dur-draft"),
    path("invoice/", views.document, name="dur-invoice"),
    path("invoice/<uuid:version>/<str:digest>/", views.original, name="dur-invoice-pdf"),
    path("invoice/<uuid:event>/<uuid:version>/<str:digest>/", views.proof, name="dur-proof"),
]
