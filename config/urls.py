from django.conf import settings
from django.db import DatabaseError, connection
from django.http import JsonResponse
from django.urls import include, path
from django.views.decorators.http import require_safe

from apps.budgets.api import api as budget_api
from apps.internal_api.access import docs_asset
from apps.internal_api.api import api


@require_safe
def healthz(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("employees/", include("apps.test_transactions.urls")),
    path("employees/costing/", include("apps.costing.urls")),
    path("employees/accounting/", include("apps.accounting.urls")),
    path("employees/permissions/", include("apps.access_control.matrix_urls")),
    path("api/v1/docs/assets/ninja/<str:asset>", docs_asset, name="internal-api-docs-asset"),
    path("api/v1/budgets/", budget_api.urls),
    path("api/v1/", api.urls),
]


if getattr(settings,"ERP_STAGING_PROGRESS_REPORTS",False):
    urlpatterns += [path("employees/progress/",include("apps.progress_reports.urls"))]


if getattr(settings, "ERP_STAGING_CLAIM_EVIDENCE", False):
    urlpatterns += [path("employees/claim-evidence/", include("apps.claim_evidence.urls"))]


if getattr(settings, "ERP_STAGING_EXPENSE_EVIDENCE", False):
    urlpatterns += [path("employees/expense-evidence/", include("apps.expense_evidence.urls"))]


if getattr(settings, "ERP_STAGING_STATEMENT_PREVIEW", False):
    urlpatterns += [path("employees/statement-preview/", include("apps.statement_preview.urls"))]


if getattr(settings,"ERP_STAGING_GOODS_RECEIPT_PREVIEW",False):
    from apps.purchasing.goods_receipt_preview import show_goods_receipt
    urlpatterns += [path("employees/purchasing/goods-receipt-preview/",show_goods_receipt,
                         name="goods_receipt_preview")]


if getattr(settings, "ERP_C01_STAGING", False):
    urlpatterns += [path("employees/projects/<uuid:project_id>/invoice-review/",
                         include("apps.purchasing.synthetic_staging_invoice.urls"))]


if getattr(settings, "ERP_DURABLE_INVOICE", False):
    urlpatterns += [path("employees/projects/<uuid:project_id>/evidence/<uuid:task>/",
                         include("apps.purchasing.durable_invoice.urls"))]

if getattr(settings, "ERP_PROCUREMENT_LAB", False):
    urlpatterns += [path("employees/projects/<uuid:project_id>/procurement/",
                         include("apps.purchasing.staging_procurement.urls"))]
