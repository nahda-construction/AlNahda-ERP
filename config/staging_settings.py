import os

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.validators import DomainNameValidator

from .settings import *


def _staging_host(name):
    value = os.environ.get(name, "").lower()
    try:
        DomainNameValidator(accept_idna=False)(value)
    except ValidationError:
        raise ImproperlyConfigured(f"{name} requires an exact DNS name.") from None
    if value.endswith("."):
        raise ImproperlyConfigured(f"{name} requires a DNS name without a trailing dot.")
    return value


ERP_INTERNAL_HOSTS = (_staging_host("ERP_STAGING_INTERNAL_HOST"),)
ERP_OWNER_HOSTS = (_staging_host("ERP_STAGING_OWNER_HOST"),)
if ERP_INTERNAL_HOSTS == ERP_OWNER_HOSTS:
    raise ImproperlyConfigured("Staging staff and owner hosts must be distinct.")

ALLOWED_HOSTS = [*ERP_INTERNAL_HOSTS, *ERP_OWNER_HOSTS]
USE_X_FORWARDED_HOST = False
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_DOMAIN = None
CSRF_COOKIE_DOMAIN = None
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
CSRF_TRUSTED_ORIGINS = []


# No route is exposed by the ordinary application; only this explicit isolated
# staging configuration may opt in. Production staging names cannot match.
ERP_STAGING_PROGRESS_REPORTS = os.environ.get("ERP_STAGING_PROGRESS_REPORTS") == "1"
if ERP_STAGING_PROGRESS_REPORTS:
    import re
    from django.core import signing

    _progress_db = DATABASES["default"]
    try:
        _progress_scope = signing.loads(os.environ["ERP_STAGING_PROGRESS_SCOPE"],key=SECRET_KEY,
            salt="erp.progress-drafts.synthetic",max_age=3600,fallback_keys=[])
        ERP_STAGING_PROGRESS_OID = int(_progress_scope["oid"])
        if not (
            ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
            and _progress_db["HOST"] == "127.0.0.1"
            and re.fullmatch(r"erp_progress_stage_[a-f0-9]{12}",_progress_db["NAME"])
            and re.fullmatch(r"erp_progress_[a-f0-9]{10}",_progress_db["USER"])
            and ERP_STAGING_PROGRESS_OID > 0
            and (_progress_scope["name"],_progress_scope["role"]) == (_progress_db["NAME"],_progress_db["USER"])
        ):
            raise ValueError
    except (KeyError,TypeError,ValueError,signing.BadSignature) as exc:
        raise ImproperlyConfigured("Use only the signed synthetic internal progress staging fixture.") from exc


ERP_STAGING_PROGRESS_OWNER_PROJECTION = os.environ.get("ERP_STAGING_PROGRESS_OWNER_PROJECTION") == "1"
if ERP_STAGING_PROGRESS_OWNER_PROJECTION and (
    not ERP_STAGING_PROGRESS_REPORTS or ERP_OWNER_HOSTS != ("owner-progress.localhost",)
):
    raise ImproperlyConfigured("Use only the signed synthetic loopback progress owner fixture.")


ERP_STAGING_CLAIM_EVIDENCE = os.environ.get("ERP_STAGING_CLAIM_EVIDENCE") == "1"
if ERP_STAGING_CLAIM_EVIDENCE:
    import re
    from django.core import signing

    _claim_db = DATABASES["default"]
    try:
        _claim_scope = signing.loads(os.environ["ERP_STAGING_CLAIM_EVIDENCE_SCOPE"], key=SECRET_KEY,
            salt="erp.claim-evidence.synthetic", max_age=3600, fallback_keys=[])
        ERP_STAGING_CLAIM_EVIDENCE_OID = int(_claim_scope["oid"])
        if not (
            ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
            and _claim_db["HOST"] == "127.0.0.1"
            and re.fullmatch(r"erp_claim_stage_[a-f0-9]{12}", _claim_db["NAME"])
            and re.fullmatch(r"erp_claim_[a-f0-9]{10}", _claim_db["USER"])
            and ERP_STAGING_CLAIM_EVIDENCE_OID > 0
            and (_claim_scope["name"], _claim_scope["role"]) == (_claim_db["NAME"], _claim_db["USER"])
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, signing.BadSignature) as exc:
        raise ImproperlyConfigured("Use only the signed synthetic claim evidence fixture.") from exc


ERP_STAGING_EXPENSE_EVIDENCE = os.environ.get("ERP_STAGING_EXPENSE_EVIDENCE") == "1"
if ERP_STAGING_EXPENSE_EVIDENCE:
    import re
    from django.core import signing

    _expense_db = DATABASES["default"]
    try:
        _expense_scope = signing.loads(os.environ["ERP_STAGING_EXPENSE_EVIDENCE_SCOPE"], key=SECRET_KEY,
            salt="erp.expense-evidence.synthetic", max_age=3600, fallback_keys=[])
        ERP_STAGING_EXPENSE_EVIDENCE_OID = int(_expense_scope["oid"])
        if not (
            ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
            and _expense_db["HOST"] == "127.0.0.1"
            and re.fullmatch(r"erp_expense_stage_[a-f0-9]{12}", _expense_db["NAME"])
            and re.fullmatch(r"erp_expense_[a-f0-9]{10}", _expense_db["USER"])
            and ERP_STAGING_EXPENSE_EVIDENCE_OID > 0
            and (_expense_scope["name"], _expense_scope["role"]) == (_expense_db["NAME"], _expense_db["USER"])
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, signing.BadSignature) as exc:
        raise ImproperlyConfigured("Use only the signed synthetic expense evidence fixture.") from exc


ERP_STAGING_STATEMENT_PREVIEW = os.environ.get("ERP_STAGING_STATEMENT_PREVIEW") == "1"
if ERP_STAGING_STATEMENT_PREVIEW:
    import re
    from uuid import UUID
    from django.core import signing
    from apps.statement_preview.fixtures import PROJECT

    _stmt_db = DATABASES["default"]
    try:
        ERP_STAGING_STATEMENT_PREVIEW_TOKEN = os.environ["ERP_STAGING_STATEMENT_PREVIEW_SCOPE"]
        _stmt_scope = signing.loads(ERP_STAGING_STATEMENT_PREVIEW_TOKEN, key=SECRET_KEY,
            salt="erp.statement-preview.synthetic", max_age=3600, fallback_keys=[])
        ERP_STAGING_STATEMENT_PREVIEW_OID = int(_stmt_scope["oid"])
        ERP_STAGING_STATEMENT_PREVIEW_ACCOUNTANT = int(_stmt_scope["accountant_id"])
        ERP_STAGING_STATEMENT_PREVIEW_PROJECT = UUID(_stmt_scope["project_id"])
        if not (
            ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
            and _stmt_db["HOST"] == "127.0.0.1"
            and re.fullmatch(r"erp_stmt_stage_[a-f0-9]{12}", _stmt_db["NAME"])
            and re.fullmatch(r"erp_stmt_[a-f0-9]{10}", _stmt_db["USER"])
            and ERP_STAGING_STATEMENT_PREVIEW_OID > 0 and ERP_STAGING_STATEMENT_PREVIEW_ACCOUNTANT > 0
            and ERP_STAGING_STATEMENT_PREVIEW_PROJECT == PROJECT
            and (_stmt_scope["name"], _stmt_scope["role"]) == (_stmt_db["NAME"], _stmt_db["USER"])
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError, signing.BadSignature) as exc:
        raise ImproperlyConfigured("Use only the signed synthetic statement preview fixture.") from exc


ERP_STAGING_GOODS_RECEIPT_PREVIEW = os.environ.get("ERP_STAGING_GOODS_RECEIPT_PREVIEW") == "1"
if ERP_STAGING_GOODS_RECEIPT_PREVIEW:
    import re
    from django.core import signing

    _goods_db = DATABASES["default"]
    try:
        ERP_STAGING_GOODS_RECEIPT_TOKEN = os.environ["ERP_STAGING_GOODS_RECEIPT_SCOPE"]
        _goods_scope = signing.loads(ERP_STAGING_GOODS_RECEIPT_TOKEN, key=SECRET_KEY,
            salt="erp.goods-receipt-preview.synthetic", max_age=1800, fallback_keys=[])
        if not (
            ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
            and _goods_db["HOST"] == "127.0.0.1"
            and re.fullmatch(r"test_erp_goodswitness_[a-f0-9]{12}", _goods_db["NAME"])
            and re.fullmatch(r"erp_goodsread_[a-f0-9]{10}", _goods_db["USER"])
            and int(_goods_scope["oid"]) > 0 and int(_goods_scope["employee"]) > 0
            and (_goods_scope["database"],_goods_scope["role"],_goods_scope["port"])
                == (_goods_db["NAME"],_goods_db["USER"],int(_goods_db["PORT"]))
        ):
            raise ValueError
    except (KeyError,TypeError,ValueError,signing.BadSignature) as exc:
        raise ImproperlyConfigured("Use only the signed synthetic GOODS receiving preview.") from exc


ERP_C01_STAGING = os.environ.get("ERP_C01_STAGING") == "1"
if ERP_C01_STAGING:
    from apps.purchasing.synthetic_staging_invoice.runtime import validate
    if any(value is True for name, value in globals().items() if name.startswith("ERP_STAGING_")):
        raise ImproperlyConfigured("C01 requires a dedicated Staging profile.")
    validate(globals())
    MIDDLEWARE = ["apps.purchasing.synthetic_staging_invoice.runtime.Admission", *MIDDLEWARE]


ERP_DURABLE_INVOICE = os.environ.get("ERP_DURABLE_INVOICE") == "1"
if ERP_DURABLE_INVOICE:
    from apps.purchasing.durable_invoice.runtime import binding
    if ERP_C01_STAGING or any(v is True for k, v in globals().items() if k.startswith("ERP_STAGING_")):
        raise ImproperlyConfigured("Dedicated invoice rehearsal required.")
    binding(globals())
    MIDDLEWARE = ["apps.purchasing.durable_invoice.runtime.Guard", *MIDDLEWARE]


ERP_PROCUREMENT_LAB = os.environ.get("ERP_PROCUREMENT_LAB") == "1"
if ERP_PROCUREMENT_LAB:
    from apps.purchasing.staging_procurement.runtime import writer_database

    DATABASES["procurement"] = writer_database(globals())
    MIDDLEWARE = ["apps.purchasing.staging_procurement.runtime.Upload", *MIDDLEWARE]


ERP_ADAPTIVE_INVOICE = os.environ.get("ERP_ADAPTIVE_INVOICE") == "1"
if ERP_ADAPTIVE_INVOICE and not ERP_DURABLE_INVOICE:
    raise ImproperlyConfigured("Adaptive invoice requires the isolated durable invoice profile.")
