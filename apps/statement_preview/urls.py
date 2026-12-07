from django.urls import path
from .views import show

app_name="statement_preview"
urlpatterns=[
    path("",show,name="index"),
    path("<str:statement_id>/",show,name="detail"),
]
