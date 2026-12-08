"""Never create, substitute, or destroy a database as part of test startup."""
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import connections
from django.test.runner import DiscoverRunner

from tests.accounting_source_review_preflight import require_commissioned


class CommissionedSourceReviewRunner(DiscoverRunner):
    def setup_databases(self, **kwargs):
        if not self.keepdb or self.parallel != 1 or set(connections) != {"default"}:
            raise ImproperlyConfigured("Use the commissioned database with --keepdb and one worker")
        db = connections["default"].settings_dict
        scope = settings.ERP_ACCOUNTING_SOURCE_REVIEW_TEST_SCOPE
        require_commissioned(db, scope)
        if db["TEST"]["NAME"] != scope[0]:
            raise ImproperlyConfigured("Test database substitution is prohibited")

        def use_existing(*args, **kwargs):
            # Django must never provision a replacement, even if a concurrent action
            # removed the confirmed database. The next connection then fails closed.
            require_commissioned(db, scope)

        with patch.object(connections["default"].creation, "_create_test_db", use_existing):
            return super().setup_databases(**kwargs)
