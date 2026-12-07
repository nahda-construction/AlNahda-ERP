from decimal import Decimal
import json
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connection
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST, require_safe, require_http_methods


def call(request, query, args=()):
    if (not getattr(settings,"ERP_STAGING_EXPENSE_EVIDENCE",False)
            or request.get_host().split(":",1)[0]!="staff-progress.localhost"
            or not request.is_secure() or request.META.get("REMOTE_ADDR")!="127.0.0.1" or request.GET):
        raise Http404
    db = settings.DATABASES["default"]
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
              SELECT d.oid,current_database(),session_user,host(inet_server_addr()),
                inet_server_port(),current_setting('server_version_num')::int/10000
              FROM pg_database d WHERE d.datname=current_database()
            """)
            if cursor.fetchone() != (settings.ERP_STAGING_EXPENSE_EVIDENCE_OID,db["NAME"],db["USER"],
                                     "127.0.0.1",int(db["PORT"]),18):
                raise Http404
            cursor.execute(query,(request.user.pk,*args))
            return cursor.fetchone()[0]
    except DatabaseError as exc:
        if getattr(exc.__cause__,"sqlstate",None)=="42501":
            raise Http404 from exc
        raise


def read(request, key=None):
    return json.loads(call(request,"SELECT public.expense_fixture_read(%s,%s)::text",(key,)))


class ExpenseEvidenceForm(forms.Form):
    scope = forms.TypedChoiceField(label="المشروع",coerce=int)
    request_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)
    evidence_day = forms.DateField(label="تاريخ مستند المصروف", input_formats=["%Y-%m-%d"],
                                   widget=forms.DateInput(attrs={"type":"date"}))
    amount = forms.DecimalField(label="قيمة السند (جنيه مصري)",max_digits=16,decimal_places=2,min_value=Decimal("0.01"))
    reason = forms.CharField(label="مبرر المصروف",max_length=400,widget=forms.Textarea)
    reference = forms.RegexField(label="مرجع المستند الاصطناعي",regex=r"^SYN-EXP-[A-Z0-9-]{1,48}$",
                                 max_length=56)

    def __init__(self,*args,choices,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields["scope"].choices=[(item["id"],item["label"]) for item in choices]


@never_cache
@login_required
@require_safe
def index(request):
    return render(request,"expense_evidence/index.html",read(request))


@never_cache
@login_required
@require_http_methods(["GET","POST"])
@csrf_protect
def create(request):
    choices=read(request)["choices"]
    if not choices:
        raise Http404
    is_post=request.method=="POST"
    if is_post and (
        request.FILES or request.content_type!="application/x-www-form-urlencoded"
        or set(request.POST)-{"csrfmiddlewaretoken"}!={"scope","request_key","evidence_day","amount","reason","reference"}
        or any(len(values)!=1 for _,values in request.POST.lists())
    ):
        raise Http404
    form=ExpenseEvidenceForm(request.POST if is_post else None,choices=choices)
    if is_post and form.is_valid():
        data=form.cleaned_data
        try:
            voucher_id=call(request,"SELECT public.expense_fixture_create(%s,%s,%s,%s,%s,%s,%s)",
                         tuple(data[name] for name in ("scope","request_key","evidence_day","amount","reason","reference")))
        except DatabaseError as exc:
            if getattr(exc.__cause__,"sqlstate",None)!="22023":
                raise
            form.add_error(None,"لم تُحفظ المسودة. راجع بيانات السند أو افتح نموذجًا جديدًا.")
        else:
            return redirect("expense_evidence:detail",voucher_id=voucher_id)
    return render(request,"expense_evidence/create.html",{"form":form}, status=400 if is_post else 200)


@never_cache
@login_required
@require_safe
def detail(request,voucher_id):
    return render(request,"expense_evidence/detail.html",{"voucher":read(request,voucher_id)})


@never_cache
@login_required
@require_POST
@csrf_protect
def advance(request,voucher_id,approve=False):
    if request.FILES or set(request.POST)-{"csrfmiddlewaretoken"} or any(
        len(values)!=1 for _,values in request.POST.lists()
    ):
        raise Http404
    try:
        call(request,"SELECT public.expense_fixture_advance(%s,%s,%s)",
             (voucher_id,"ADMIN_OK" if approve else "SUBMITTED"))
    except DatabaseError as exc:
        if getattr(exc.__cause__,"sqlstate",None)!="22023":
            raise
        return HttpResponseBadRequest("الإجراء مسجل على نفس النسخة ولا يُكرر.")
    return redirect("expense_evidence:detail",voucher_id=voucher_id)
