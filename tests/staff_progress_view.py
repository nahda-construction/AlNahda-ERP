"""Synthetic-only narrow staff draft lane. No owner/public or general table operations."""
from contextlib import contextmanager
import json

from django import forms
from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
import psycopg


class DraftForm(forms.Form):
    start_date=forms.DateField(label="بداية فترة التقرير",input_formats=["%Y-%m-%d"],widget=forms.DateInput(attrs={"type":"date"}))
    end_date=forms.DateField(label="نهاية فترة التقرير",input_formats=["%Y-%m-%d"],widget=forms.DateInput(attrs={"type":"date"}))
    title=forms.CharField(label="العنوان",max_length=120)
    note=forms.CharField(label="ملاحظة التقدم كنص عادي",max_length=2000,widget=forms.Textarea)

    def clean(self):
        fields=super().clean()
        first,last=fields.get("start_date"),fields.get("end_date")
        if first and last and first>last:
            self.add_error("end_date","نهاية فترة التقرير تسبق البداية.")
        return fields


def deny():
    answer=HttpResponse("غير متاح",status=404,content_type="text/plain; charset=utf-8")
    answer["Cache-Control"]="private, no-store"
    return answer


def internal(request):
    return request.get_host().split(":",1)[0]=="127.0.0.1" and request.META.get("REMOTE_ADDR")=="127.0.0.1"


@contextmanager
def runtime():
    configured=settings.STAFF_DRAFT_CONNECT
    with psycopg.connect(**configured) as db:
        actual=db.execute("""
            SELECT d.oid,current_database(),session_user,host(inet_server_addr()),inet_server_port(),
                   current_setting('server_version_num')::int
            FROM pg_database d WHERE d.datname=current_database()
        """).fetchone()
        if actual is None or actual[:5]!=(settings.STAFF_DRAFT_OID,configured["dbname"],configured["user"],
                                         "127.0.0.1",configured["port"]) or actual[5]//10000!=18:
            raise PermissionError
        yield db


@never_cache
def login(request):
    if not internal(request) or request.method not in {"GET","POST"}:
        return deny()
    if request.method=="POST":
        request.session.flush()
        with runtime() as db:
            row=db.execute("SELECT id,password FROM stage_synthetic.fixture_login(%s)",
                           (request.POST.get("username",""),)).fetchone()
        if row is None or not check_password(request.POST.get("password",""),row[1]):
            return deny()
        request.session["draft_actor"]=row[0]
        return HttpResponse("جلسة هندسية اصطناعية",content_type="text/plain; charset=utf-8")
    return render(request,"staff_progress_login.html")


@never_cache
def draft(request,project,item,draft_id=None):
    if not internal(request) or request.GET or request.method not in {"GET","POST"}:
        return deny()
    if draft_id is not None and request.method!="GET":
        return deny()
    actor=request.session.get("draft_actor")
    if type(actor) is not int:
        return deny()
    scope=(actor,project,item)
    try:
        with runtime() as db:
            data=json.loads(db.execute("SELECT stage_synthetic.fixture_read(%s,%s,%s,%s)::text",
                (*scope,draft_id)).fetchone()[0])
            if draft_id is not None:
                return render(request,"staff_progress_detail.html",{"draft":data})
            posted=request.method=="POST"
            form=DraftForm(request.POST if posted else None)
            if posted:
                if (request.content_type!="application/x-www-form-urlencoded" or request.FILES
                    or set(request.POST)-(set(form.fields)|{"csrfmiddlewaretoken"})
                    or any(len(values)!=1 for _,values in request.POST.lists())):
                    return deny()
                if form.is_valid():
                    values=form.cleaned_data
                    new_id=db.execute("SELECT stage_synthetic.fixture_create(%s,%s,%s,%s,%s,%s,%s)",
                        (*scope,values["start_date"],values["end_date"],values["title"],values["note"])).fetchone()[0]
                    return redirect("staff_progress_detail",project=project,item=item,draft_id=new_id)
            return render(request,"staff_progress_form.html",{"scope":data,"form":form},
                          status=400 if posted else 200)
    except PermissionError:
        return deny()
    except psycopg.Error as exc:
        if exc.sqlstate=="42501":
            return deny()
        raise
