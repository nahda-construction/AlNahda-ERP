from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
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


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def matrix(request):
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
