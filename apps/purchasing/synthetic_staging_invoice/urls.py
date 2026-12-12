from django.urls import path

from . import views

urlpatterns = [
    path("<uuid:invoice>/", views.document, name="ci-document"),
    path("<uuid:invoice>/original/<uuid:asset>/<str:digest>/", views.original, name="ci-original"),
]
