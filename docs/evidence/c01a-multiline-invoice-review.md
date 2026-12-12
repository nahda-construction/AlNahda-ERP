# #115 — مراجعة فاتورة خدمة ببندين في المختبر

## مرجع التنفيذ

[عقد #119](../reference/c01a-multiline-g3-commissioning.md) و[الطابور](../authorized_queue.md) وSRS-028. تحقق تطابق main مع `433c899612b62912159bdf8aa052dd2ba4eae84b` ونجاح [push](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48903925964) 4/4. اقتصر الفرق منذ 7fecd18 على سبعة ملفات توثيق. الإذن حزمة واحدة للمختبر فقط.

## حد المصدر

تكليفا SyntheticDirectPurchaseEntitlement وSyntheticServiceAcceptanceEntitlement أحاديا المشروع. تجهز الحاضنة خارج الويب سجلات PurchaseEvidence وPurchaseLine وReceiptEvidence وReceiptLine الفعلية كما في مخرجات #88 لسلسلتين مستقلتين. لا ادعاء بإنشاء تكليف ثان أو تشغيل شاشات الشراء. تستمد الشاشة القيم من السجلات، وتبقى الفاتورة ومراجعتها في مخزن القاعدة المؤقتة وحده. التالي إثبات الإدخال والحجب والإعادة تحت القفل ثم مراجعة الرأس نفسه.
