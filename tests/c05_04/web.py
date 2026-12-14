import os, json
from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c05_04.settings":
    raise RuntimeError
application = get_wsgi_application()
from django.contrib.auth import authenticate, login, user_logged_in
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from psycopg.types.json import set_json_loads
from tests.c07_03 import service as fin
from . import service as s, exports
from apps.printing import worker

user_logged_in.disconnect(dispatch_uid="update_last_login")


@never_cache
@require_http_methods(["GET", "POST"])
def enter(request):
    if request.method == "POST":
        user = authenticate(
            request,
            username=request.POST.get("username", ""),
            password=request.POST.get("password", ""),
        )
        if not user:
            return HttpResponse(status=403)
        login(request, user)
        return HttpResponseRedirect("/")
    return render(request, "page.html", {"signin": True})


@never_cache
@require_http_methods(["GET", "POST"])
def dashboard(request, key=None, action=None, index=None):
    if not request.user.is_authenticated:
        return HttpResponse(status=403)
    actor = request.user.username
    connection.ensure_connection()
    db = connection.connection
    set_json_loads(json.loads, db)
    try:
        if action == "pdf" and request.method == "GET":
            with worker._print_slot():
                with db.transaction():
                    body = s.archive(db, actor, s.grants(db, actor), key, 2)
                data = exports.pdf(body, key)
                with db.transaction():
                    s.archive(db, actor, s.grants(db, actor), key, 2)
                    return HttpResponse(
                        data, content_type="application/pdf",
                        headers={
                            "Content-Disposition": f'attachment; filename="dashboard-{key[:12]}.pdf"',
                            "X-Snapshot": key,
                        },
                    )
        with db.transaction():
            g = s.grants(db, actor)
            if request.method == "POST":
                if key:
                    s.require(
                        not action
                        and not index
                        and set(request.POST) == {"csrfmiddlewaretoken", "cycle"}
                        and len(request.POST.getlist("cycle")) == 1
                    )
                    report = s.archive(db, actor, g, key, 3)
                    s.check(report["actor"] != actor)
                    cycle = request.POST["cycle"]
                    s.require(cycle in ("week", "month"))
                    period = s.date.fromisoformat(report["q"]["cut"]).strftime(
                        "%G-W%V" if cycle == "week" else "%Y-%m"
                    )
                    db.execute(
                        "INSERT INTO review54 VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                        (key, cycle, actor, period),
                    )
                    return HttpResponseRedirect(request.path)
                s.require(not key and all(len(v) == 1 for _, v in request.POST.lists()))
                args = request.POST.dict()
                args.pop("csrfmiddlewaretoken", None)
                expected = args.pop("preview", "")
                body = s.build(db, actor, args, g)
                s.require(s.seal(body) == expected)
                token = s.save(db, actor, g, body)
                return HttpResponseRedirect("/report/" + token + "/")
            if key:
                body = s.archive(db, actor, g, key, 1 if index else 2 if action else 3)
                if index:
                    s.check(index in body["evidence"])
                    return render(
                        request,
                        "page.html",
                        dict(
                            origin=json.dumps(
                                body["evidence"][index], ensure_ascii=False, indent=2
                            ),
                            key=key,
                        ),
                    )
                if action:
                    s.require(action == "xlsx")
                    return HttpResponse(
                        exports.excel(body, key),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={
                            "Content-Disposition": f'attachment; filename="dashboard-{key[:12]}.{action}"',
                            "X-Snapshot": key,
                        },
                    )
            else:
                body = s.build(db, actor, request.GET.dict(), g)
            return render(
                request,
                "page.html",
                dict(
                    key=key,
                    reviewer=key and body["actor"] != actor,
                    reviews=db.execute(
                        "SELECT cycle,period FROM review54 WHERE report=%s ORDER BY cycle",
                        (key,),
                    ).fetchall()
                    if key
                    else [],
                    preview=s.seal(body),
                    body=body,
                    projects=sorted(g),
                    q=body["q"],
                    fields=[
                        (k, name, body["q"][k])
                        for k, name in zip(
                            s.FIELDS,
                            ["النطاق", "البند الموحّد", "المادة", "المورد", "المقاول"],
                        )
                    ],
                ),
            )
    except worker.PrintBusy:
        return HttpResponse("الطباعة مشغولة", status=429, headers={"Retry-After": worker.RETRY_AFTER})
    except worker.RenderFailed:
        return HttpResponse("تعذرت الطباعة", status=503)
    except (s.Denied, fin.ct.Denied):
        return HttpResponse("غير مخوّل", status=403)
    except (ValueError, KeyError, fin.Conflict, fin.ct.Conflict):
        return HttpResponse("غير متاح • تحقق من الإصدار والمصدر والصلاحية", status=409)


urlpatterns = [
    path("login/", enter),
    path("", dashboard),
    path("report/<slug:key>/", dashboard),
    path("report/<slug:key>/origin/<slug:index>/", dashboard),
    path("report/<slug:key>/<slug:action>/", dashboard),
]
