from django import forms

from apps.projects.models import WorkNode


KINDS = {
    "PROOF": "إثبات خدمة مقبولة",
    "INVOICE": "مطابقة فاتورة",
    "ALLOCATE": "توزيع تكلفة",
    "CORRECT": "تصحيح كمية",
    "REVERSE": "عكس تصحيح",
}

AUDIT_EVENTS = {
    "CREATED": "إنشاء المسودة",
    "EDITED": "تعديل المسودة",
    "DRAFT": "إعادة إلى المسودة",
    "SUBMITTED": "تقديم للاعتماد",
    "APPROVED": "اعتماد الأثر",
    "HELD": "تعليق للمطابقة",
    "REJECTED": "رفض",
    "CANCELLED": "إلغاء",
    "PERIOD_AUTHORIZED": "تصريح بفترة بديلة",
}

STATUSES = {
    "DRAFT": "مسودة",
    "SUBMITTED": "مقدمة للاعتماد",
    "APPROVED": "معتمدة",
    "HELD": "معلقة للمطابقة",
    "REJECTED": "مرفوضة",
    "CANCELLED": "ملغاة",
}


class ScopeForm(forms.Form):
    reference = forms.CharField(label="مرجع بند الخدمة الثابت", max_length=160)
    agreement_revision = forms.CharField(label="مرجع نسخة الاتفاق", max_length=160)
    unit = forms.CharField(label="وحدة الاتفاق", max_length=24)
    cap = forms.CharField(label="سقف الكمية", max_length=28)
    indivisible = forms.BooleanField(label="مخرج واحد غير قابل للتقسيم", required=False)


class ProofForm(forms.Form):
    part_reference = forms.CharField(label="مرجع الجزء المنجز", max_length=160)
    begin = forms.CharField(label="بداية تغطية الجزء", max_length=28)
    end = forms.CharField(label="نهاية تغطية الجزء", max_length=28)
    evidence_reference = forms.CharField(label="مرجع سند الأداء", max_length=160)
    evidence_revision = forms.CharField(label="نسخة سند الأداء", max_length=160)
    performance_date = forms.DateField(label="تاريخ الأداء", widget=forms.DateInput(attrs={"type": "date"}))
    accepted = forms.BooleanField(label="اكتمل الجزء وقُبل وفق السند")
    non_stock = forms.BooleanField(label="الخدمة مباشرة وغير مخزنية")
    net = forms.CharField(label="صافي القيمة المؤيدة", max_length=28)
    net_evidence_reference = forms.CharField(label="مرجع إثبات الصافي", max_length=160)


class PartForm(forms.Form):
    part_id = forms.ModelChoiceField(queryset=None, label="الجزء المثبت")

    def __init__(self, *args, proof_effects, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["part_id"].queryset = proof_effects
        self.fields["part_id"].label_from_instance = self._label

    @staticmethod
    def _label(effect):
        reference = effect.request.payload["part_reference"]
        unit = effect.snapshot.get("unit") or ""
        return (
            f"{reference} — {effect.coverage_start}–{effect.coverage_end} {unit} — "
            f"{effect.performance_date} — صافي الإثبات: {effect.amount}"
        )

    def clean_part_id(self):
        return self.cleaned_data["part_id"].pk


class InvoiceForm(PartForm):
    invoice_line_reference = forms.CharField(label="مرجع سلسلة سطر الفاتورة", max_length=160)
    invoice_revision = forms.CharField(label="نسخة سطر الفاتورة", max_length=160)
    previous_invoice_id = forms.UUIDField(label="معرّف أثر الفاتورة السابقة عند تعديلها", required=False)
    net = forms.CharField(label="صافي التغطية المؤيد", max_length=28)
    coverage_evidence_reference = forms.CharField(label="مرجع إثبات المطابقة", max_length=160)
    negative_evidence_reference = forms.CharField(label="مرجع إسناد التسوية السالبة", max_length=160, required=False)


class AllocationForm(PartForm):
    distribution_reference = forms.CharField(label="مرجع التوزيع المعتمد", max_length=160)
    amount = forms.CharField(label="القيمة المؤيدة للتوزيع", max_length=28)


class CorrectionForm(PartForm):
    quantity = forms.CharField(label="الكمية المصححة", max_length=28)
    correction_evidence_reference = forms.CharField(label="مرجع دليل التصحيح", max_length=160)


class ReversalForm(PartForm):
    movement_id = forms.UUIDField(label="معرّف حركة التصحيح")
    reversal_evidence_reference = forms.CharField(label="مرجع دليل العكس", max_length=160)


REQUEST_FORMS = {
    "PROOF": ProofForm,
    "INVOICE": InvoiceForm,
    "ALLOCATE": AllocationForm,
    "CORRECT": CorrectionForm,
    "REVERSE": ReversalForm,
}


class DestinationForm(forms.Form):
    destination = forms.ModelChoiceField(queryset=WorkNode.objects.none(), label="بند التنفيذ", required=False)
    unallocated = forms.BooleanField(label="غير موزع", required=False)

    def __init__(self, *args, work_nodes, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["destination"].queryset = work_nodes
        self.fields["destination"].label_from_instance = lambda node: f"{node.code} — {node.name}"

    def clean(self):
        values = super().clean()
        if bool(values.get("destination")) == bool(values.get("unallocated")):
            raise forms.ValidationError("حدد بند تنفيذ واحدًا أو اختر غير موزع.")
        return values


class WeightForm(DestinationForm):
    value = forms.CharField(label="وزن التوزيع", max_length=28)


class DeductionForm(DestinationForm):
    value = forms.CharField(label="مقدار الخصم المسند", max_length=28)


class RequestVersionForm(forms.Form):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput())


class ReturnForm(RequestVersionForm):
    reason = forms.CharField(label="سبب إرجاع الطلب للمسودة", max_length=500)


class DecisionForm(RequestVersionForm):
    request_key = forms.UUIDField(widget=forms.HiddenInput())
    reason = forms.CharField(label="سبب القرار", max_length=500, required=False)


class AlternatePeriodForm(RequestVersionForm):
    period_id = forms.UUIDField(label="معرّف النافذة البديلة المفتوحة")
    reason = forms.CharField(label="سبب إسناد الأثر للنافذة البديلة", max_length=500)
