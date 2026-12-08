"""Internal synthetic staging access to the employee's own progress drafts."""
import json
from uuid import UUID

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connection
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from apps.access_control.policies import is_internal_employee


class DraftForm(forms.Form):
    assignment = forms.TypedChoiceField(label="المشروع — بند التنفيذ",coerce=int)
    first_date = forms.DateField(label="بداية الفترة",input_formats=["%Y-%m-%d"],
                                widget=forms.DateInput(attrs={"type":"date"}))
    last_date = forms.DateField(label="نهاية الفترة",input_formats=["%Y-%m-%d"],
                               widget=forms.DateInput(attrs={"type":"date"}))
    title = forms.CharField(label="عنوان المسودة",max_length=120)
    note = forms.CharField(label="ملاحظة التقدم كنص عادي",max_length=2000,widget=forms.Textarea)

    def __init__(self,*args,scopes,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields["assignment"].choices=[(row["id"],f'{row["project"]} — {row["item"]}') for row in scopes]

    def clean(self):
        fields=super().clean()
        first,last=fields.get("first_date"),fields.get("last_date")
        if first and last and first>last:
            self.add_error("last_date","نهاية الفترة يجب ألا تسبق بدايتها.")
        return fields


def _actor(request):
    if (not getattr(settings,"ERP_STAGING_PROGRESS_REPORTS",False)
        or request.get_host().split(":",1)[0]!="staff-progress.localhost" or not request.is_secure()
        or request.META.get("REMOTE_ADDR")!="127.0.0.1"
        or request.GET or not is_internal_employee(request.user)):
        raise Http404
    return request.user.pk


def _sql(query,args):
    try:
        with connection.cursor() as c:
            c.execute("""
                SELECT d.oid,current_database(),session_user,host(inet_server_addr()),inet_server_port(),
                  current_setting('server_version_num')::int FROM pg_database d WHERE d.datname=current_database()
            """)
            oid,name,role,host,port,version=c.fetchone()
            db=settings.DATABASES["default"]
            if (oid,name,role,host,port,version//10000)!=(
                settings.ERP_STAGING_PROGRESS_OID,db["NAME"],db["USER"],"127.0.0.1",int(db["PORT"]),18,
            ):
                raise Http404
            c.execute(query,args)
            return c.fetchone()[0]
    except DatabaseError as exc:
        if getattr(exc.__cause__,"sqlstate",None)=="42501":
            raise Http404 from exc
        raise


@never_cache
@login_required
@require_GET
def my_drafts(request):
    rows=json.loads(_sql("SELECT public.progress_review_read(%s,NULL::uuid,FALSE)::text",(_actor(request),)))
    return render(request,"progress_reports/my_drafts.html",{"drafts":rows,"has_owner_lifecycle":getattr(settings,"ERP_STAGING_PROGRESS_OWNER_PROJECTION",False)})


@never_cache
@login_required
@require_GET
def detail(request,draft_id):
    actor=_actor(request)
    row=json.loads(_sql("SELECT public.progress_internal_approval_read(%s,%s,FALSE)::text",(actor,draft_id)))
    replacement=None
    if row["status"]=="CHANGES_REQUESTED":
        replacement=_sql("SELECT public.progress_replacement_for(%s,%s)",(actor,draft_id))
    return render(request,"progress_reports/detail.html",{"draft":row,"replacement":replacement})


@never_cache
@login_required
@require_http_methods(["GET","POST"])
def create(request):
    actor=_actor(request)
    scopes=json.loads(_sql("SELECT public.progress_choices(%s)::text",(actor,)))
    post=request.method=="POST"
    form=DraftForm(request.POST if post else None,scopes=scopes)
    if post:
        if (request.FILES or request.content_type!="application/x-www-form-urlencoded"
            or set(request.POST)-(set(form.fields)|{"csrfmiddlewaretoken"})
            or any(len(values)!=1 for _,values in request.POST.lists())
            or request.POST.get("assignment") not in {str(value["id"]) for value in scopes}):
            raise Http404
        if form.is_valid():
            values=form.cleaned_data
            saved=_sql("SELECT public.progress_save_draft(%s,%s,%s,%s,%s,%s)",(
                actor,values["assignment"],values["first_date"],values["last_date"],values["title"],values["note"],
            ))
            return redirect("progress_reports:detail",draft_id=saved)
    return render(request,"progress_reports/create.html",{"form":form},status=400 if post else 200)



def _review_read(request,draft_id=None):
    return json.loads(_sql("SELECT public.progress_review_read(%s,%s,TRUE)::text",(_actor(request),draft_id)))


@never_cache
@login_required
@require_GET
def review_inbox(request):
    return render(request,"progress_reports/review_inbox.html",{"drafts":_review_read(request)})


@never_cache
@login_required
@require_GET
def review_detail(request,draft_id):
    row=json.loads(_sql("SELECT public.progress_technical_review_read(%s,%s,TRUE)::text",(_actor(request),draft_id)))
    return render(request,"progress_reports/detail.html",{"draft":row,"reviewer":True})


@never_cache
@login_required
@require_http_methods(["POST"])
def advance(request,draft_id,reviewer=False):
    actor=_actor(request)
    fields={"reason"} if reviewer else set()
    if (request.FILES or request.content_type!="application/x-www-form-urlencoded"
        or set(request.POST)-{"csrfmiddlewaretoken"}!=fields
        or any(len(values)!=1 for _,values in request.POST.lists())):
        raise Http404
    reason=request.POST.get("reason","").strip()
    if reviewer and (not reason or len(reason)>240):
        # Authorize the visible detail before returning a validation response.
        _review_read(request,draft_id)
        return HttpResponseBadRequest("يلزم سبب تعديل قصير.",content_type="text/plain; charset=utf-8")
    action="CHANGES_REQUESTED" if reviewer else "SUBMITTED"
    try:
        _sql("SELECT public.progress_review_write(%s,%s,%s,%s)",(actor,draft_id,action,reason))
    except DatabaseError as exc:
        if getattr(exc.__cause__,"sqlstate",None)=="22023":
            return HttpResponseBadRequest("هذا الإجراء غير متاح في الحالة الحالية.",content_type="text/plain; charset=utf-8")
        raise
    return redirect("progress_reports:review_detail" if reviewer else "progress_reports:detail",draft_id=draft_id)



class ReplacementForm(forms.Form):
    title = forms.CharField(label="عنوان النسخة البديلة",max_length=120)
    note = forms.CharField(label="نص النسخة البديلة",max_length=2000,widget=forms.Textarea)


@never_cache
@login_required
@require_http_methods(["GET","POST"])
def replacement(request,draft_id):
    actor=_actor(request)
    current=_sql("SELECT public.progress_replacement_for(%s,%s)",(actor,draft_id))
    if request.method=="GET" and current:
        return redirect("progress_reports:detail",draft_id=current)
    form=ReplacementForm(request.POST if request.method=="POST" else None)
    if request.method=="POST":
        if (request.FILES or request.content_type!="application/x-www-form-urlencoded"
            or set(request.POST)-{"csrfmiddlewaretoken"}!=set(form.fields)
            or any(len(values)!=1 for _,values in request.POST.lists())):
            raise Http404
        if form.is_valid():
            try:
                child=_sql("SELECT public.progress_save_replacement(%s,%s,%s,%s)",
                           (actor,draft_id,form.cleaned_data["title"],form.cleaned_data["note"]))
            except DatabaseError as exc:
                if getattr(exc.__cause__,"sqlstate",None)=="22023":
                    return HttpResponseBadRequest("توجد نسخة بديلة مختلفة بالفعل.",content_type="text/plain; charset=utf-8")
                raise
            return redirect("progress_reports:detail",draft_id=child)
    original=json.loads(_sql("SELECT public.progress_review_read(%s,%s,FALSE)::text",(actor,draft_id)))
    return render(request,"progress_reports/replacement.html",{"form":form,"original":original},
                  status=400 if request.method=="POST" else 200)



@never_cache
@login_required
@require_POST
def complete_technical_review(request,draft_id):
    actor=_actor(request)
    if (request.FILES or request.content_type!="application/x-www-form-urlencoded"
        or set(request.POST)-{"csrfmiddlewaretoken"}
        or any(len(values)!=1 for _,values in request.POST.lists())):
        raise Http404
    try:
        _sql("SELECT public.progress_complete_technical_review(%s,%s)",(actor,draft_id))
    except DatabaseError as exc:
        if getattr(exc.__cause__,"sqlstate",None)=="22023":
            return HttpResponseBadRequest("لا يمكن تسجيل اكتمال المراجعة في الحالة الحالية.",
                                          content_type="text/plain; charset=utf-8")
        raise
    return redirect("progress_reports:review_detail",draft_id=draft_id)



def _manager_read(request,draft_id=None):
    return json.loads(_sql("SELECT public.progress_internal_approval_read(%s,%s,TRUE)::text",
                           (_actor(request),draft_id)))


@never_cache
@login_required
@require_GET
def approval_inbox(request):
    return render(request,"progress_reports/approval_inbox.html",{"drafts":_manager_read(request)})


@never_cache
@login_required
@require_GET
def approval_detail(request,draft_id):
    return render(request,"progress_reports/detail.html",{"draft":_manager_read(request,draft_id),"manager_view":True})


@never_cache
@login_required
@require_POST
def record_internal_approval(request,draft_id):
    actor=_actor(request)
    if (request.FILES or request.content_type!="application/x-www-form-urlencoded"
        or set(request.POST)-{"csrfmiddlewaretoken"}
        or any(len(values)!=1 for _,values in request.POST.lists())):
        raise Http404
    try:
        _sql("SELECT public.progress_record_internal_approval(%s,%s)",(actor,draft_id))
    except DatabaseError as exc:
        if getattr(exc.__cause__,"sqlstate",None)=="22023":
            return HttpResponseBadRequest("لا يمكن تسجيل الاعتماد في الحالة الحالية.",
                                          content_type="text/plain; charset=utf-8")
        raise
    return redirect("progress_reports:approval_detail",draft_id=draft_id)



def _publication_read(request,draft_id=None):
    return json.loads(_sql("SELECT public.progress_publication_read(%s,%s)::text",(_actor(request),draft_id)))


@never_cache
@login_required
@require_GET
def publication_inbox(request):
    return render(request,"progress_reports/publication_inbox.html",{"drafts":_publication_read(request)})


@never_cache
@login_required
@require_http_methods(["GET","HEAD"])
def publication_detail(request,draft_id):
    return render(request,"progress_reports/publication_detail.html",{
        "draft":_publication_read(request,draft_id),
        "owner_projection_enabled":getattr(settings,"ERP_STAGING_PROGRESS_OWNER_PROJECTION",False),
    })


@never_cache
@login_required
@require_POST
def register_publication(request,draft_id):
    actor=_actor(request)
    if (request.FILES or request.content_type!="application/x-www-form-urlencoded"
        or set(request.POST)-{"csrfmiddlewaretoken"}
        or any(len(values)!=1 for _,values in request.POST.lists())):
        raise Http404
    try:
        _sql("SELECT public.progress_register_publication(%s,%s)",(actor,draft_id))
    except DatabaseError as exc:
        if getattr(exc.__cause__,"sqlstate",None)=="22023":
            return HttpResponseBadRequest("لا يمكن تسجيل هذه النسخة في الحالة الحالية.",
                                          content_type="text/plain; charset=utf-8")
        raise
    return redirect("progress_reports:publication_detail",draft_id=draft_id)



class OwnerProjectionForm(forms.Form):
    safe_title = forms.CharField(label="عنوان آمن موجّه للمالك",max_length=120)
    safe_summary = forms.CharField(label="ملخص آمن موجّه للمالك",max_length=800,widget=forms.Textarea)
    images = forms.TypedMultipleChoiceField(label="صور الاختبار المختارة",required=False,coerce=UUID,
                                            widget=forms.CheckboxSelectMultiple)

    def __init__(self,*args,image_choices,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields["images"].choices=[(item["id"],f'صورة اصطناعية {item["code"]}') for item in image_choices]


@never_cache
@login_required
@require_http_methods(["GET","POST"])
def release_owner_projection(request,draft_id):
    if not getattr(settings,"ERP_STAGING_PROGRESS_OWNER_PROJECTION",False):
        raise Http404
    actor=_actor(request)
    candidate=_publication_read(request,draft_id)
    if not candidate["record_id"] or candidate["returned"]:
        raise Http404
    post=request.method=="POST"
    choices=json.loads(_sql("SELECT public.progress_owner_attachment_choices(%s,%s)::text",(actor,draft_id)))
    form=OwnerProjectionForm(request.POST if post else None,image_choices=choices)
    if post:
        fields=set(request.POST)-{"csrfmiddlewaretoken"}
        if (request.FILES or request.content_type!="application/x-www-form-urlencoded"
            or fields-{"images"}!={"safe_title","safe_summary"}
            or any(len(values)!=1 for key,values in request.POST.lists() if key!="images")):
            raise Http404
        if form.is_valid():
            try:
                projection_id=_sql("SELECT public.progress_release_owner_projection_images(%s,%s,%s,%s,%s::uuid[])",
                    (actor,draft_id,form.cleaned_data["safe_title"],form.cleaned_data["safe_summary"],
                     form.cleaned_data["images"]))
            except DatabaseError as exc:
                if getattr(exc.__cause__,"sqlstate",None)!="22023":
                    raise
                form.add_error(None,"لم يُحفظ عرض جديد. استخدم نصًا مستقلاً أو راجع حدود العينة.")
            else:
                return render(request,"progress_reports/owner_projection_saved.html",{"projection_id":projection_id})
    return render(request,"progress_reports/owner_projection_form.html",{"form":form,"draft_id":draft_id},
                  status=400 if post else 200)


class WithdrawalForm(forms.Form):
    reason = forms.CharField(label="سبب السحب", max_length=400, widget=forms.Textarea)


def _lifecycle_actor(request):
    if not getattr(settings, "ERP_STAGING_PROGRESS_OWNER_PROJECTION", False):
        raise Http404
    return _actor(request)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def release_owner_replacement(request, draft_id):
    actor = _lifecycle_actor(request)
    images = json.loads(_sql("SELECT public.progress_owner_v2_choices(%s,%s)::text", (actor, draft_id)))
    is_post = request.method == "POST"
    form = OwnerProjectionForm(request.POST if is_post else None, image_choices=images)
    if is_post:
        if (request.FILES or request.content_type != "application/x-www-form-urlencoded"
                or set(request.POST)-{"csrfmiddlewaretoken","images"} != {"safe_title","safe_summary"}
                or any(len(values) != 1 for _,values in request.POST.lists())):
            raise Http404
        if form.is_valid():
            selected = form.cleaned_data["images"]
            if len(selected) > 1:
                raise Http404
            try:
                projection_id = _sql("SELECT public.progress_release_owner_v2(%s,%s,%s,%s,%s)", (
                    actor,draft_id,form.cleaned_data["safe_title"],form.cleaned_data["safe_summary"],
                    selected[0] if selected else None,
                ))
            except DatabaseError as exc:
                if getattr(exc.__cause__,"sqlstate",None) != "22023":
                    raise
                form.add_error(None,"لم يُنشر بديل. راجع المدخلات والنسخة السارية.")
            else:
                return render(request,"progress_reports/owner_projection_saved.html",{
                    "projection_id":projection_id,"show_withdrawal":True,
                })
    return render(request,"progress_reports/owner_replacement_form.html",{
        "form":form,"draft_id":draft_id,
    }, status=400 if is_post else 200)


@never_cache
@login_required
@require_http_methods(["GET","POST"])
def withdraw_owner_projection(request, projection_id):
    actor = _lifecycle_actor(request)
    _sql("SELECT public.progress_owner_withdraw_view(%s,%s)", (actor,projection_id))
    is_post = request.method == "POST"
    form = WithdrawalForm(request.POST if is_post else None)
    if is_post:
        if (request.FILES or request.content_type != "application/x-www-form-urlencoded"
                or set(request.POST)-{"csrfmiddlewaretoken"} != {"reason"}
                or any(len(values) != 1 for _,values in request.POST.lists())):
            raise Http404
        if form.is_valid():
            try:
                receipt = _sql("SELECT public.progress_owner_withdraw(%s,%s,%s)",
                               (actor,projection_id,form.cleaned_data["reason"]))
            except DatabaseError as exc:
                if getattr(exc.__cause__,"sqlstate",None) != "22023":
                    raise
                form.add_error(None,"لم يُسجّل سحب جديد. السجل المحفوظ لا يتغير.")
            else:
                return render(request,"progress_reports/owner_withdrawal.html",{"receipt":receipt})
    return render(request,"progress_reports/owner_withdrawal.html",{"form":form}, status=400 if is_post else 200)



@never_cache
@login_required
@require_GET
def owner_withdrawal_inbox(request):
    actor = _lifecycle_actor(request)
    entries = json.loads(_sql("SELECT public.progress_owner_withdraw_list(%s)::text", (actor,)))
    return render(request,"progress_reports/owner_withdrawal_inbox.html",{"entries":entries})
