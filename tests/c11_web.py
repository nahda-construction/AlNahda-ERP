"""Commissioned C11-02 trial only. No product URL or deployment entry point."""
import base64
from hashlib import sha256
import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.db import DatabaseError, connection, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounting.c06_opening_contract_lab import actor, call
from apps.test_transactions.forms import EmployeeAuthenticationForm
from config.urls import healthz
from tests.c11_domain import HEADERS, reconcile
from tests.c11_formats import load


def logical(records):
    # A multiset, not a set. Reordering preserves duplicates.
    ordered = sorted([row[k] for k in HEADERS] for row in records)
    return sha256(json.dumps(ordered, separators=(",", ":")).encode()).hexdigest()


def access(request, operation, key=None, data=None, digest=None, report=None):
    with connection.cursor() as cursor:
        cursor.execute("SELECT trial.access(%s::jsonb,%s,%s,%s,%s,%s,%s::jsonb)::text", [
            json.dumps(settings.OC_SCOPE), actor(request), operation, key, data, digest,
            json.dumps(report) if report is not None else None,
        ])
        raw, = cursor.fetchone()
    if raw is None:
        raise Http404
    return json.loads(raw)


def upload(request):
    doc = request.FILES.get("source")
    if not doc or doc.size > 200000 or doc.name not in access(request, "list")["files"]:
        return HttpResponse("مصدر غير مدرج", status=400)
    data = doc.read()
    if data != base64.b64decode(access(request, "file", doc.name)):
        return HttpResponse("بصمة المصدر لا تطابق الجرد", status=400)
    records = load(doc.name.rsplit(".", 1)[1], HEADERS, data)
    preview = call(request, "preview")
    if "payload" not in preview:
        raise Http404
    report = reconcile(preview["payload"], records)
    saved = access(request, "save", doc.name, data, logical(records), report)
    if saved == "ORDER":
        return HttpResponse("يلزم الأصل السابق لهذا التصحيح", status=409)
    if saved["conflict"]:
        return HttpResponse("تعارض إصدار محفوظ في الأرشيف دون استبدال المحضر", status=409)
    return redirect("/employees/trial/#m-" + saved["id"])


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def trial(request, action="list", key=None):
    try:
        with transaction.atomic():
            if request.method == "POST":
                if action != "list":
                    raise Http404
                return upload(request)
            if key is not None:
                item = access(request, action, key)
                filename = item["name"] if action == "archive" else key
                data = base64.b64decode(item["bytes"] if action == "archive" else item)
                if action == "archive" and sha256(data).hexdigest() != key:
                    raise Http404
                response = HttpResponse(data, content_type="application/octet-stream")
                response["Content-Disposition"] = f'attachment; filename="{filename}"'
                return response
            state = access(request, "list")
            state["source"] = call(request, "preview")["payload"]["source"]
            state["digest"] = settings.OC_SCOPE["digest"]
            return render(request, "c11_trial.html", state)
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) == "P1102":
            return HttpResponse("تراجع حفظ الدليل بالكامل", status=409)
        if getattr(error.__cause__, "sqlstate", None) == "42501":
            raise Http404 from None
        raise


urlpatterns = [
    path("healthz/", healthz),
    path("employees/login/", LoginView.as_view(
        template_name="test_transactions/login.html", authentication_form=EmployeeAuthenticationForm,
    ), name="oc-login"),
    path("employees/projects/", login_required(lambda request: render(request, "c11_menu.html")), name="oc-home"),
    path("employees/trial/", trial),
    path("employees/trial/file/<str:key>", trial, {"action": "file"}),
    path("employees/trial/archive/<str:key>", trial, {"action": "archive"}),
]
