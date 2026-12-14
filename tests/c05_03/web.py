"""Private test UI only."""
import os

from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE")!="tests.c05_03.settings":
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
from .source import query, packet, digest, Hold, check, cost
from .service import screen, act, archive


@never_cache
@require_http_methods(["GET","POST"])
def workspace(request,code=None,step=None):
    if not request.user.is_authenticated:
        return HttpResponse(status=403)
    try:
        with transaction.atomic():
            if code:
                if request.method!="GET":
                    return HttpResponse(status=405)
                query("SELECT cr_lock()")
                src=packet(request.user,code,historical=True)
                if step=="original":
                    body=archive(src)
                else:
                    rows=query("SELECT report,digest FROM cr_history WHERE code=%s AND step=%s",[code,step])
                    if not rows:
                        return HttpResponse(status=404)
                    body=bytes(rows[0][0])
                    check(digest(body)==rows[0][1])
                response=HttpResponse(body,content_type="application/json")
                response["X-Seal"]=digest(body)
                return response
            if request.method=="POST":
                if request.FILES or any(len(v)!=1 for _,v in request.POST.lists()):
                    return HttpResponse(status=400)
                data=request.POST.dict()
                data.pop("csrfmiddlewaretoken",None)
                check(set(data)=={"code","phase","party","key","token","reason"})
                receipt=act(request.user,data)
                response=HttpResponseRedirect("/#"+data["code"])
                response["X-Receipt"]=receipt
                return response
            return render(request,"page.html",screen(request.user))
    except PermissionDenied:
        return HttpResponse(status=403)
    except DatabaseError as exc:
        state=getattr(exc.__cause__,"sqlstate",None)
        if state=="42501":
            return HttpResponse(status=403)
        if state not in ("P0001","P0002","23505","23514"):
            raise
        return HttpResponse("تعذر تثبيت الشاهد",status=409)
    except (Hold,cost.TransitionConflict) as exc:
        return HttpResponse(str(exc),status=409,content_type="text/plain; charset=utf-8")
    except (KeyError,ValueError,ValidationError):
        return HttpResponse("راجع النسخة والحق والبيانات",status=409)


urlpatterns=[path("login/",enter),path("logout/",leave),path("",workspace),
             path("history/<str:code>/<str:step>/",workspace)]
