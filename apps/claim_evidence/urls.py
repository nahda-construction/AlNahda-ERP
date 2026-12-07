from django.urls import path

from . import views

app_name = "claim_evidence"
urlpatterns = [
    path("", views.index, name="index"),
    path("record/", views.record, name="record"),
    path("<uuid:evidence_id>/", views.detail, name="detail"),
]
