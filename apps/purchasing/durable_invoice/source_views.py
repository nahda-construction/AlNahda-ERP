from hashlib import sha256

from django.core import signing
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from .runtime import assigned, call, endpoint, upload
from .source import validate_facts
from .views import menu

SALT = "durable.source.v1"


def tasks(request, project_id):
    for task in assigned(request.user, project_id):
        source = call("source", task, request.user.pk)
        new, drafts = menu(request, task)
        yield task, source and source["reference"], new and new["facts"]["reference"], drafts


@endpoint
@require_http_methods(["GET", "POST"])
def document(request, project_id, task):
    actor = request.user.pk
    if request.method == "POST":
        post = request.POST
        if set(post) != {"csrfmiddlewaretoken", "ticket", "note"} or any(len(post.getlist(k)) != 1 for k in post):
            raise ValueError
        op = signing.loads(post["ticket"], salt=SALT, max_age=1800)
        if op["actor"] != actor or op["task"] != str(task):
            raise Http404
        body = upload(request) if op["file"] else None
        if not op["file"] and request.FILES:
            raise ValueError
        call("record", task, actor, op["action"], op["receipt"], op["expected"], post["note"].strip(),
             body, op["seen"])
        return redirect("dur-source", project_id, task)

    facts = validate_facts(call("source", task, actor))

    def operation(name, label, expected, receipt=None, file=False):
        if name in facts["actions"]:
            ticket = signing.dumps(dict(task=str(task), actor=actor, receipt=receipt, action=name,
                                        expected=expected, seen=facts["seen"], file=file), salt=SALT)
            return dict(name=name, label=label, ticket=ticket, file=file)

    order = None
    if facts["route"] == "DIRECT" and not facts["permit_id"]:
        order = operation("issue", "إصدار سند الإذن السابق", facts["purchase"], file=True)
    elif not facts["record"]:
        order = operation("record", "تسجيل الدليل", facts["purchase"], file=True)
    elif facts["route"] == "FORMAL" and not facts["authority"] and actor != facts["recorder"]:
        order = operation("approve", "اعتماد إصدار الأمر التجريبي", facts["record"])
    suffix = "_service" if facts["kind"] == "SERVICE" else ""
    for receipt in facts["receipts"]:
        key, version = receipt["receipt"], receipt["version"]
        actions = []
        if facts["authority"]:
            if receipt["status"] == "EMPTY":
                actions.append(operation("inspect"+suffix, "تسجيل أصل المحضر", facts["authority"], key, True))
            elif receipt["status"] == "RECORDED" and actor != receipt["inspector"]:
                actions.append(operation("accept"+suffix, "تثبيت قبول المحضر", version, key))
            elif receipt["status"] == "ACCEPTED":
                actions.append(operation("describe", "تسجيل وصف لاحق", version, key))
                actions.append(operation("suspend", "تعليق المحضر", version, key))
        receipt["commands"] = [a for a in actions if a]
    return render(request, "purchasing/durable_invoice_source.html", {
        "facts": facts, "project": project_id, "task": task, "order": order,
    })


@endpoint
@require_GET
def original(request, project_id, task, version, digest):
    body = call("source_pdf", task, request.user.pk, version, digest)
    if not body or sha256(body).hexdigest() != digest:
        raise Http404
    response = HttpResponse(bytes(body), content_type="application/pdf")
    response["Content-Disposition"] = "inline"
    return response
