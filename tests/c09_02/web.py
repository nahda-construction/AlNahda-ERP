from uuid import uuid4
from django.core.wsgi import get_wsgi_application

from django.conf import settings

if settings.SETTINGS_MODULE != "tests.c09_02.settings":
    raise SystemExit("Disposable runner only")
application = get_wsgi_application()
from django.contrib.auth import authenticate, login, user_logged_in
from django.core.exceptions import PermissionDenied, ObjectDoesNotExist
from django.db import transaction, IntegrityError
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .domain import act, state, raw

user_logged_in.disconnect(dispatch_uid="update_last_login")


@never_cache
@require_http_methods(["GET", "POST"])
def enter(request):
    if request.method == "POST":
        u = authenticate(
            request,
            username=request.POST.get("username"),
            password=request.POST.get("password"),
        )
        if not u:
            raise PermissionDenied
        login(request, u)
        return HttpResponseRedirect("/A/")
    return render(request, "page.html", dict(signin=True))


@never_cache
@require_http_methods(["GET", "POST"])
def screen(request, code, ref=None):
    try:
        with transaction.atomic():
            s = state(request.user, code)
            if request.method == "POST":
                if (
                    ref
                    or request.FILES
                    or any(len(v) != 1 for _, v in request.POST.lists())
                ):
                    raise PermissionDenied
                d = request.POST.dict()
                d.pop("csrfmiddlewaretoken", None)
                receipt = act(s, request.user, d)
                r = HttpResponseRedirect(request.path)
                r["X-Receipt"] = receipt
                return r
            if ref:
                if ref == "source":
                    body, seal = s["source"], s["seal"]
                else:
                    event = s["events"][ref]
                    body, seal = event["data"], event["stamp"]
                r = HttpResponse(raw(body), content_type="application/json")
                r["X-Seal"] = seal
                return r
            return render(request, "page.html", dict(s, key=uuid4()))
    except (KeyError, ValueError, IntegrityError, ObjectDoesNotExist):
        return HttpResponse("تحقق من السند والنسخة والجاهزية", status=409)


urlpatterns = [
    path("login/", enter),
    path("<str:code>/", screen),
    path("<str:code>/<str:ref>/", screen),
]
