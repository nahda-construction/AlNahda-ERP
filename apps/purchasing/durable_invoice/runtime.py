"""Connection attestation and bounded private uploads for the isolated Staging profile."""
from functools import wraps
import json
import os
import re
from uuid import UUID

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import DatabaseError, connection, transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseNotFound
from django.views.decorators.cache import never_cache

from apps.test_transactions import storage


def binding(config):
    try:
        db = config["DATABASES"]["default"]
        scope = signing.loads(os.environ["ERP_DURABLE_SCOPE"], key=config["SECRET_KEY"],
                              salt="durable.c01.v1", max_age=3600, fallback_keys=[])
        if not (os.environ.get("DJANGO_SETTINGS_MODULE") == "config.staging_settings"
                and config["ROOT_URLCONF"] == "config.urls"
                and config["ERP_INTERNAL_HOSTS"] == ("staff-progress.localhost",)
                and config["ERP_OWNER_HOSTS"] == ("owner-progress.localhost",)
                and db["HOST"] == "127.0.0.1" and int(db["PORT"]) == 5432
                and db["USER"] == scope["role"] == "d_web" and db["NAME"] == scope["database"]
                and re.fullmatch(r"erp_durable_[0-9a-f]{12}", db["NAME"])
                and int(scope["oid"]) > 0 and str(UUID(scope["nonce"])) == scope["nonce"]
                and config["ERP_PRIVATE_ROOT"]):
            raise ValueError
        return scope
    except (KeyError, ValueError, TypeError, AttributeError, signing.BadSignature):
        raise ImproperlyConfigured("Disposable local C01 database required.") from None


def call(name, *args):
    if name not in {"ready", "source", "record", "source_pdf", "invoices", "invoice", "act", "pdf", "proof"}:
        raise ValueError
    values = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in args]
    with connection.cursor() as cur:
        cur.execute(f"SELECT d.{name}({','.join(['%s']*len(values))})", values)
        result = cur.fetchone()[0]
    return json.loads(result) if isinstance(result, str) and name in ("source", "invoices", "invoice") else result


def assigned(actor, project_id):
    with connection.cursor() as cur:
        cur.execute("SELECT d.tasks(%s,%s)", [project_id, actor.pk])
        return [row[0] for row in cur.fetchall()]


class Guard:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            scope = binding({key: getattr(settings, key) for key in (
                "SECRET_KEY", "DATABASES", "ERP_PRIVATE_ROOT", "ROOT_URLCONF", "ERP_INTERNAL_HOSTS", "ERP_OWNER_HOSTS")})
            if not call("ready", scope):
                return HttpResponseNotFound()
        except (DatabaseError, ImproperlyConfigured):
            return HttpResponseNotFound()
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.method == "POST" and request.resolver_match.url_name in ("dur-source", "dur-invoice", "dur-draft"):
            if not request.user.is_authenticated or view_kwargs["task"] not in assigned(
                    request.user, view_kwargs["project_id"]):
                raise Http404
            # Existing TransactionRequestMiddleware closes this handler on every response.
            request.private_pdf_upload = storage.PrivatePDFUploadHandler(request)
            request.upload_handlers = [request.private_pdf_upload]


def upload(request):
    if set(request.FILES) != {"pdf"} or request.private_pdf_upload.error:
        raise ValueError
    with storage.stage_pdf(request.FILES["pdf"]) as staged:
        staged.temporary.stream.seek(0)
        return staged.temporary.stream.read()


def endpoint(view):
    @never_cache
    @login_required
    @wraps(view)
    def checked(request, project_id, task, **kwargs):
        try:
            with transaction.atomic():
                if task not in assigned(request.user, project_id):
                    raise Http404
                if request.method == "POST" and request.private_pdf_upload.error:
                    raise ValueError
                return view(request, project_id, task, **kwargs)
        except (KeyError, ValueError, ValidationError, signing.BadSignature, storage.PrivateStorageError):
            return HttpResponseBadRequest("تعذر قراءة بيانات الطلب.")
        except DatabaseError as error:
            code = getattr(error.__cause__, "sqlstate", None)
            if code == "42501":
                raise Http404 from None
            if code in ("23505", "23514", "40001", "22023", "22003"):
                return HttpResponse("تعذر حفظ الطلب. راجع المرجع والنسخة الحالية.", status=409)
            raise
    return checked
