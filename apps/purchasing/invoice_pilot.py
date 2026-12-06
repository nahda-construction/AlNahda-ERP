"""Browser bridge for the single, server-selected synthetic #37 payable."""
import re
from uuid import UUID

from django.conf import settings
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from apps.access_control.models import ProjectAccess
from apps.access_control.policies import is_internal_employee
from apps.accounting.services import receipt_for
from apps.projects.models import Project

from .services import approve_invoice, prepare_invoice_payable

SALT = "purchasing.synthetic-invoice-pilot"
RULE = "S2-PURCH-INVOICE-PAYABLE-01/v1"
FINGERPRINT = re.compile(r"[a-f0-9]{64}")
REASONS = {
    "ALREADY_POSTED": "قُيّدت الفاتورة من قبل. لا تُنشئ قيدًا جديدًا.",
    "APPROVAL_EVIDENCE_CHANGED": "تغيّر دليل الفاتورة منذ عرضه.",
    "ENTRY_DATE_UNAVAILABLE": "تاريخ القيد غير متاح.",
    "EXISTING_OR_AMBIGUOUS_PAYABLE": "يوجد أثر ذمة سابق أو غير محسوم.",
    "INVOICE_EVIDENCE_HELD": "أدلة الفاتورة أو الاستلام غير مكتملة.",
    "POSTING_PERIOD_UNAVAILABLE": "الفترة المحاسبية غير متاحة.",
    "STALE_SNAPSHOT": "تغيّر الدليل بعد العرض. تحقّق من الجاهزية مجددًا.",
    "RULE_EVIDENCE_CHANGED": "تغيّر الدليل المرتبط بقاعدة الفاتورة.",
}
HELD = "لم تُستوفَ شروط التجربة. راجع الأدلة أو الفترة وأعد التحقق صراحةً."


class NoAtomicResult(Exception):
    """Do not commit an approval-only response under the atomic pilot action."""


def _feedback(result):
    code = result.get("payable_blocker")
    if not code:
        reasons = result.get("reasons") or []
        code = reasons[0] if isinstance(reasons, list) and reasons else None
    return REASONS.get(code, HELD) if isinstance(code, str) else HELD


def _sign(request, project_id, invoice_id, fingerprint):
    return signing.dumps(
        [request.user.pk, str(project_id), str(invoice_id), fingerprint], salt=SALT,
    )


def _verified_fingerprint(request, project_id, invoice_id):
    try:
        token = request.POST.get("evidence", "")
        if not token or len(token) > 512:
            return None
        values = signing.loads(token, salt=SALT, max_age=1800)
    except signing.BadSignature:
        return None
    if not isinstance(values, list) or len(values) != 4:
        return None
    actor, project, invoice, fingerprint = values
    if (actor, project, invoice) != (request.user.pk, str(project_id), str(invoice_id)):
        return None
    return fingerprint if isinstance(fingerprint, str) and FINGERPRINT.fullmatch(fingerprint) else None


def _prepare(actor, invoice_id):
    # Preparation may persist matching evidence. If the configured invoice is
    # not enrolled in #37, don't commit even that matching work.
    with transaction.atomic():
        result = prepare_invoice_payable(actor, invoice_id)
        if result.get("payable_rule_version") != RULE:
            raise NoAtomicResult
        return result


def _approve(actor, invoice_id, fingerprint):
    # The shared #36 service can otherwise commit approval without a payable.
    # Verify the exact atomic response inside our transaction before committing.
    with transaction.atomic():
        result = approve_invoice(actor, invoice_id, readiness_fingerprint=fingerprint)
        if result.get("approved") is not True:
            return result, None
        approval = result.get("approval")
        try:
            receipt_id = UUID(str(result.get("receipt_id")))
            correct_invoice = isinstance(approval, dict) and UUID(str(approval.get("invoice_id"))) == invoice_id
        except (TypeError, ValueError):
            raise NoAtomicResult from None
        if not correct_invoice:
            raise NoAtomicResult
        return result, receipt_id


def _is_fixture_database():
    # No application-table privileges are needed to verify the runtime
    # connection against the owner-provisioned disposable database identity.
    db = settings.DATABASES["default"]
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT current_database(), current_user, host(inet_server_addr()), inet_server_port(),
                   oid, current_setting('server_version_num')::int
            FROM pg_database WHERE datname = current_database()
        """)
        name, user, host, port, oid, version = cursor.fetchone()
    return (name, user, host, port, oid, version // 10000) == (
        db["NAME"], db["USER"], "127.0.0.1", int(db["PORT"]),
        settings.ERP_INVOICE_PILOT_DB_OID, 18,
    )


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def invoice_pilot(request):
    project_id = getattr(settings, "ERP_INVOICE_PILOT_PROJECT", None)
    invoice_id = getattr(settings, "ERP_INVOICE_PILOT_INVOICE", None)
    if not (project_id and invoice_id and _is_fixture_database() and is_internal_employee(request.user)):
        raise Http404
    membership = ProjectAccess.objects.filter(
        project_id=project_id, project__status=Project.Status.ACTIVE,
        user_id=request.user.pk, active=True,
        role__in=(ProjectAccess.Role.OPERATOR, ProjectAccess.Role.MANAGER),
    ).values_list("role", flat=True).first()
    if not membership:
        raise Http404
    is_manager = membership == ProjectAccess.Role.MANAGER
    result = {"is_manager": is_manager}
    status = 200
    if request.method == "POST":
        if request.GET or (set(request.POST) - {"action", "csrfmiddlewaretoken", "evidence"}):
            raise Http404
        action = request.POST.get("action")
        if action == "prepare":
            try:
                readiness = _prepare(request.user, invoice_id)
            except PermissionDenied:
                raise Http404 from None
            except (NoAtomicResult, ValidationError):
                readiness = {}
            result["checks"] = [
                {"number": line["number"], "matched": line.get("current_reason") == "MATCHED"}
                for line in readiness.get("lines", [])
                if isinstance(line, dict) and type(line.get("number")) is int
            ]
            fingerprint = readiness.get("fingerprint")
            if readiness.get("ready") is True and isinstance(fingerprint, str) and FINGERPRINT.fullmatch(fingerprint):
                result["feedback"] = "أدلة العينة مستوفاة للعرض الحالي."
                if is_manager:
                    result["evidence"] = _sign(request, project_id, invoice_id, fingerprint)
            else:
                result["feedback"] = _feedback(readiness)
        elif action == "approve" and is_manager:
            fingerprint = _verified_fingerprint(request, project_id, invoice_id)
            if not fingerprint:
                return render(request, "purchasing/invoice_pilot.html", result | {"feedback": HELD}, status=400)
            try:
                approval, receipt = _approve(request.user, invoice_id, fingerprint)
            except PermissionDenied:
                raise Http404 from None
            except (NoAtomicResult, ValidationError):
                approval, receipt = {}, None
            if receipt:
                result["posted"] = True
                # The SQL service supplies the positive atomic proof. Viewing
                # the receipt identifier is a separate existing ACC_VIEW check.
                try:
                    visible = receipt_for(request.user, receipt)
                except PermissionDenied:
                    visible = None
                if visible:
                    result["receipt_id"] = receipt
            else:
                result["feedback"] = _feedback(approval)
                status = 409
        else:
            raise Http404
    return render(request, "purchasing/invoice_pilot.html", result, status=status)
