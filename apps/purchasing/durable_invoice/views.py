"""Employee-only durable rehearsal. No financial approval or match calls."""
from hashlib import sha256

from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from .invoice import presentation, submit
from .runtime import call, endpoint


def menu(request, task):
    actor = request.user.pk
    return call("invoice", task, actor, None), call("invoices", task, actor)


@endpoint
@require_http_methods(["GET", "POST"])
def document(request, project_id, task, invoice=None):
    if request.method == "POST":
        action, saved = submit(request, task, invoice)
        if action in ("send", "return"):
            return redirect("test_transactions:project", project_id)
        return redirect("dur-draft", project_id, task, saved)
    state = call("invoice", task, request.user.pk, invoice)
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
