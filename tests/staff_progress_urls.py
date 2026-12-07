from django.urls import path

from tests import staff_progress_view as views

urlpatterns=[
    path("synthetic-staff/login/",views.login,name="staff_progress_login"),
    path("synthetic-staff/projects/<uuid:project>/items/<uuid:item>/progress/",views.draft,
         name="staff_progress_create"),
    path("synthetic-staff/projects/<uuid:project>/items/<uuid:item>/progress/<uuid:draft_id>/",views.draft,
         name="staff_progress_detail"),
]
