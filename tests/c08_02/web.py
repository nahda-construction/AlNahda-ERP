"""Loopback progress journal and protected internal snapshot."""

from base64 import b64decode
from decimal import Decimal
import os
from datetime import datetime
from uuid import uuid4
from django.core.wsgi import get_wsgi_application

if (
    os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c08_02.settings"
    or os.environ.get("CPM_SETUP") != "0"
):
    raise SystemExit("C08-02 isolated runner required")
application = get_wsgi_application()

from django.contrib.auth import authenticate, login, user_logged_in
from django.core.exceptions import PermissionDenied
from django.db import transaction, IntegrityError
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .domain import raw, sha
from .service import act, current, documents, scoped

user_logged_in.disconnect(dispatch_uid="update_last_login")
TITLES = {
    "bind": "اعتماد خريطة القياس",
    "log": "حفظ اليومية",
    "review": "مراجعة فنية وتوليد المسودات",
    "edit": "إرسال تحرير المسودات",
    "check": "تثبيت المراجعة الفنية",
    "approve": "اعتماد التقارير الداخلية",
}
LABELS = {"daily": "يومي", "weekly": "أسبوعي", "monthly": "شهري"}


@never_cache
@require_http_methods(["GET", "POST"])
def enter(request):
    if request.method == "POST":
        user = authenticate(
            request,
            username=request.POST.get("username"),
            password=request.POST.get("password"),
        )
        if not user:
            raise PermissionDenied
        login(request, user)
        return HttpResponseRedirect("/P/")
    return render(request, "page.html", dict(signin=True))


def download(state, ref):
    if ref == "feed":
        if "approve" not in state["events"]:
            raise PermissionDenied
        body = raw(state["events"]["approve"])
        kind = "application/json"
    elif ref == "basis":
        body = raw(scoped(state["bundle"]))
        kind = "application/json"
    else:
        d = documents(state["bundle"]).get(ref)
        if not d:
            raise PermissionDenied
        body = b64decode(d["data"])
        kind = d["kind"]
    response = HttpResponse(body, content_type=kind)
    response["X-Seal"] = sha(body)
    return response


def page(request, state):
    events = state["events"]
    b = state["bundle"]
    d = documents(b)
    latest = next(
        (
            events[k]["body"]
            for k in ("approve", "check", "edit", "review")
            if k in events
        ),
        {},
    )
    metrics = events.get("review", {}).get("body", {}).get("metrics")
    baseline = b["time"]["history"][0]["payload"]["plan"]
    schedule = state["time"]["plan"]
    acts = [
        (k, row, schedule["rows"][k], metrics["activity"][k] if metrics else None)
        for k, row in baseline["rows"].items()
    ]
    values = (
        {
            k: Decimal(metrics[k]) / 100
            for k in ("pv", "ev", "ac", "etc", "eac", "sv", "cv", "bac", "current")
        }
        if metrics
        else {}
    )
    reports = [(k, LABELS[k], v) for k, v in latest.get("reports", {}).items()]
    return render(
        request,
        "page.html",
        dict(
            state,
            docs=d,
            button=TITLES.get(state["stage"]),
            key=uuid4(),
            reports=reports,
            metrics=metrics,
            values=values,
            baseline=baseline,
            activities=acts,
            days=(
                datetime.fromisoformat(schedule["rows"]["D"]["finish"]).date()
                - datetime.fromisoformat(baseline["rows"]["D"]["finish"]).date()
            ).days,
            notes=zip(
                ("work", "crew", "plant", "delivery", "weather", "obstacle"),
                ("الأعمال", "العمالة", "المعدات", "التوريد", "الظروف", "العائق"),
            ),
        ),
    )


@never_cache
@require_http_methods(["GET", "POST"])
def screen(request, project, ref=None):
    try:
        with transaction.atomic():
            state = current(request.user, project)
            if request.method == "GET":
                return download(state, ref) if ref else page(request, state)
            if (
                ref
                or request.FILES
                or any(len(v) != 1 for k, v in request.POST.lists())
            ):
                raise PermissionDenied
            data = request.POST.dict()
            data.pop("csrfmiddlewaretoken", None)
            receipt = act(state, request.user, data)
            response = HttpResponseRedirect(request.path)
            response["X-Receipt"] = receipt
            return response
    except IntegrityError as exc:
        if exc.__cause__.sqlstate != "23514":
            raise
        return HttpResponse("تراجع الحفظ", status=409)
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError):
        return HttpResponse(
            "غير متاح · تحقق من المصدر والإصدار ودليل التنفيذ", status=409
        )


urlpatterns = [
    path("login/", enter),
    path("<str:project>/", screen),
    path("<str:project>/<str:ref>/", screen),
]
