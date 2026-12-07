"""Synthetic loopback Staging only; the SQL read contract returns positive fields."""
from functools import wraps
import json

from django.conf import settings
from django.contrib.auth import login,logout
from django.contrib.auth.forms import AuthenticationForm
from django.http import Http404,HttpResponse,HttpResponseNotFound
from django.shortcuts import redirect,render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET,require_POST,require_safe,require_http_methods

from .views import _sql


def _owner_not_found(view):
    """Keep synthetic owner denials generic, inside the per-view no-store wrapper."""
    @wraps(view)
    def wrapped(*args,**kwargs):
        try:
            return view(*args,**kwargs)
        except Http404:
            return HttpResponseNotFound("هذا المحتوى غير متاح.",content_type="text/plain; charset=utf-8")
    return wrapped


def _gate(request):
    if (not getattr(settings,"ERP_STAGING_PROGRESS_OWNER_PROJECTION",False)
        or request.get_host().split(":",1)[0]!="owner-progress.localhost" or not request.is_secure()
        or request.META.get("REMOTE_ADDR")!="127.0.0.1" or request.GET):
        raise Http404


def _read(request,projection_id=None):
    return json.loads(_sql("SELECT public.progress_owner_read(%s,%s)::text",(request.user.pk,projection_id)))


@never_cache
@_owner_not_found
@require_http_methods(["GET","POST"])
def owner_login(request):
    _gate(request)
    form=AuthenticationForm(request,data=request.POST if request.method=="POST" else None)
    if request.method=="POST" and form.is_valid():
        try:
            _sql("SELECT public.progress_owner_read(%s,NULL::uuid)::text",(form.get_user().pk,))
        except Http404:
            form.add_error(None,"لا يتوفر دخول لهذا الحساب.")
        else:
            login(request,form.get_user())
            return redirect("synthetic_owner_reports:reports")
    return render(request,"progress_reports/owner_login.html",{"form":form})


@never_cache
@_owner_not_found
@require_safe
def reports(request):
    _gate(request)
    if not request.user.is_authenticated:
        return redirect("synthetic_owner_reports:login")
    return render(request,"progress_reports/owner_list.html",{"reports":_read(request)})


@never_cache
@_owner_not_found
@require_safe
def report(request,projection_id):
    _gate(request)
    if not request.user.is_authenticated:
        return redirect("synthetic_owner_reports:login")
    data=_read(request,projection_id)
    return render(request,"progress_reports/owner_detail.html",{
        "report":data,"attachments":_attachments(request,projection_id),
    })


def _attachments(request,projection_id):
    return json.loads(_sql("SELECT public.progress_owner_attachment_list(%s,%s)::text",(request.user.pk,projection_id)))


@never_cache
@_owner_not_found
@require_GET
def download(request,projection_id,image_id):
    _gate(request)
    if not request.user.is_authenticated:
        return redirect("synthetic_owner_reports:login")
    payload=_sql("SELECT public.progress_owner_attachment_bytes(%s,%s,%s)",(request.user.pk,projection_id,image_id))
    response=HttpResponse(payload,content_type="image/png")
    response["Content-Disposition"]='attachment; filename="synthetic-progress.png"'
    response["X-Content-Type-Options"]="nosniff"
    return response


@never_cache
@_owner_not_found
@require_POST
def owner_logout(request):
    _gate(request)
    if request.POST or request.FILES:
        if set(request.POST)!={"csrfmiddlewaretoken"} or request.FILES:
            raise Http404
    logout(request)
    return redirect("synthetic_owner_reports:login")
