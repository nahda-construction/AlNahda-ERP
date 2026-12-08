from django.conf import settings
from django.urls import path

from . import views

app_name = "accounting"

urlpatterns = [
    path("", views.register, name="register"),
    path("directory/", views.directory, name="directory"),
    path("cutoffs/", views.cutoffs, name="cutoffs"),
    path("cutoffs/<uuid:cutoff_id>/", views.cutoff_detail, name="cutoff_detail"),
    path("receipts/<uuid:receipt_id>/", views.receipt, name="receipt"),
    path("receipts/<uuid:receipt_id>/reverse/", views.reversal, name="reversal"),
    path("journals/new/", views.edit, name="new"),
    path("journals/<uuid:journal_id>/", views.detail, name="detail"),
    path("journals/<uuid:journal_id>/edit/", views.edit, name="edit"),
    path("journals/<uuid:journal_id>/action/", views.action, name="action"),
]

if getattr(settings, "ERP_ACCOUNTING_SOURCE_REVIEW", False):
    from .source_review import reviewed_sources

    urlpatterns += [
        path("approved-sources/", reviewed_sources, name="source_review_list"),
        path("approved-sources/<uuid:approval_id>/", reviewed_sources, name="source_review_detail"),
    ]
