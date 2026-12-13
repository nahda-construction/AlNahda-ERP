"""Staff-only synthetic register. Files never appear under a static URL."""
import os

from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c08_03.settings":
    raise RuntimeError("Disposable drawing settings required")

application = get_wsgi_application()

from django.contrib.auth import authenticate, login, logout, user_logged_in
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .files import filename, validate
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
        return HttpResponseRedirect("/Q/" if user.username == "outsider" else "/P/")
    return render(request, "page.html", {"signin": True})


@never_cache
@require_POST
def leave(request):
    logout(request)
    return HttpResponseRedirect("/login/")


def submit(request, db, project, actor):
    if any(len(d.getlist(k)) != 1 for d in (request.POST, request.FILES) for k in d):
        raise ValueError
    form = request.POST.dict()
    form.pop("csrfmiddlewaretoken", None)
    files = {k: (f.name, f.read(4097)) for k, f in request.FILES.items()}
    receipt = act(db, project, actor, form, files)
    response = HttpResponseRedirect(request.path)
    response["X-Receipt"] = receipt
    return response


def serve(request, project, target=None):
    if not request.user.is_authenticated:
        return HttpResponse("يلزم الدخول", status=403)
    actor = request.user.username
    connection.ensure_connection()
    db = connection.connection
    try:
        with db.transaction():
            if request.method == "POST":
                return submit(request, db, project, actor)
            state = snapshot(db, project, actor)
            if target is None:
                return render(request, "page.html", state)
            if not any((f["rev"], f["fmt"]) == target for f in state["files"]):
                raise Denied
            content, = db.execute("""SELECT content FROM draw_file
                                     WHERE project=%s AND rev=%s AND fmt=%s""",
                                  (project, *target)).fetchone()
            raw = bytes(content)
            validate(*target, raw)
            response = HttpResponse(raw, content_type="application/octet-stream")
            response["Content-Disposition"] = f'attachment; filename="{filename(*target)}"'
            response["X-Content-Type-Options"] = "nosniff"
            return response
    except Denied:
        return HttpResponse("غير مسموح في هذا المشروع أو الموقف", status=403)
    except Conflict:
        return HttpResponse("تغير السجل أو تعارض الطلب. أعد فتح النسخة.", status=409)
    except (KeyError, ValueError):
        return HttpResponse("راجع البيانات وأصلَي المراجعة والصيغ والأحجام", status=400)


@never_cache
@require_GET
def download(request, project, rev, fmt):
    return serve(request, project, (rev, fmt))


urlpatterns = [
    path("login/", enter), path("logout/", leave),
    path("<slug:project>/", never_cache(require_http_methods(["GET", "POST"])(serve))),
    path("<slug:project>/file/<slug:rev>/<slug:fmt>/", download),
]
