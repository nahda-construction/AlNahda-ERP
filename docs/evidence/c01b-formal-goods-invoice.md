# C01-ب / #136 — مراجعة غير مالية لفاتورة بضاعة

## التحقق قبل التنفيذ

[العقد #137](../reference/c01b-formal-goods-invoice-g3-commissioning.md) و[الطابور](../authorized_queue.md) و[حسم المنسق](https://github.com/nahda-construction/AlNahda-ERP/issues/136#issuecomment-7643612462) بعد مراجعتين للإصدار v0.2. تطابقت شجرة f9ce28a مع دمج #135 عند ef58901 ونجح [فحص الدفع](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48926358832) ٤/٤. تطابق main عند بدء الفرع مع `1a114b9ad4d81012026e832bcc2569da6b98a4fa` بعد [نجاح الدفع](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48927539428) ٤/٤. الفرق سبعة ملفات توثيق فقط. لا تغيير لـ#121 أو #123 أو #135 أو الأقفال والمنح الحالية.

النطاق فاتورة واحدة من أمر ومحضر ينشآن من المتصفح. لا تفعيل تشغيلي أو تخصيص من مسار الفاتورة أو أثر مالي. التالي اختبار المصدر والمراجعة على قاعدة نظيفة، وفصل السابقة عبر خدمة المطابقة القائمة في قاعدة أخرى قبل بدء قراءة الفاتورة.
