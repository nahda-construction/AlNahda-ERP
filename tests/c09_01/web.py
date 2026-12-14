import json
import os

from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c09_01.settings":
    raise SystemExit
application = get_wsgi_application()
from django.contrib.auth import authenticate, login, user_logged_in
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .domain import ORDER, STEPS, build, check, current, digest, raw, replay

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
        return HttpResponseRedirect("/")
    return render(request, "offers.html", dict(signin=True))


def record(c, actor, events, profile, post):
    check(all(len(v) == 1 for _, v in post.lists()))
    fields = post.dict()
    fields.pop("csrfmiddlewaretoken", None)
    action = fields.pop("action")
    version = fields.pop("version")
    token = fields.pop("cut")
    check(action in STEPS)
    if STEPS[action][0] != actor.username:
        raise PermissionDenied
    pos = ORDER.index(action)
    check(pos <= len(events) and token == digest([profile, events[:pos]]))
    event = build(profile, events[:pos], action, actor.username, fields, version)
    if pos < len(events):
        check(events[pos] == event)
        c.execute(
            "SELECT receipt FROM crm_event WHERE seq=%s AND actor=%s", [pos, actor.pk]
        )
    else:
        c.execute(
            "INSERT INTO crm_event(seq,action,actor,body) VALUES(%s,%s,%s,%s) RETURNING receipt",
            [pos, action, actor.pk, raw(event)],
        )
    r = HttpResponseRedirect("/")
    r["X-Receipt"] = str(c.fetchone()[0])
    return r


@never_cache
@require_http_methods(["GET", "POST"])
def screen(request):
    actor = request.user
    if not actor.is_authenticated:
        raise PermissionDenied
    try:
        with transaction.atomic(), connection.cursor() as c:
            c.execute("SELECT crm_lock(%s)", [actor.pk])
            if not c.fetchone()[0]:
                raise PermissionDenied
            c.execute("SELECT payload::text FROM crm_profile")
            profile = json.loads(c.fetchone()[0])
            if profile["actors"].get(actor.username) != actor.pk:
                raise PermissionDenied
            c.execute("SELECT seq,action,actor,body,stamp FROM crm_event ORDER BY seq")
            events = replay(profile, c.fetchall())
            if request.method == "POST":
                check(not request.FILES)
                return record(c, actor, events, profile, request.POST)
            rep = actor.username == profile["mandate"]["rep"]
            if rep and len(events) < ORDER.index("accepted"):
                raise PermissionDenied
            timeline = []
            for e in events:
                a = e["action"]
                if rep and a not in ("second", "accepted"):
                    continue
                timeline.append(
                    dict(
                        label=STEPS[a][1],
                        date=e["day"],
                        actor=e["actor"],
                        quote=e["result"].get("quote"),
                        total=e["result"].get("total"),
                        fields=[
                            (label, e["fields"][key])
                            for key, label in STEPS[a][3].items()
                        ],
                        result=json.dumps(e["result"], ensure_ascii=False, indent=2),
                    )
                )
            action = ORDER[len(events)] if len(events) < len(ORDER) else None
            step = STEPS.get(action)
            return render(
                request,
                "offers.html",
                dict(
                    actor=actor.username,
                    timeline=timeline,
                    action=action,
                    step=step,
                    rep=rep,
                    can=step and step[0] == actor.username,
                    version=current(events),
                    cut=digest([profile, events]),
                    accepted=not action,
                ),
            )
    except (ValueError, KeyError, IntegrityError):
        return HttpResponse("تعذر الحفظ. راجع الترتيب وسند النسخة الحالية.", status=409)


urlpatterns = [path("login/", enter), path("", screen)]
