from django.urls import path

from . import views

app_name = "accounting"

urlpatterns = [
    path("", views.register, name="register"),
    path("directory/", views.directory, name="directory"),
    path("receipts/<uuid:receipt_id>/", views.receipt, name="receipt"),
    path("receipts/<uuid:receipt_id>/reverse/", views.reversal, name="reversal"),
    path("journals/new/", views.edit, name="new"),
    path("journals/<uuid:journal_id>/", views.detail, name="detail"),
    path("journals/<uuid:journal_id>/edit/", views.edit, name="edit"),
    path("journals/<uuid:journal_id>/action/", views.action, name="action"),
]
