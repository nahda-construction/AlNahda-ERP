"""Loopback synthetic owner entitlement screen."""
import os

from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c07_01.settings":
    raise RuntimeError("Disposable RIGHTS settings required")

application = get_wsgi_application()

from django.contrib.auth import authenticate, login, logout, user_logged_in
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST
from uuid import uuid4
from .service import Denied, freeze, snapshot
from .domain import Conflict, check_limit, require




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
        return HttpResponseRedirect("/DEMO-A/")
    return render(request, "page.html", {"signin": True})


@never_cache
@require_POST
def leave(request):
    logout(request)
    return HttpResponseRedirect("/login/")




@never_cache
@require_http_methods(["GET","POST"])
def serve(request,project):
    if not request.user.is_authenticated:
        return HttpResponse(status=403)
    actor = request.user.username
    connection.ensure_connection()
    db = connection.connection
    try:
        with db.transaction():
            if request.method=="POST":
                require(not request.FILES and all(len(v)==1 for _,v in request.POST.lists()))
                form = request.POST.dict()
                form.pop("csrfmiddlewaretoken",None)
                receipt = freeze(db,project,actor,form)
                response = HttpResponseRedirect(request.path)
                response["X-Receipt"] = receipt
                return response
            state = snapshot(db,project,actor)
            if request.GET:
                require(set(request.GET)=={"source","amount"})
                check_limit(state["rows"][request.GET["source"]],request.GET["amount"])
                state["checked"] = True
            state["key"] = str(uuid4())
            return render(request,"page.html",state)
    except Denied:
        return HttpResponse("غير مخوّل",status=403)
    except (Conflict,ValueError,KeyError,TypeError) as error:
        return HttpResponse(str(error) if isinstance(error,Conflict) else "دليل غير صالح",status=409)


urlpatterns = [path("login/",enter),path("logout/",leave),path("<slug:project>/",serve)]
