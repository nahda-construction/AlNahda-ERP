import json
from uuid import UUID

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import connection
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import permission_matrix


ACTION_LABELS = {
    "acc_view": "قراءة المحاسبة",
    "acc_prepare": "إعداد القيود",
    "acc_review": "اعتماد القيود",
    "acc_post": "ترحيل القيود",
    "acc_company": "نطاق محاسبة الشركة",
    "perm_matrix_manage": "إدارة مصفوفة الصلاحيات",
}


class ChangeForm(forms.Form):
    subject = forms.TypedChoiceField(label="الموظف", coerce=int)
    action = forms.ChoiceField(label="الإجراء")
    operation = forms.ChoiceField(label="نوع التغيير", choices=(("grant", "منح مباشر"), ("revoke", "سحب المباشر")))
    reason = forms.CharField(label="سبب التغيير", max_length=500, widget=forms.Textarea(attrs={"rows": 2}))


    def __init__(self, *args, employees, actions, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subject"].choices = [("", "اختر موظفًا"), *employees.items()]
        self.fields["action"].choices = [("", "اختر إجراءً"), *actions.items()]


class ConfirmForm(forms.Form):
    token = forms.CharField(max_length=8192, widget=forms.HiddenInput)


def _display_row(row):
    return row | {"action_label": ACTION_LABELS.get(row["action"], row["action"])}


WORKFLOW_STEPS = (("prepare", "تجهيز الفاتورة"), ("send", "الإرسال"), ("review", "المراجعة غير المالية"))


def _workflow(request):
    """Preview only. The fixture checks its own manager, task and live rights."""
    if not (getattr(settings, "ERP_ADAPTIVE_INVOICE", False) and getattr(settings, "ERP_DURABLE_INVOICE", False)):
        raise Http404
    query = request.GET
    if set(query) - {"workflow", "invoice", "prepare", "send", "review", "note"} or any(
        len(values) != 1 for _, values in query.lists()
    ):
        raise Http404
    try:
        task, invoice = UUID(query["workflow"]), UUID(query["invoice"])
    except (KeyError, ValueError):
        raise Http404 from None
    with connection.cursor() as cursor:
        cursor.execute("SELECT d.workflow_preview(%s,%s,%s)::text", [task, request.user.pk, invoice])
        raw = cursor.fetchone()[0]
    if not raw:
        raise Http404
    flow = json.loads(raw)
    people = flow["people"]
    names = dict(get_user_model().objects.filter(pk__in=[p["id"] for p in people]).values_list("pk", "username"))
    for person in people:
        person["name"] = names[person["id"]]
    steps = []
    selected = {}
    reasons = []
    for action, label in WORKFLOW_STEPS:
        candidates = [p for p in people if p[action]]
        eligible = [p for p in candidates if p["original"]]
        default = str(eligible[0]["id"]) if eligible else ""
        choice = query.get(action, default)
        actor = next((p for p in candidates if str(p["id"]) == choice), None)
        if not actor or not actor["original"]:
            reasons.append(label + " — لا يوجد شخص مؤهل للاختيار الحالي")
        else:
            selected[action] = actor["id"]
        steps.append({"action": action, "label": label, "candidates": candidates, "choice": choice,
                      "active": [p for p in people if action in p["now"]]})
    reviewer = selected.get("review")
    if reviewer and reviewer in (selected.get("prepare"), selected.get("send")):
        reasons.append("يجب فصل المراجع عن مُعد الإصدار ومرسله.")
    if reviewer and flow["status"] == "SUBMITTED" and not any(
        p["id"] == reviewer and "review" in p["now"] for p in people
    ):
        reasons.append("المراجع المختار لا يستطيع مراجعة الإصدار المُرسل.")
    return render(request, "access_control/permission_matrix.html", {
        "workflow": flow, "task": task, "invoice": invoice, "steps": steps,
        "together": "prepare" in selected and selected["prepare"] == selected.get("send"),
        "note": query.get("note") == "1", "reasons": reasons,
    })


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def matrix(request):
    if request.method == "GET" and "workflow" in request.GET and getattr(settings, "ERP_DURABLE_INVOICE", False):
        return _workflow(request)
    mode = "action" if request.GET.get("by") == "action" else "employee"
    rows = sorted(
        map(_display_row, permission_matrix.matrix_for(request.user)),
        key=lambda row: (row["action_label"], row["username"]) if mode == "action"
        else (row["username"], row["action_label"]),
    )
    employees = {row["subject_id"]: row["username"] for row in rows if row.get("editable")}
    actions = {row["action"]: row["action_label"] for row in rows if row.get("editable")}
    inputs = {"employees": employees, "actions": actions}
    change = ChangeForm(**inputs)
    confirmation = None
    message = None
    errors = None
    if request.method == "POST":
        try:
            if request.POST.get("intent") == "apply":
                form = ConfirmForm(request.POST)
                if form.is_valid():
                    permission_matrix.apply(request.user, form.cleaned_data["token"])
                    return redirect("permission_matrix:index")
                errors = form.errors
            elif request.POST.get("intent") == "preview":
                change = ChangeForm(request.POST, **inputs)
                if change.is_valid():
                    data = change.cleaned_data
                    preview = permission_matrix.preview(
                        request.user, subject_id=data["subject"], action=data["action"],
                        operation=data["operation"], reason=data["reason"],
                    )
                    confirmation = preview | {
                        "form": ConfirmForm(initial={"token": preview["token"]}),
                        "before": _display_row(preview["before"]),
                        "after": _display_row(preview["after"]),
                    }
            else:
                message = "اختر المعاينة أو الحفظ."
        except ValidationError as exc:
            message = " ".join(exc.messages)
    return render(request, "access_control/permission_matrix.html", {
        "rows": rows, "mode": mode, "change": change, "errors": errors,
        "confirmation": confirmation, "message": message,
    })
