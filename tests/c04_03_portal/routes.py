"""The existing owner URLconf plus a title filter in this lab process only."""
from django.http import Http404
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from apps.progress_reports.owner_views import _gate, _owner_not_found, _read
from config.owner_urls import urlpatterns as owner_routes


class OwnerLab:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(request, "urlconf", None) == "config.owner_urls":
            request.urlconf = __name__
        return self.get_response(request)


@never_cache
@_owner_not_found
@require_POST
@csrf_protect
def search(request):
    _gate(request)
    if not request.user.is_authenticated:
        raise Http404
    if (request.FILES or set(request.POST) - {"q", "csrfmiddlewaretoken"}
            or len(request.POST.getlist("q")) != 1 or len(request.POST["q"]) > 120):
        raise Http404
    query = request.POST["q"].strip().casefold()
    # Re-read the caller's positive list on every submission. Never query the draft
    # or the detail endpoint, even when no title matches.
    matches = [{"id": row["id"], "title": row["title"]} for row in _read(request)
               if query in row["title"].casefold()]
    return render(request, "progress_reports/results.html", {"reports": matches})


urlpatterns = [path("reports/search/", search, name="portal-search"), *owner_routes]
