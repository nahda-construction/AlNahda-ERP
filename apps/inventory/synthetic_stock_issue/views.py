from decimal import Decimal
from uuid import uuid4

import psycopg
from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from apps.inventory.models import StockIssue, StockLocationBalance
from apps.inventory.services import InsufficientStock, approve_stock_issue
from .scope import access, lookup, scoped_issues, writer

PAGE = "inventory/su.html"


class Draft(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput)
    node = forms.TypedChoiceField(label="بند التنفيذ")
    first = forms.ChoiceField(label="الصنف الأول وموقعه")
    qty = forms.DecimalField(label="الكمية", min_value=Decimal("0.0001"), max_digits=14, decimal_places=4)
    second = forms.ChoiceField(label="الصنف الثاني وموقعه", required=False)
    extra = forms.DecimalField(label="الكمية الثانية", min_value=Decimal("0.0001"), max_digits=14,
                               decimal_places=4, required=False)

    def __init__(self, ctx, data):
        super().__init__(data, initial={"key": uuid4()})
        node = ctx["node"]
        self.fields["node"].choices = [(str(node.pk), f"{node.code} • {node.name}")]
        choices = [(str(b.pk), f"{b.pool.material.code} • {b.pool.material.name} • {b.warehouse.name}"
                    f" • المتاح {b.quantity} {b.pool.material.base_unit}") for b in ctx["balances"].values()]
        self.fields["first"].choices = choices
        self.fields["second"].choices = [("", "دون سطر ثانٍ"), *choices]

    def clean(self):
        data = super().clean()
        if bool(data.get("second")) != (data.get("extra") is not None):
            raise ValidationError("اختر الصنف الثاني وأدخل كميته معًا.")
        return data


def valid_fields(request, fields):
    if request.FILES or any(k not in {*fields, "csrfmiddlewaretoken"} or len(v) != 1
                            for k, v in request.POST.lists()):
        raise Http404


@never_cache
@login_required
@require_GET
def index(request, project_id):
    ctx = access(request.user, project_id)
    return render(request, PAGE, dict(ctx, issues=list(scoped_issues(ctx))))


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def create(request, project_id):
    ctx = access(request.user, project_id)
    if ctx["manager"]:
        raise Http404
    form = Draft(ctx, request.POST if request.method == "POST" else None)
    valid_fields(request, form.fields)
    status = 200
    if form.is_bound:
        status = 400
        if form.is_valid():
            d = form.cleaned_data
            ids, amounts = [d["first"]], [d["qty"]]
            if d["second"]:
                ids.append(d["second"])
                amounts.append(d["extra"])
            try:
                with writer() as cursor:
                    cursor.execute("""
                        SELECT public.su_draft(%s,%s::jsonb,%s,%s,%s,%s,%s::uuid[],%s::numeric[])
                    """, [settings.SU_SCOPE["nonce"], settings.SU_SCOPE["pins_json"],
                          request.user.pk, project_id, ctx["node"].pk,
                          d["key"], ids, amounts])
                    pk, = cursor.fetchone()
            except psycopg.errors.InsufficientPrivilege:
                raise Http404 from None
            except psycopg.errors.UniqueViolation:
                return HttpResponse("سبق استخدام مفتاح الطلب بقيم مختلفة.", status=409)
            except psycopg.errors.CheckViolation:
                form.add_error(None, "مجموع الكمية المطلوبة للصنف في الموقع يتجاوز المتاح. راجع الرصيد الحالي.")
                status = 409
            else:
                return redirect("su-detail", project_id, pk)
    return render(request, PAGE, dict(ctx, form=form), status=status)


@transaction.atomic
def decide(actor, project_id, issue_id):
    ctx = access(actor, project_id)
    if not ctx["manager"]:
        raise Http404
    lookup(ctx, issue_id)
    # Same header-first ordering as #13. Lock the whole two-balance lab set
    # in UUID order, so the subsequent scope fence never upgrades in reverse.
    if not StockIssue.objects.filter(pk=issue_id, project_id=project_id).select_for_update().first():
        raise Http404
    list(StockLocationBalance.objects.filter(pk__in=ctx["balances"]).order_by("pk").select_for_update())
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.su_fence()")
    locked = access(actor, project_id)
    lookup(locked, issue_id)
    return approve_stock_issue(actor=actor, project_id=project_id, issue_id=issue_id)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def detail(request, project_id, issue_id):
    if request.method == "POST":
        valid_fields(request, {"approve"})
        if request.POST.get("approve") != "yes":
            raise Http404
        try:
            decide(request.user, project_id, issue_id)
        except InsufficientStock:
            message = "الرصيد الحالي لا يكفي. بقي الطلب مسودة بلا خصم."
        except ValidationError:
            message = "تعذر الاعتماد. راجع حالة الطلب."
        else:
            return redirect("su-detail", project_id, issue_id)
    else:
        message = ""
    ctx = access(request.user, project_id)
    return render(request, PAGE, dict(ctx, issue=lookup(ctx, issue_id), error=message),
                  status=409 if message else 200)
