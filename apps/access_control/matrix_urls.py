from django.urls import path

from . import matrix_views

app_name = "permission_matrix"

urlpatterns = [
    path("", matrix_views.matrix, name="index"),
]
