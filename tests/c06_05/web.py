"""Private test UI only."""
import os

from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE")!="tests.c06_05.settings":
    raise RuntimeError("Isolated settings only")

application = get_wsgi_application()

from django.contrib.auth import authenticate, login, logout, user_logged_in
from django.db import transaction
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST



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


from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError
from .service import act, screen
from .report import Hold


@never_cache
@require_http_methods(["GET","POST"])
def workspace(request):
    if not request.user.is_authenticated:
        return HttpResponse(status=403)
    try:
        with transaction.atomic():
            month=int(request.GET.get("period",1))
            if month not in range(1,14):
                return HttpResponse(status=400)
            if request.method=="POST":
                if request.FILES or any(len(v)!=1 for _,v in request.POST.lists()):
                    return HttpResponse(status=400)
                receipt=act(request.user,request.POST.dict())
                response=HttpResponseRedirect(f"/?period={month}")
                response["X-Receipt"]=receipt
                return response
            return render(request,"page.html",screen(request.user,month))
    except PermissionDenied:
        return HttpResponse(status=403)
    except DatabaseError as exc:
        state=getattr(exc.__cause__,"sqlstate",None)
        if state=="42501":
            return HttpResponse(status=403)
        if state not in ("P0001","P0002","23505","23514"):
            raise
        return HttpResponse("تحقق من النسخة والمراجعة والشهور السابقة",status=409)
    except Hold as exc:
        return HttpResponse(str(exc),status=409)
    except (KeyError,ValidationError,ValueError):
        return HttpResponse("بيانات غير مؤهلة",status=409)


urlpatterns=[path("login/",enter),path("logout/",leave),path("",workspace)]
