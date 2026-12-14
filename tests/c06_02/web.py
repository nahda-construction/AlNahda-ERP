"""Private test UI only."""
import os
import json
from psycopg.types.json import set_json_loads

from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE")!="tests.c06_02.settings":
    raise RuntimeError("Isolated settings only")

application = get_wsgi_application()

from django.contrib.auth import authenticate, login, logout, user_logged_in
from django.db import connection, transaction
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from .service import Conflict, Denied, act, authorize, screen, verify


user_logged_in.disconnect(dispatch_uid="update_last_login")


@never_cache
@require_http_methods(["GET","POST"])
def enter(request):
    if request.method=="POST":
        user = authenticate(request,username=request.POST.get("username",""),
                            password=request.POST.get("password",""))
        if not user:
            return HttpResponse(status=403)
        login(request,user)
        return HttpResponseRedirect("/")
    return render(request,"page.html",{"signin":True})


@require_POST
def leave(request):
    logout(request)
    return HttpResponseRedirect("/login/")


@never_cache
@require_http_methods(["GET","POST"])
def workspace(request,code=None,line=None):
    if not request.user.is_authenticated:
        return HttpResponse(status=403)
    actor = request.user.username
    try:
        with transaction.atomic():
            db = connection.connection
            set_json_loads(json.loads,db)
            if code:
                if request.method!="GET":
                    return HttpResponse(status=405)
                files = verify(db,code,authorize(db,actor))[2]
                if line not in files:
                    return HttpResponse(status=404)
                response = HttpResponse(files[line],content_type="text/plain; charset=utf-8")
                response["X-Content-Type-Options"]="nosniff"
                return response
            if request.method=="POST":
                if request.FILES or any(len(v)!=1 for _,v in request.POST.lists()):
                    return HttpResponse(status=400)
                data=request.POST.dict()
                data.pop("csrfmiddlewaretoken",None)
                receipt=act(db,actor,data)
                response=HttpResponseRedirect("/#doc-"+data["code"])
                response["X-Receipt"]=receipt
                return response
            return render(request,"page.html",screen(db,actor))
    except Denied:
        return HttpResponse("غير مخوّل",status=403)
    except Conflict as exc:
        return HttpResponse(str(exc),status=409,content_type="text/plain; charset=utf-8")
    except (KeyError,TypeError,ValueError):
        return HttpResponse("بيانات غير صالحة",status=409)


urlpatterns=[path("login/",enter),path("logout/",leave),path("",workspace),
             path("file/<slug:code>/<slug:line>/",workspace)]
