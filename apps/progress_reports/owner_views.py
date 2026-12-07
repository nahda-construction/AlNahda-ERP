"""Synthetic loopback Staging only; the SQL read contract returns positive fields."""
from functools import wraps
import json
import os
import re
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib.auth import login,logout
from django.contrib.auth.forms import AuthenticationForm
from django.db import DatabaseError
from django.http import Http404,HttpResponse,HttpResponseNotFound
from django.shortcuts import redirect,render
from django.template.loader import render_to_string
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET,require_POST,require_safe,require_http_methods

from apps.printing import client as print_client

from .owner_excel import CONTENT_TYPE as XLSX_CONTENT_TYPE, OwnerWorkbookUnavailable, build_owner_workbook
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
        "report":data,"attachments":_attachments(request,projection_id),"note_request_key":uuid4(),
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


@never_cache
@_owner_not_found
@require_GET
def report_pdf(request,projection_id):
    _gate(request)
    if not request.user.is_authenticated:
        return redirect("synthetic_owner_reports:login")
    data=_read(request,projection_id)
    try:
        # The ordinary app's printer (or any external service) cannot be used
        # by this localhost-only fixture, even if accidentally configured.
        if not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/render",os.environ.get("ERP_PRINT_URL","")):
            raise print_client.PdfUnavailable
        markup=render_to_string("progress_reports/owner_report_pdf.html",{
            "title":data["title"],"summary":data["summary"],
        })
        pdf=print_client.render_pdf(markup)
    except print_client.PdfBusy:
        return HttpResponse("الطباعة مشغولة. أعد المحاولة بعد 5 ثوانٍ.",status=429,
                            content_type="text/plain; charset=utf-8",headers={"Retry-After":"5"})
    except print_client.PdfUnavailable:
        return HttpResponse("تعذّرت الطباعة مؤقتًا. أعد المحاولة لاحقًا.",status=503,
                            content_type="text/plain; charset=utf-8")
    # A grant can change while Chromium renders. Recheck under fresh DB reads,
    # reusing the exact UUID and positive projection, not the underlying draft.
    if _read(request,projection_id)!=data:
        raise Http404
    return HttpResponse(pdf,content_type="application/pdf",headers={
        "Content-Disposition":'attachment; filename="progress-report.pdf"',
        "X-Content-Type-Options":"nosniff",
    })



@never_cache
@_owner_not_found
@require_GET
def report_xlsx(request,projection_id):
    _gate(request)
    if not request.user.is_authenticated:
        return redirect("synthetic_owner_reports:login")
    data=_read(request,projection_id)
    try:
        workbook=build_owner_workbook(title=data["title"],summary=data["summary"])
    except OwnerWorkbookUnavailable:
        return HttpResponse("تعذّر تجهيز التقرير مؤقتًا. أعد المحاولة لاحقًا.",status=503,
                            content_type="text/plain; charset=utf-8")
    if _read(request,projection_id)!=data:
        raise Http404
    return HttpResponse(workbook,content_type=XLSX_CONTENT_TYPE,headers={
        "Content-Disposition":'attachment; filename="progress-report.xlsx"',
        "X-Content-Type-Options":"nosniff",
    })


class OwnerNoteForm(forms.Form):
    request_key = forms.UUIDField()
    note = forms.CharField(max_length=800)


@never_cache
@_owner_not_found
@require_POST
@csrf_protect
def record_note(request, projection_id):
    _gate(request)
    if not request.user.is_authenticated:
        raise Http404
    # Return the same generic denial on inaccessible objects regardless of form validity.
    _read(request, projection_id)
    form = OwnerNoteForm(request.POST)
    invalid = HttpResponse("لم تُسجّل الملاحظة. راجع النص وأعد فتح التقرير.", status=400,
                           content_type="text/plain; charset=utf-8")
    if (request.FILES or set(request.POST)-{"csrfmiddlewaretoken", "request_key", "note"}
            or any(len(request.POST.getlist(name)) != 1 for name in ("request_key", "note"))
            or not form.is_valid()):
        return invalid
    try:
        data = json.loads(_sql("SELECT public.progress_record_owner_note(%s,%s,%s,%s)::text", (
            request.user.pk, projection_id, form.cleaned_data["request_key"], form.cleaned_data["note"],
        )))
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) == "22023":
            return invalid
        raise
    return render(request, "progress_reports/owner_note_receipt.html", {"receipt": data})
