"""Loopback synthetic handover screen."""
import os

from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c09_03.settings":
    raise RuntimeError("Disposable HANDOVER settings required")

application = get_wsgi_application()

from django.contrib.auth import authenticate, login, logout, user_logged_in
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST


from .service import Conflict, Denied, act, snapshot, ACTIONS, REASON, lock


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
        return HttpResponseRedirect("/DEMO-B/")
    return render(request, "page.html", {"signin": True})


@never_cache
@require_POST
def leave(request):
    logout(request)
    return HttpResponseRedirect("/login/")


from .evidence import read_file, require


@never_cache
@require_http_methods(["GET","POST"])
def serve(request,project,code=None):
    if not request.user.is_authenticated:
        return HttpResponse(status=403)
    actor = request.user.username
    connection.ensure_connection()
    db = connection.connection
    try:
        with db.transaction():
            if code:
                role,annex,ready,_ = lock(db,project,actor)
                if (request.method!="GET" or role not in ("manager","engineer","verify")
                        or (code.startswith("B-") and not ready)):
                    raise Denied
                response = HttpResponse(read_file(db,annex,code),content_type="application/octet-stream")
                response["Content-Disposition"] = "attachment"
                return response
            if request.method=="POST":
                require(not request.FILES and all(len(v)==1 for _,v in request.POST.lists()))
                form = request.POST.dict()
                form.pop("csrfmiddlewaretoken",None)
                receipt = act(db,project,actor,form)
                response = HttpResponseRedirect(request.path)
                response["X-Receipt"] = receipt
                return response
            state = snapshot(db,project,actor)
            events = state["events"]
            state["commands"] = [(k,title,k in REASON) for k,(duty,title,_) in ACTIONS.items()
                                 if duty==state["role"] and k not in events and not ({"reopen","cancel"} & events.keys())]
            state["files"] = [k for k in state["annex"]["files"] if not k.startswith("B-") or state["ready"]]
            return render(request,"page.html",state)
    except Denied:
        return HttpResponse("غير مخوّل",status=403)
    except (Conflict,ValueError,KeyError,TypeError) as error:
        return HttpResponse(str(error) if isinstance(error,Conflict) else "دليل غير صالح",
                            status=409,content_type="text/plain; charset=utf-8")


urlpatterns = [path("login/",enter), path("logout/",leave),path("<slug:project>/",serve),
               path("<slug:project>/files/<slug:code>/",serve)]
