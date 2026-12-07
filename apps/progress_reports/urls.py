from django.urls import path

from . import views

app_name = "progress_reports"

urlpatterns = [
    path("",views.my_drafts,name="my_drafts"),
    path("new/",views.create,name="create"),
    path("publication-record/",views.publication_inbox,name="publication_inbox"),
    path("publication-record/<uuid:draft_id>/",views.publication_detail,name="publication_detail"),
    path("publication-record/<uuid:draft_id>/owner-projection/",views.release_owner_projection,name="release_owner_projection"),
    path("publication-record/<uuid:draft_id>/owner-replacement/",views.release_owner_replacement,name="release_owner_replacement"),
    path("owner-release/",views.owner_withdrawal_inbox,name="owner_withdrawal_inbox"),
    path("owner-release/<uuid:projection_id>/withdraw/",views.withdraw_owner_projection,name="withdraw_owner_projection"),
    path("publication-record/<uuid:draft_id>/register/",views.register_publication,name="register_publication"),
    path("approval/",views.approval_inbox,name="approval_inbox"),
    path("approval/<uuid:draft_id>/",views.approval_detail,name="approval_detail"),
    path("approval/<uuid:draft_id>/approve/",views.record_internal_approval,name="record_internal_approval"),
    path("review/",views.review_inbox,name="review_inbox"),
    path("review/<uuid:draft_id>/",views.review_detail,name="review_detail"),
    path("review/<uuid:draft_id>/complete-technical/",views.complete_technical_review,name="complete_technical"),
    path("review/<uuid:draft_id>/request-changes/",views.advance,{"reviewer":True},name="request_changes"),
    path("<uuid:draft_id>/replacement/",views.replacement,name="replacement"),
    path("<uuid:draft_id>/submit/",views.advance,name="submit"),
    path("<uuid:draft_id>/",views.detail,name="detail"),
]
