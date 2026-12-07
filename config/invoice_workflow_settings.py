"""An opt-in, single-policy synthetic workflow; absent from ordinary settings."""
import os
import re

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .invoice_entry_settings import *

try:
    if not re.fullmatch(r"erp_invoice_entry_policy_[a-f0-9]{12}", database["NAME"]):
        raise ValueError("Invoice workflow requires its dedicated database.")
    policy = signing.loads(os.environ["ERP_INVOICE_WORKFLOW_SCOPE"], key=SECRET_KEY,
                           salt="erp.synthetic-invoice-workflow", max_age=3600, fallback_keys=[])
    if (policy["project"], policy["database"], policy["role"], policy["oid"]) != (
        str(ERP_INVOICE_ENTRY_PROJECT), database["NAME"], database["USER"], ERP_INVOICE_ENTRY_DB_OID,
    ):
        raise ValueError("The configured policy does not match the browser runtime scope.")
    ERP_INVOICE_WORKFLOW_POLICY = int(policy["id"])
    if ERP_INVOICE_WORKFLOW_POLICY < 1:
        raise ValueError("The invoice workflow needs an explicit policy.")
except (KeyError, ValueError, TypeError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Use the dedicated synthetic invoice workflow provisioner.") from exc

ROOT_URLCONF = "config.invoice_workflow_urls"
LOGIN_REDIRECT_URL = "invoice_workflow_landing"
