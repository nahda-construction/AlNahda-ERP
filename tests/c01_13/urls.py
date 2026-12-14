"""Second, loopback-only phase. The original writers are stopped before this process starts."""

import json
from uuid import UUID, uuid4

from django.conf import settings
from django.db import DatabaseError, connection
from django.http import Http404
from django.template import engines
from django.template.response import TemplateResponse
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from config.urls import urlpatterns as base

PAGE = """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<title>اعتماد فاتورة المورد</title><h1>مختبر فاتورة المورد</h1>
{% if hold %}<p id="hold">معلّقة · {{hold}} · {{explanation}} {{reference}}</p>
{% if known %}<p id="known">التزام معلوم للمراجعة {{known}} EGP دون إثبات مقابل أو إبراء</p>{% endif %}
{% else %}
<h2>{{reference}} · {{amount}} {{rule.currency}}</h2>
<p>المورد {{rule.supplier}} · المشروع {{rule.project}} · {{rule.company}}</p>
<p>النسخة {{revision}} · بصمة الأصل {{original}}</p>
<p>المعد {{witness.maker}} · المراجع {{reviewer}} · المدير {{actor}}</p>
<p>قاعدة {{rule.scenario}} · {{rule.version}} · {{rule.booked}} · الاستحقاق {{rule.due}}</p>
<p>الضريبة {{witness.tax}} · {{witness.proof}}</p>
{% for line in lines %}<p>{{line.line}} {{line.row}} · {{line.quantity}} × {{line.price}}</p>{% endfor %}
{% for line in rule.basis.rows %}{% for r in line.receipts %}<p>{{r.reference}} · {{r.version}} · {{r.digest}}</p>{% endfor %}{% endfor %}
{% if receipt %}<p id="receipt">{{receipt}}</p><p>تطابق المعد والمعتمد {{same|yesno:"نعم,لا"}}</p>
{% else %}<form method="post">{% csrf_token %}<input type="hidden" name="seal" value="{{seal}}">
<input type="hidden" name="key" value="{{key}}"><button>اعتماد وإثبات الذمة المختبرية</button></form>{% endif %}
{% endif %}</html>"""


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def approve(request, task, invoice):
    if (
        not request.user.is_authenticated
        or request.get_host().split(":")[0] not in settings.ERP_INTERNAL_HOSTS
    ):
        raise Http404
    seal = key = None
    try:
        if request.method == "POST":
            if set(request.POST) != {"csrfmiddlewaretoken", "seal", "key"}:
                raise Http404
            seal, key = request.POST["seal"], UUID(request.POST["key"])
        with connection.cursor() as cursor:
            cursor.execute("SELECT d.ready(%s)", [json.dumps(settings.LAB_BINDING)])
            if not cursor.fetchone()[0]:
                raise Http404
            cursor.execute(
                "SELECT b2.convert(%s,%s,%s,%s,%s)",
                [task, request.user.pk, invoice, seal, key],
            )
            data = json.loads(cursor.fetchone()[0])
    except (DatabaseError, ValueError) as error:
        raise Http404 from error
    data["explanation"] = {
        "PST-004": "لا استلام غير مفوتر مطابق",
        "PST-026": "دفع المالك لا يثبت الإبراء",
        "OWNER_ONLY": "المالك ملتزم ويدفع",
        "AGENCY_ONLY": "وكالة دون دين على الشركة",
        "RECOVERY_UNKNOWN": "حق الاسترداد غير مؤيد",
        "PREPARER_UNPROVEN": "لم يثبت معد النسخة",
        "PERIOD": "الفترة مغلقة",
        "RULE_OR_TAX": "قاعدة أو ضريبة غير مثبتة",
        "COVERED": "تجاوز التغطية المتبقية",
        "PRIOR_COVERAGE": "تداخل يحتاج مراجعة",
        "NET": "صافي غير مطابق",
    }.get(data.get("hold"), "راجع المصدر والإصدار")
    return TemplateResponse(
        request,
        engines["django"].from_string(PAGE),
        data | {"key": uuid4()},
        status=409 if seal is not None and "hold" in data else 200,
    )


urlpatterns = [path("employees/b2/<uuid:task>/<uuid:invoice>/", approve), *base]
