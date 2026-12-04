from django.urls import path

from . import views

app_name = "costing"

urlpatterns = [
    path("", views.projects, name="projects"),
    path("<uuid:project_id>/", views.register, name="register"),
    path("<uuid:project_id>/scopes/new/", views.scope_create, name="scope_create"),
    path("<uuid:project_id>/scopes/<uuid:scope_id>/", views.scope_detail, name="scope_detail"),
    path("<uuid:project_id>/scopes/<uuid:scope_id>/requests/<str:kind>/new/", views.draft, name="draft"),
    path("<uuid:project_id>/requests/<uuid:request_id>/", views.request_detail, name="request"),
    path("<uuid:project_id>/requests/<uuid:request_id>/edit/", views.draft, name="draft_edit"),
    path("<uuid:project_id>/requests/<uuid:request_id>/action/", views.action, name="action"),
]
