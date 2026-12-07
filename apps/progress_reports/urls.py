from django.urls import path

from . import views

app_name = "progress_reports"

urlpatterns = [
    path("",views.my_drafts,name="my_drafts"),
    path("new/",views.create,name="create"),
    path("<uuid:draft_id>/",views.detail,name="detail"),
]
