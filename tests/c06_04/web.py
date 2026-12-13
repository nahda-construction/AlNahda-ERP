"""Loopback-only browser entry points for synthetic reconciliation evidence."""

from io import BytesIO

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.signals import user_logged_in
from django.contrib.auth.views import LoginView, LogoutView
from django.core.files.uploadhandler import FileUploadHandler, StopUpload
from django.http import FileResponse, HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import path, re_path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from . import service


# Authentication changes the lab session only. The web role cannot update auth_user.
user_logged_in.disconnect(dispatch_uid="update_last_login")


class LimitArtifactUpload(FileUploadHandler):
    def receive_data_chunk(self, raw_data, start):
        if start + len(raw_data) > settings.C604_ARTIFACT_MAX_BYTES:
            raise StopUpload(connection_reset=True)
        return raw_data

    def file_complete(self, file_size):
        return None


def require_loopback(get_response):
    def middleware(request):
        if settings.C604_SETUP or request.META.get("REMOTE_ADDR") != "127.0.0.1":
            return HttpResponseForbidden("المختبر غير متاح.")
        request.get_host()
        return get_response(request)

    return middleware


def denied():
    return HttpResponseForbidden("الدليل غير متاح لهذا الحساب.")


def conflict(error):
    return HttpResponse(str(error), status=409, content_type="text/plain; charset=utf-8")


@never_cache
@login_required
@require_safe
def index(request):
    try:
        data = service.overview(request.user.get_username())
    except service.Denied:
        return denied()
    return render(request, "page.html", data)


@never_cache
@login_required
@require_POST
def ingest(request):
    artifact = request.FILES.get("artifact")
    if artifact is None or not 0 < artifact.size <= settings.C604_ARTIFACT_MAX_BYTES:
        return HttpResponse("يلزم ملف مختبري بالحجم المسموح.", status=400, content_type="text/plain")
    try:
        service.ingest(request.user.get_username(), artifact.name, artifact.read(), request.POST.get("reason", ""))
    except service.Denied:
        return denied()
    except service.Conflict as error:
        return conflict(error)
    return redirect("c604-index")


@never_cache
@login_required
@require_POST
def check_step(request, code):
    try:
        service.check_step(request.user.get_username(), code, request.POST.get("expected_state", ""),
                           request.POST.get("expected_proof", ""))
    except service.Denied:
        return denied()
    except service.Conflict as error:
        return conflict(error)
    return redirect("c604-index")


@never_cache
@login_required
@require_safe
def archive(request, digest):
    try:
        name, data = service.archive(request.user.get_username(), digest)
    except service.Denied:
        return denied()
    except service.Conflict as error:
        return conflict(error)
    return FileResponse(BytesIO(bytes(data)), as_attachment=True, filename=name)


urlpatterns = [
    path("", index, name="c604-index"),
    path("login/", LoginView.as_view(template_name="page.html"), name="c604-login"),
    path("logout/", LogoutView.as_view(), name="c604-logout"),
    path("import/", ingest, name="c604-import"),
    re_path(r"^check/(?P<code>[A-Za-z0-9_-]+)/$", check_step, name="c604-check"),
    re_path(r"^archive/(?P<digest>[a-f0-9]{64})/$", archive, name="c604-archive"),
]
