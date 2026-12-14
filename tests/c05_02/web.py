"""Authenticated loopback-only screen. Filters never change the approved report."""

import os
from decimal import Decimal
from uuid import uuid4

from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c05_02.settings":
    raise RuntimeError("use the C05-02 runner")
application = get_wsgi_application()

from django.contrib.auth import authenticate, login, user_logged_in
from django.core.exceptions import PermissionDenied
from django.db import transaction, IntegrityError
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .analysis import analysis, context
from .service import (
    check,
    digest,
    events,
    load,
    next_revision,
    query,
    report,
    save,
    serial,
)

user_logged_in.disconnect(dispatch_uid="update_last_login")


@never_cache
@require_http_methods(["GET", "POST"])
def enter(request):
    if request.method == "POST":
        actor = authenticate(
            request,
            username=request.POST.get("username", ""),
            password=request.POST.get("password", ""),
        )
        if actor is None:
            raise PermissionDenied
        login(request, actor)
        return HttpResponseRedirect("/")
    return render(request, "report.html", {"signin": True})


def money(value):
    return format(Decimal(value) / 100, ".2f")


def lines(s, result):
    src, purchase = s["source"], s["order"]["basis"]
    (row,) = purchase["rows"]
    for code, node in src["destinations"].items():
        yield dict(
            label="خدمة مباشرة",
            node=code,
            vendor=src["party"],
            material="",
            amount=money(s["actual"]["balance"][code]),
            source="actual",
            original=money(s["budget"]["original"]["items"][node][1]),
            effective=money(s["budget"]["effective"]["items"][node][1]),
        )
    if result:
        for label, key in [
            ("مقبول غير مستهلك", "stock"),
            ("التزام مفتوح", "open"),
            ("احتياج مستقل", "extra"),
            ("مستحق", "due"),
            ("مدفوع", "paid"),
        ]:
            yield dict(
                label=label,
                node="CR-A",
                vendor=""
                if key == "extra" or (key == "paid" and not result[key])
                else purchase["supplier"],
                material=row["code"],
                amount=money(result[key]),
                source=key if key in ("extra", "paid") else "order",
            )


def display(request, rev, origin):
    query("SELECT cb_lock()")
    target = next_revision()
    rev = min(target, 3) if rev is None else rev
    if rev < 1 or rev > min(target, 3):
        raise PermissionDenied
    s, stamp = load(request.user, rev, historical=rev < target)
    seen = events(rev)
    approved = seen.get("approve")
    if approved:
        check(approved["source"] == stamp)
    results = approved["report"] if approved else report(s)
    (past,) = query("SELECT body FROM cb_archive WHERE stamp=%s", [s["past"]])
    check(digest(bytes(past[0])) == s["past"])
    project = request.GET.get("project", s["project"])
    if project != s["project"] or request.GET.get("owner", s["owner"]) != s["owner"]:
        raise PermissionDenied
    if origin:
        sources = dict(
            past=bytes(past[0]),
            extra=serial(s["need"]),
            paid=serial(s["paid"]),
            actual=serial({k: s[k] for k in ("source", "move", "corrected", "actual")}),
            order=serial(
                {
                    k: s[k]
                    for k in ("order", "stock", "paid", "cancellations", "need", "plan")
                }
            ),
            shared=serial(s["shared"]),
            budget=serial(s["budget"]),
        )
        if approved:
            sources["sealed"] = serial(dict(packet=s, events=seen))
        if origin not in sources:
            raise PermissionDenied
        body = sources[origin]
        response = HttpResponse(body, content_type="application/json")
        response["X-Seal"] = digest(body)
        return response
    rows = list(lines(s, results))
    filters = []
    for field, label in [
        ("project", "المشروع"),
        ("node", "البند"),
        ("material", "المادة"),
        ("vendor", "المورد"),
    ]:
        values = (
            [project]
            if field == "project"
            else sorted({r[field] for r in rows if r[field]})
        )
        value = request.GET.get(field, "")
        filters.append((field, label, values, value))
    selected = [
        r for r in rows if all(not v or r[k] == v for k, _, _, v in filters[1:])
    ]
    phase = "approve" if "prepare" in seen else "prepare"
    can = request.user.pk == s["manager" if phase == "approve" else "maker"]
    return render(
        request,
        "report.html",
        dict(
            **context(request.user, request.GET),
            s=s,
            rev=rev,
            approval=approved,
            stamp=stamp,
            filters=filters,
            periods=range(1, min(target, 3) + 1),
            rows=selected,
            phase=phase,
            key=uuid4(),
            previous=digest(serial(seen["prepare"])) if "prepare" in seen else "",
            prepared=seen.get("prepare"),
            employee=request.user.username,
            can=can and not approved and results,
            amounts={k: money(v) for k, v in (results or {}).items()},
            eac=results and results["eac"],
            shared=[
                (code, dest, money(value))
                for code, source in s["shared"].items()
                for dest, value in source["shares"].items()
            ],
        ),
    )


@never_cache
@require_http_methods(["GET", "POST"])
def screen(request, rev=None, origin=None):
    if not request.user.is_authenticated:
        raise PermissionDenied
    try:
        with transaction.atomic():
            if request.method == "GET":
                try:
                    return display(request, rev, origin)
                except PermissionDenied:
                    # Only the bare landing page can fall back to a narrower cost view.
                    if rev or origin or request.GET:
                        raise
                    return render(
                        request, "analysis.html", context(request.user, request.GET)
                    )
            check(
                not origin
                and not rev
                and not request.FILES
                and all(len(v) == 1 for _, v in request.POST.lists())
            )
            data = request.POST.dict()
            data.pop("csrfmiddlewaretoken", None)
            check(
                set(data)
                == set("rev phase key owner project stamp prior eac reason".split())
            )
            receipt = save(request.user, data)
            response = HttpResponseRedirect("/" + str(int(data["rev"])) + "/")
            response["X-Receipt"] = receipt
            return response
    except IntegrityError as exc:
        if exc.__cause__.sqlstate != "23514":
            raise
        return HttpResponse("تعذر حفظ التقرير", status=409)
    except (ValueError, KeyError):
        return HttpResponse("تحقق من السند والإصدار والتغطية وسبب القرار", status=409)


urlpatterns = [
    path("analysis/", analysis),
    path("analysis/<uuid:ref>/", analysis),
    path("login/", enter),
    path("", screen),
    path("<int:rev>/", screen),
    path("<int:rev>/source/<str:origin>/", screen),
]
