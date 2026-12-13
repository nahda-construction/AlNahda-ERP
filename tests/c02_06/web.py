"""Loopback synthetic RETURNS screen."""
import os

from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c02_06.settings":
    raise RuntimeError("Disposable RETURNS settings required")

application = get_wsgi_application()

from django.contrib.auth import authenticate, login, logout, user_logged_in
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST


from .service import Conflict, Denied, act, snapshot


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
        return HttpResponseRedirect({"outsider": "/Q/WORK/", "second": "/P/OTHER/", "remote": "/P/REMOTE/"}.get(user.username, "/P/WORK/"))
    return render(request, "page.html", {"signin": True})


@never_cache
@require_POST
def leave(request):
    logout(request)
    return HttpResponseRedirect("/login/")


def submit(request, db, project, lot, actor):
    if any(len(d.getlist(k)) != 1 for d in (request.POST, request.FILES) for k in d):
        raise ValueError
    form = request.POST.dict()
    form.pop("csrfmiddlewaretoken", None)
    receipt = act(db, project, lot, actor, form)
    response = HttpResponseRedirect(request.path)
    response["X-Receipt"] = receipt
    return response


def serve(request, project, lot):
    if not request.user.is_authenticated:
        return HttpResponse("يلزم الدخول", status=403)
    actor = request.user.username
    if project not in ("P","Q"):
        return HttpResponse("خارج نطاق المشروع", status=403)
    connection.ensure_connection()
    db = connection.connection
    try:
        with db.transaction():
            if request.method == "POST":
                return submit(request, db, project, lot, actor)
            state = snapshot(db, project, lot, actor)
            return render(request, "page.html", state)
    except Denied:
        return HttpResponse("لا حق في الإجراء", status=403)
    except Conflict as error:
        return HttpResponse(str(error), status=409, content_type="text/plain; charset=utf-8")
    except (KeyError, ValueError):
        return HttpResponse("البيانات غير صالحة", status=400)


base = "<slug:project>/<slug:lot>/"
urlpatterns = [
    path("login/", enter), path("logout/", leave),
    path(base, never_cache(require_http_methods(["GET", "POST"])(serve))),
]
