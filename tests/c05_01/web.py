from uuid import uuid4
from django.core.wsgi import get_wsgi_application

from django.conf import settings

if settings.SETTINGS_MODULE != "tests.c05_01.settings":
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
                data = request.POST.dict()
                data.pop("csrfmiddlewaretoken", None)
                receipt = act(request.user, s, data)
                r = HttpResponseRedirect(request.path)
                r["X-Receipt"] = receipt
                return r
            if ref:
                event = s["events"][ref]
                r = HttpResponse(raw(event["data"]), content_type="application/json")
                r["X-Seal"] = event["stamp"]
                return r
            maps = [e for k, e in s["events"].items() if k.startswith("map")]
            live = (
                maps
                and s["budget"]
                and maps[-1]["data"]["budget"]["version"]["id"]
                == s["budget"]["version"]["id"]
            )
            breakdown = []
            if live:
                mapped = maps[-1]["data"]["allocation"]
                for node, total in mapped["totals"].items():
                    breakdown.append(
                        (
                            node,
                            total,
                            [part for part in mapped["parts"] if part["node"] == node],
                            [
                                line["id"]
                                for line in s["budget"]["items"]
                                if line["work_node_id"] == node
                            ],
                        )
                    )
            return render(
                request,
                "page.html",
                dict(
                    s,
                    key=uuid4(),
                    next_map="map" + str(len(maps) + 1),
                    maps=maps,
                    breakdown=breakdown,
                    latest=maps[-1] if live else None,
                ),
            )
    except IntegrityError as exc:
        if exc.__cause__.sqlstate not in ("23514", "23505"):
            raise
        return HttpResponse("تراجع الحفظ", status=409)
    except (ValueError, KeyError, ObjectDoesNotExist):
        return HttpResponse("تعارض السند أو الإصدار أو حدود التوزيع", status=409)


urlpatterns = [
    path("login/", enter),
    path("<str:code>/", screen),
    path("<str:code>/<str:ref>/", screen),
]
