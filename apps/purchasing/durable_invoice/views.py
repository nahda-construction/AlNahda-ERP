"""Employee-only durable rehearsal. No financial approval or match calls."""
from hashlib import sha256

from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from .invoice import presentation, submit
from .runtime import call, endpoint


def menu(request, project_id, task):
    state = call("invoice", task, request.user.pk)
    if not state:
        return None
    facts = state["history"][-1]["facts"] if state["history"] else state["facts"]
    if str(project_id) == facts["project"]:
        return state["reference"] or "إعداد فاتورة • " + facts["reference"]
    return None


@endpoint
@require_http_methods(["GET", "POST"])
def document(request, project_id, task):
    if request.method == "POST":
        if submit(request, task) in ("send", "return"):
            return redirect("test_transactions:project", project_id)
        return redirect("dur-invoice", project_id, task)
    state = call("invoice", task, request.user.pk)
    if not state:
        raise Http404
    return render(request, "purchasing/durable_invoice.html", {
        "project": project_id, "task": task, **presentation(task, request.user.pk, state),
    })


def _pdf(body, digest):
    if not body or sha256(body).hexdigest() != digest:
        raise Http404
    response = HttpResponse(bytes(body), content_type="application/pdf")
    response["Content-Disposition"] = "inline"
    return response


@endpoint
@require_GET
def original(request, project_id, task, version, digest):
    return _pdf(call("pdf", task, request.user.pk, version, digest), digest)


@endpoint
@require_GET
def proof(request, project_id, task, event, version, digest):
    return _pdf(call("proof", task, request.user.pk, event, version, digest), digest)
