from django.urls import path
from . import views

app_name = "expense_evidence"
urlpatterns = [
    path("",views.index,name="index"),
    path("new/",views.create,name="create"),
    path("<uuid:voucher_id>/",views.detail,name="detail"),
    path("<uuid:voucher_id>/submit/",views.advance,name="submit"),
    path("<uuid:voucher_id>/approve/",views.advance,{"approve":True},name="approve"),
]
