"""Authorized source projections. No total across unrelated samples."""

import json
from datetime import date
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from apps.projects.models import Project
from .service import allowed, check, digest, query, seal

GROUPS = {
    "stock": "صرف الأسمنت الاصطناعي",
    "wage": "توزيع أجور المشروعات",
    "fleet": "تحميل الاستخدام",
    "assignment": "باقي الإسناد بسعر الملحق المختبري",
}
FIELDS = {
    "standard": "تصنيف البند",
    "item": "البند المحلي",
    "material": "المادة",
    "vendor": "المورد",
}


def facts(actor):
    query("SELECT cb_lock()")
    ((raw, stamp),) = query("SELECT body,stamp FROM cb_basis WHERE rev=1")
    packet = json.loads(bytes(raw))
    check(seal(packet) == stamp)
    if actor.pk not in (packet["maker"], packet["manager"]) or not actor.is_active:
        raise PermissionDenied
    projects = {}
    for pk in [packet["project"], packet["other"]]:
        if allowed(actor, [pk]):
            p = Project.objects.get(pk=pk)
            projects[pk] = (p.code, str(p.owner_party_id))
    if not projects:
        raise PermissionDenied
    rows = []
    for pk, ref, origin, body, stamp in query(
        "SELECT project::text,id,origin,body,stamp FROM cb_fact WHERE project::text=ANY(%s) ORDER BY origin",
        [list(projects)],
    ):
        data = json.loads(bytes(body))
        check(
            digest(bytes(body)) == stamp
            and origin == data["origin"]
            and pk == data["scope"]
            and projects[pk] == (data["project"], data["owner"])
        )
        rows.append((ref, data, bytes(body), stamp))
    return sorted(code for code, _ in projects.values()), rows


def context(actor, args):
    options, rows = facts(actor)
    chosen = set(args.getlist("scope"))
    if not chosen.issubset(options):
        raise PermissionDenied
    start, end = args.get("start", ""), args.get("end", "")
    low = date.fromisoformat(start) if start else date.min
    high = date.fromisoformat(end) if end else date.max
    check(low <= high)
    filters = [
        (
            k,
            title,
            sorted({d["source"][k] for _, d, _, _ in rows if d["source"].get(k)}),
            args.get("by_" + k, ""),
        )
        for k, title in FIELDS.items()
    ]
    groups = []
    for company, title in GROUPS.items():
        items = []
        total = 0
        for ref, d, _, _ in rows:
            r = d["source"]
            if company != d["company"] or (chosen and d["project"] not in chosen):
                continue
            if not low <= date.fromisoformat(r["day"]) <= high or any(
                value and r.get(k) != value for k, _, _, value in filters
            ):
                continue
            items.append((ref, d["project"], r, d["amount"] // 100, d["amount"] % 100))
            total += d["amount"]
        if items:
            groups.append((company, title, items, total // 100, total % 100))
    return dict(
        options=options,
        chosen=chosen,
        start=start,
        end=end,
        controls=filters,
        groups=groups,
    )


@never_cache
@require_GET
@transaction.atomic
def analysis(request, ref=None):
    if not request.user.is_authenticated:
        raise PermissionDenied
    try:
        if ref is None:
            return render(request, "analysis.html", context(request.user, request.GET))
        for key, _, body, stamp in facts(request.user)[1]:
            if ref == key:
                response = HttpResponse(body, content_type="application/json")
                response["X-Seal"] = stamp
                return response
        raise PermissionDenied
    except ValueError:
        return HttpResponse("تحقق من الفترة وسند التكلفة", status=409)
