"""HTTP adapters for the isolated site permissions exercise."""
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from ..matrix_views import ACTION_LABELS
from . import services


TEMPLATE = "access_control/c10_01_permissions_lab.html"
OPERATIONS = {
    "grant": "منح مباشر",
    "revoke": "سحب المنح المباشر",
    "join": "إضافة إلى مجموعة",
    "leave": "إزالة من مجموعة",
    "enable": "منح المجموعة",
    "disable": "سحب منح المجموعة",
    "delegate": "تفويض مؤقت",
    "cancel": "إلغاء التفويض",
}


def _payload(request, fields):
    post = request.POST
    if (request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
            or set(post) - fields - {"csrfmiddlewaretoken"}
            or any(len(values) != 1 or "\x00" in values[0] for _, values in post.lists())):
        raise Http404
    return {name: post.get(name, "") for name in fields}


def _filter_rows(query, page):
    options = {
        "person": ("الموظف", sorted({row["person"] for row in page["rows"]})),
        "action": ("الإجراء", sorted({row["action"] for row in page["rows"]})),
        "project": ("المشروع", page["projects"]),
        "site": ("الموقع", page["sites"]),
        "team": ("المجموعة", page["teams"]),
    }
    if set(query) - options.keys():
        raise Http404
    page["filters"] = []
    for field, (label, choices) in options.items():
        selected = query.get(field, "")
        if len(query.getlist(field)) > 1 or (selected and selected not in choices):
            raise Http404
        page["filters"].append((field, label, choices, selected))
        if selected:
            page["rows"] = [
                row for row in page["rows"]
                if (selected in row[field] if field == "team" else selected == row[field])
            ]


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def home(request):
    if request.method == "POST":
        intent = request.POST.get("intent")
        try:
            if intent == "apply":
                data = _payload(request, {"intent", "token"})
                services.apply(request.user, data["token"])
                return redirect("c10-home")
            if intent != "preview":
                raise Http404
            data = _payload(request, {"intent", "op", "person", "team", "scope", "reason", "minutes"})
            del data["intent"]
            impact = services.preview(request.user, data)
            return render(request, TEMPLATE, {
                "actor": request.user, "impact": impact, "reason": data["reason"].strip(),
            })
        except ValidationError:
            return render(request, TEMPLATE, {"error": "تعذّر اعتماد التغيير. راجع الاختيارات وأعد المعاينة."},
                          status=400)

    page = services.dashboard(request.user)
    if page["admin"]:
        _filter_rows(request.GET, page)
        page["operations"] = [
            (code, label) for code, label in OPERATIONS.items()
            if page["manager"] or code in ("grant", "revoke")
        ]
        page["groups"] = [(code, page["team_sites"][code]) for code in page["teams"]]
        for row in page["rows"]:
            row["global_rights"] = [
                f"{ACTION_LABELS.get(code, code)} ({code})" for code in row["global_rights"]
            ]
    elif request.GET:
        raise Http404
    for task in page["tasks"]:
        if not task["done"]:
            task["key"] = str(uuid4())
    return render(request, TEMPLATE, {**page, "actor": request.user})


@never_cache
@login_required
@require_POST
def draft(request, task):
    if "\x00" in task:
        raise Http404
    data = _payload(request, {"key", "qty"})
    try:
        receipt = services.execute(request.user, task, data["key"], data["qty"])
    except ValidationError:
        return render(request, TEMPLATE, {"error": "تعذّر تنفيذ الطلب. راجع الكمية وحالة المهمة."}, status=400)
    return render(request, TEMPLATE, {"actor": request.user, "receipt": receipt})
