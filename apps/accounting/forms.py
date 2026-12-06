import json

from django import forms
from django.core.exceptions import ValidationError
from django.forms import BaseFormSet
from django.http import QueryDict

from apps.projects.models import Party, Project, WorkNode

from .directory_models import Account, CostCenter


class JournalForm(forms.Form):
    project = forms.ModelChoiceField(label="المشروع", queryset=Project.objects.none(), required=False)
    voucher_reference = forms.CharField(label="رقم السند الاصطناعي", max_length=160)
    document_date = forms.DateField(label="تاريخ المستند", widget=forms.DateInput(attrs={"type": "date"}))
    entry_date = forms.DateField(label="تاريخ القيد", widget=forms.DateInput(attrs={"type": "date"}))
    service_date = forms.DateField(label="تاريخ أداء الخدمة", widget=forms.DateInput(attrs={"type": "date"}))
    accepted_on = forms.DateField(label="تاريخ قبول الخدمة", widget=forms.DateInput(attrs={"type": "date"}))
    evidence_reference = forms.CharField(label="مرجع الإثبات", max_length=160)
    recognition_reason = forms.CharField(label="مبرر الاعتراف", max_length=500, widget=forms.Textarea(attrs={"rows": 2}))
    rule_version = forms.CharField(label="إصدار قاعدة العينة", max_length=40)
    supplier = forms.ModelChoiceField(label="المورد المثبت في السند", queryset=Party.objects.none())
    payable_reference = forms.CharField(label="مرجع الذمة", max_length=160)
    supplier_invoice_approval_id = forms.UUIDField(
        label="معرّف اعتماد فاتورة المورد",
        help_text="أدخل المعرّف المنظّم لاعتماد الفاتورة المستقلة في العينة، وأعد إدخاله عند تعديل القيد المرتبط.",
        required=False,
    )
    expected_revision = forms.IntegerField(label="رقم النسخة", min_value=1, required=False, widget=forms.HiddenInput())

    def __init__(self, *args, projects, suppliers, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = projects
        self.fields["supplier"].queryset = suppliers
        for name in ("project", "supplier"):
            self.fields[name].label_from_instance = _label


def _label(instance):
    return f"{instance.code} — {instance.name}"


class LineForm(forms.Form):
    account = forms.ModelChoiceField(label="الحساب", queryset=Account.objects.none())
    side = forms.ChoiceField(label="الطرف", choices=(("DEBIT", "مدين"), ("CREDIT", "دائن")))
    amount = forms.CharField(label="المبلغ بالجنيه", max_length=23)
    center = forms.ModelChoiceField(label="مركز التكلفة", queryset=CostCenter.objects.none(), required=False)
    project = forms.ModelChoiceField(label="مشروع السطر", queryset=Project.objects.none(), required=False)
    work_node = forms.ModelChoiceField(label="بند التنفيذ", queryset=WorkNode.objects.none(), required=False)
    cost_element = forms.ChoiceField(label="عنصر التكلفة", choices=(("", "—"), ("SERVICE", "خدمة")), required=False)
    vendor = forms.ModelChoiceField(label="المورد في سطر الرقابة", queryset=Party.objects.none(), required=False)
    payable_reference = forms.CharField(label="مرجع الذمة في سطر الرقابة", max_length=160, required=False)

    def __init__(self, *args, choices, **kwargs):
        super().__init__(*args, **kwargs)
        for name, queryset in choices.items():
            self.fields[name].queryset = queryset
            self.fields[name].label_from_instance = _label

    def payload(self):
        values = {key: value for key, value in self.cleaned_data.items() if key != "DELETE"}
        for name in ("account", "center", "project", "work_node", "vendor"):
            instance = values.pop(name)
            values[f"{name}_id"] = str(instance.pk) if instance else None
        return values


class EntryLines(BaseFormSet):
    def payload(self):
        return [
            form.payload() for form in self.forms if form.cleaned_data and not form.cleaned_data.get("DELETE")
        ]


class ActionForm(forms.Form):
    request_key = forms.UUIDField(required=False, widget=forms.HiddenInput())
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput())
    reason = forms.CharField(label="السبب", max_length=500, required=False)


def line_form_data(post):
    packed = post.get("line_data")
    if not packed:
        return post
    try:
        fields = json.loads(packed)
    except (ValueError, RecursionError):
        raise ValidationError("بيانات السطور غير صالحة.") from None
    field_count = 4 + 1000 * (len(LineForm.base_fields) + 1)
    if not isinstance(fields, dict) or len(fields) > field_count:
        raise ValidationError("بيانات السطور تتجاوز الحد المسموح.")
    allowed = set(LineForm.base_fields) | {"DELETE"}
    management = {"TOTAL_FORMS", "INITIAL_FORMS", "MIN_NUM_FORMS", "MAX_NUM_FORMS"}
    data = QueryDict(mutable=True)
    for key, value in fields.items():
        if not isinstance(value, str):
            raise ValidationError("قيمة سطر غير صالحة.")
        prefix, _, field = key.partition("-")
        index, _, name = field.partition("-")
        if prefix != "lines" or (
            field not in management and (
                len(index) > 4 or not index.isascii() or not index.isdigit()
                or int(index) >= 1000 or name not in allowed
            )
        ):
            raise ValidationError("حقل سطر غير معروف.")
        data[key] = value
    return data


class ReversalForm(forms.Form):
    entry_date = forms.DateField(label="تاريخ قيد العكس", widget=forms.DateInput(attrs={"type": "date"}))
    voucher_reference = forms.CharField(label="رقم سند العكس", max_length=160)
    reason = forms.CharField(label="مبرر العكس", max_length=500)
