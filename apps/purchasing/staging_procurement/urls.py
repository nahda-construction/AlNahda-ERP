from django.urls import path

from . import views

urlpatterns = [
    path("<uuid:case>/", views.document, name="proc-request"),
    path("<uuid:case>/<uuid:event>/<str:digest>/", views.original, name="proc-pdf"),
]
