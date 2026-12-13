"""Loopback-only UI. The form never supplies prices, dates, rights or balances."""
import os

import psycopg
from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c02_08.settings":
    raise RuntimeError("C02-08 disposable settings required")

application = get_wsgi_application()

from django.contrib.auth import authenticate, login, logout, user_logged_in
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .service import Conflict, snapshot

user_logged_in.disconnect(dispatch_uid="update_last_login")


@never_cache
@require_http_methods(["GET", "POST"])
def enter(request):
    if request.method == "POST":
        user = authenticate(request, username=request.POST.get("username", ""),
                            password=request.POST.get("password", ""))
        if user is None:
            return HttpResponse("تعذر الدخول", status=403)
        login(request, user)
        return HttpResponseRedirect("/")
    return render(request, "page.html", {"signin": True})


@never_cache
@require_POST
def leave(request):
    logout(request)
    return HttpResponseRedirect("/login/")


@never_cache
@require_GET
def index(request):
    if not request.user.is_authenticated:
        return HttpResponseRedirect("/login/")
    with connection.cursor() as cur:
        cur.execute("""SELECT code,source->>'evidence' FROM inv_access JOIN inv_case USING(code)
                       WHERE actor=%s AND enabled AND actor<>maker ORDER BY code""",
                    [request.user.username])
        cases = cur.fetchall()
    return render(request, "page.html", {"cases": cases, "actor": request.user.username})


@never_cache
@require_http_methods(["GET", "POST"])
def detail(request, code):
    if not request.user.is_authenticated:
        return HttpResponse("يلزم الدخول", status=403)
    actor = request.user.username
    connection.ensure_connection()
    db = connection.connection
    try:
        with db.transaction():
            post = request.method == "POST"
            if post and (set(request.POST) != {"token", "fingerprint", "csrfmiddlewaretoken"}
                         or any(len(request.POST.getlist(k)) != 1 for k in request.POST)):
                raise Conflict
            context = snapshot(db, actor, code, request.POST if post else None)
    except psycopg.errors.InsufficientPrivilege:
        return HttpResponse("الإذن غير متاح لهذا النطاق", status=403)
    except (Conflict, psycopg.errors.UniqueViolation):
        return HttpResponse("تعارض في الطلب أو تغيرت بيانات المصدر أو الفترة. أعد فتح الشاهد.", status=409)
    if post:
        return HttpResponseRedirect(request.path)
    context["actor"] = actor
    return render(request, "page.html", context)


urlpatterns = [path("", index), path("login/", enter), path("logout/", leave),
               path("case/<slug:code>/", detail)]
