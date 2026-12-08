"""Test runner settings only; never mount the ordinary ERP feature here."""
import os
import re

from django.core.exceptions import ImproperlyConfigured
from config.settings import *  # noqa: F403

name = os.environ.get("ERP_ACCOUNTING_SOURCE_REVIEW_TEST_DB", "")
db = DATABASES["default"]  # noqa: F405
if not re.fullmatch(r"erp_accounting_source_[a-f0-9]{12}", name) or db["HOST"] != "127.0.0.1":
    raise ImproperlyConfigured("Dedicated accounting source-review PostgreSQL loopback lab required")
db["TEST"] = {"NAME": name}

owner = os.environ.get("ERP_ACCOUNTING_SOURCE_REVIEW_TEST_OWNER", "")
try:
    db_oid = int(os.environ["ERP_ACCOUNTING_SOURCE_REVIEW_TEST_DB_OID"])
    owner_oid = int(os.environ["ERP_ACCOUNTING_SOURCE_REVIEW_TEST_OWNER_OID"])
except (KeyError, ValueError):
    raise ImproperlyConfigured("Explicit database and owner OIDs required") from None
if owner != db["USER"] or not re.fullmatch(r"acct_nav_owner_[a-f0-9]{10}", owner):
    raise ImproperlyConfigured("Dedicated installer role must match the test profile")
ERP_ACCOUNTING_SOURCE_REVIEW_TEST_SCOPE = (name, db_oid, owner, owner_oid)

if db["NAME"] != name:
    raise ImproperlyConfigured("POSTGRES_DB must be the precommissioned database")
from tests.accounting_source_review_preflight import require_commissioned
require_commissioned(db, ERP_ACCOUNTING_SOURCE_REVIEW_TEST_SCOPE)
TEST_RUNNER = "tests.accounting_source_review_runner.CommissionedSourceReviewRunner"
