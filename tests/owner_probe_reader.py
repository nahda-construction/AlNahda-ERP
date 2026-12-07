"""No creation or publication endpoint: read synthetic snapshots through a read-only fixture handle."""
from contextlib import contextmanager
import sqlite3

from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache

LOGIN = "/synthetic-owner/login/"
LIST = "/synthetic-owner/reports/"


@contextmanager
def readonly():
    db = sqlite3.connect("file:" + settings.OWNER_PROBE_FIXTURE + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    try:
        # One consistent fixture snapshot in every report request. No writer handle exists.
        db.execute("BEGIN")
        yield db
    finally:
        db.close()


def denied():
    response = HttpResponse("غير متاح", status=404, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "private, no-store"
    return response


def loopback(request):
    return request.get_host().split(":",1)[0] == "127.0.0.1" and request.META.get("REMOTE_ADDR") == "127.0.0.1"


@never_cache
def login(request):
    if not loopback(request) or request.method not in {"GET","POST"}:
        return denied()
    if request.method == "POST":
        request.session.flush()
        with readonly() as db:
            actor = db.execute("SELECT id,password FROM account WHERE username=? AND enabled=1 AND kind='OWNER'",
                               (request.POST.get("username",""),)).fetchone()
        if actor and check_password(request.POST.get("password",""),actor["password"]):
            request.session["owner_probe_id"]=actor["id"]
            return redirect(LIST)
        return denied()
    return render(request,"owner_probe_login.html")


def allowed_project(db, actor):
    return list(db.execute("""
        SELECT g.project FROM project_grant g JOIN account a ON a.id=g.account
        WHERE a.id=? AND a.enabled=1 AND a.kind='OWNER' AND g.active=1
    """,(actor,)))


VISIBLE = """
    FROM published_snapshot s
    JOIN version_grant v ON v.snapshot=s.id AND v.account=?
    JOIN project_grant g ON g.project=s.project AND g.account=v.account AND g.active=1
    JOIN report r ON r.id=s.report AND r.project=s.project
    JOIN project p ON p.id=s.project
    WHERE s.state='PUBLISHED'
"""
PROJECTION = """SELECT s.id,s.version,s.description,s.published_at,r.title,p.title AS project_title,r.id AS report_id """
CURRENT = """ AND NOT EXISTS (SELECT 1 FROM published_snapshot newer
                      WHERE newer.previous=s.id AND newer.state='PUBLISHED') """


@never_cache
def reports(request, report_id=None, snapshot_id=None):
    if not loopback(request) or request.method != "GET" or request.GET:
        return denied()
    account=request.session.get("owner_probe_id")
    if not isinstance(account,int):
        return denied()
    with readonly() as db:
        if not allowed_project(db,account):
            return denied()
        if report_id is None:
            results=db.execute(PROJECTION+VISIBLE+CURRENT+" ORDER BY r.id",(account,)).fetchall()
            return render(request,"owner_probe_reports.html",{"reports":results})
        if snapshot_id is None:
            selected=db.execute(PROJECTION+VISIBLE+CURRENT+" AND r.id=?",(account,report_id)).fetchone()
        else:
            selected=db.execute(PROJECTION+VISIBLE+" AND s.id=? AND r.id=?",
                                (account,snapshot_id,report_id)).fetchone()
        if selected is None:
            return denied()
        versions=db.execute("SELECT s.id,s.version "+VISIBLE+" AND r.id=? ORDER BY s.version DESC",
                            (account,report_id)).fetchall()
    return render(request,"owner_probe_report.html",{"report":selected,"versions":versions})
