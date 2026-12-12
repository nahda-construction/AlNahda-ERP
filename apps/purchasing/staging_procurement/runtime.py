"""Disposable Staging only. Authentication and #151 reads stay on default."""
import json
import os
from uuid import UUID

from django.conf import settings
from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.db import connections, DatabaseError
from django.http import Http404

from apps.purchasing.durable_invoice.runtime import binding
from apps.test_transactions.storage import PrivatePDFUploadHandler


def scope(config):
    try:
        if not config["ERP_DURABLE_INVOICE"]:
            raise ValueError
        reader = binding(config)
        signed = signing.loads(os.environ["ERP_PROCUREMENT_SCOPE"], salt="procurement.v1",
                               key=config["SECRET_KEY"], max_age=3600, fallback_keys=[])
        project = str(UUID(signed["project"]))
        if signed != reader | {"role": "p11_web", "project": project}:
            raise ValueError
        return signed
    except (KeyError, ValueError, TypeError, AttributeError, signing.BadSignature):
        raise ImproperlyConfigured("Isolated procurement scope required.") from None


def writer_database(config):
    signed = scope(config)
    password = os.environ.get("ERP_PROCUREMENT_PASSWORD")
    if not password:
        raise ImproperlyConfigured("Missing lab writer.")
    return dict(config["DATABASES"]["default"], USER=signed["role"], PASSWORD=password)


def invoke(request, project_id, operation, *args):
    if not request.user.is_authenticated or operation not in {"read", "act", "pdf"}:
        raise Http404
    config = {k: getattr(settings, k) for k in (
        "ERP_DURABLE_INVOICE", "SECRET_KEY", "DATABASES", "ROOT_URLCONF",
        "ERP_INTERNAL_HOSTS", "ERP_OWNER_HOSTS", "ERP_PRIVATE_ROOT")}
    try:
        signed = scope(config)
    except ImproperlyConfigured:
        raise Http404 from None
    if signed["project"] != str(project_id):
        raise Http404
    params = [json.dumps(signed), request.user.pk, *args]
    with connections["procurement"].cursor() as cur:
        cur.execute(f"SELECT p11.{operation}({','.join(['%s'] * len(params))})", params)
        value = cur.fetchone()[0]
    if operation == "read" and isinstance(value, str):
        return json.loads(value)
    return value


def documents(request, project_id):
    try:
        return invoke(request, project_id, "read") or []
    except (Http404, DatabaseError):
        return []


class Upload:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.method == "POST" and request.resolver_match.url_name == "proc-request":
            scopes = documents(request, view_kwargs["project_id"])
            if not any(s["id"] == str(view_kwargs["case"]) for s in scopes):
                raise Http404
            # TransactionRequestMiddleware owns cleanup, also for rejected POSTs.
            request.private_pdf_upload = PrivatePDFUploadHandler(request)
            request.upload_handlers = [request.private_pdf_upload]
