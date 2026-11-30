# التتبع — مرجع حي

## مستوى المتطلبات والقرارات

[Master SRS v0.7](reference/handover-v1.6/master_srs.md) ← [سجل القرارات الوظيفية §3](reference/handover-v1.6/decisions_ledger.md) ← [مصفوفة RTM الأصلية في مواصفة القبول](reference/handover-v1.6/acceptance_tests.md). تغطي المصفوفة 241 معرف SRS متميزاً؛ يحتفظ كل صف بمرجع التصميم ومعيار الاختبار وحالة الترشيح. لا يُكرر الجدول هنا. القرارات اللاحقة (COST-001 وARCH وDEC وACC وINV وCTR وDM وBPM وغيرها) مرجعها السجل الوظيفي والقرارات التشغيلية الأحدث. لا يعني التغطية المعرفية تحقق القبول.

## ربط التنفيذ التأسيسي بمعايير القبول

| البطاقة | التصميم / معيار القبول | الكود والاختبار | دليل التنفيذ |
| --- | --- | --- | --- |
| S1-01 | [البطاقة](reference/source/ERP-02_S1-01_Task_Card_AR_v1.md) | بيئتا Compose والصحة | [الإغلاق والاعتماد](reference/source/ERP-02_G3_S1-01_Approval_AR.md) |
| S1-02 | [سجل التوافق](reference/source/ERP-02_S1-02_Compatibility_Record_AR.md) | توافق البيئة | السجل نفسه؛ لا ادعاء وحدة أعمال |
| S1-03 | [البطاقة](reference/source/ERP-02_S1-03_Task_Card_AR.md)، G3 جزئي UAT-PL-02 | [المشاريع](../tests/test_s1_03_projects.py)، [العقود](../tests/test_s1_03_contracts.py) | [الإغلاق](reference/source/ERP-02_G3_S1-03_Closure_AR.md) |
| S1-04 | [البطاقة](reference/source/ERP-02_S1-04_Task_Card_AR.md)، G3 العزل SEC-UAT-07/08/11 وUAT-DB-11 جزئياً | [HTTP](../tests/test_s1_04_access_http.py)، [السياسة](../tests/test_s1_04_access_policy.py)، [النماذج](../tests/test_s1_04_access_models.py) | [الإغلاق](reference/source/ERP-02_G3_S1-04_Closure_AR.md) |
| S1-05/06 | [المراجعة 3](reference/source/ERP-02_S1-05_S1-06_Development_Batch_AR.md)، UAT-DB-01 | [المعاملات](../tests/test_s1_05_transactions.py)، [التخزين](../tests/test_s1_05_storage.py)، [الإعادة](../tests/test_s1_06_idempotency.py)، [التزامن](../tests/test_s1_06_idempotency_concurrency.py) | PR #9 |
| S1-07 | [A01–A07](reference/source/S1-07_Inventory_Valuation_and_Locations_AR.md)، UAT-DB-10 | [القيود](../tests/test_s1_07_inventory_constraints.py)، [التزامن](../tests/test_s1_07_inventory_concurrency.py) | PR #11 |
| S1-08 | [A01–A05](reference/source/S1-08_S1-09_Inventory_Batch_AR.md)، على نمط UAT-DB-03 | [التراجع](../tests/test_s1_08_stock_rollback.py)، [التنظيف](../tests/test_s1_08_attachment_cleanup.py)، [المنح](../tests/test_s1_08_runtime_grants.py) | PR #13 |
| S1-09 | [A01–A05](reference/source/S1-08_S1-09_Inventory_Batch_AR.md)، UAT-DB-02 | [الصرف](../tests/test_s1_09_stock_issue.py)، [التزامن](../tests/test_s1_09_stock_issue_concurrency.py) | PR #13 |
| S1-10 | [معايير 1–3](reference/source/S1-10_S1-11_Printing_and_Internal_API_AR.md)، الشعار مؤجل | [الوصول](../tests/test_s1_10_print_access.py)، [دورة العامل](../tests/test_s1_10_printer_lifecycle.py) | PR #15 وcgroups |
| S1-11 | [معايير 1–3](reference/source/S1-10_S1-11_Printing_and_Internal_API_AR.md) | [API](../tests/test_s1_11_internal_api.py)، [التزامن](../tests/test_s1_11_api_concurrency.py) | PR #15 |

الربط أعلاه على مستوى البطاقة وملفات الاختبار؛ لا يدعي مطابقة كل حالة اختبار منفردة بكل معيار. عند إدراج متطلب في دفعة لاحقة يُثبت ربطه الصريح بقرار وتصميم ومعيار وحالة اختبار ودليل رأس التنفيذ. لا تُغلق SRS-187/200/201 بمجرد إثبات UAT-DB-02/01/03 في العينة. FIN وSEC والقبول الميداني تبقى مستقلة.

## أدلة الدمج وCI التاريخية
| الدفعة | قرار وإثبات التنفيذ | فحص main بعد الدمج |
| --- | --- | --- |
| S1-05 وS1-06 | [#9](https://github.com/nahda-construction/AlNahda-ERP/pull/9) | [PostgreSQL 18](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45698042533/job/139500514695) |
| S1-07 | [#11](https://github.com/nahda-construction/AlNahda-ERP/pull/11) | [PostgreSQL 18](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45734653263/job/139624836295) |
| S1-08 وS1-09 | [#13](https://github.com/nahda-construction/AlNahda-ERP/pull/13) | [PostgreSQL 18](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45739290887/job/139640061381) |
| S1-10 وS1-11 | [#15](https://github.com/nahda-construction/AlNahda-ERP/pull/15) | [PostgreSQL 18](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45943900808/job/140324108623) · [cgroups](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45943900808/job/140324108879) |

[الإصدارات](reference/versions.md). لا تُستنتج نتيجة فحص الرأس الحالي من أدلة رؤوس سابقة.

## مصفوفتا القبول الفردي

- [S1-01 إلى S1-06](reference/acceptance-trace-s1-01-06.md): 36 معياراً.
- [S1-07 إلى S1-11](reference/acceptance-trace-s1-07-11.md): 23 معياراً.
- المجموع 59 معياراً و124 إحالة لتعريفات الاختبارات؛ الإحالات مرشحة للتغطية وليست إثبات كل assertion أو قبول UAT مستقل. [مطابقة Handover](reference/handover-verification.md).

[مراجعة الاتساق والتغطية الدلالية](reference/semantic-review.md): تمييز التنفيذ التأسيسي عن اكتمال المتطلبات الوظيفية؛ لا اعتماد جديد.

[معايير قبول الدفعة](reference/batch-acceptance-pr17.md) · [جسر التتبع الحي](reference/sprint1-requirement-bridge.md).

[سجل مراجعة المعايير الـ59](reference/semantic-acceptance-59.md).

## استكمال S1-12 إلى S1-16

[مصفوفة الأدلة على مستوى المعيار](reference/acceptance-trace-s1-12-16.md) تربط البطاقات الحديثة بتصميمها والاختبارات وPR/CI وحالة القبول الميداني. [بطاقة S1-15](reference/s1-15-acceptance-consolidation.md) تربط شروط P0 في G2 بصفوف الأدلة الحالية والتاريخية. تبقى مصفوفتا #17 (59 معياراً) ومراجعة محتواهما والمتابعة التفصيلية نافذة بحدودها؛ لا ترقية لحالاتها ولا ادعاء تغطية كاملة لـ241 متطلباً. لا يعتبر نجاح CI اجتيازاً ميدانياً.

[فهرس شروط P0 في بطاقة S1-15](reference/s1-15-acceptance-consolidation.md#فهرس-شروط-p0-وحدود-الأدلة) يحدد صفوف المصفوفتين التاريخيتين دون نسخها، ويستكمل الروابط الحديثة إلى الاختبارات. [PR #23](https://github.com/nahda-construction/AlNahda-ERP/pull/23) مصدر حالة الاستكمال.

## مسارا التطوير والقبول التشغيلي

تربط [مصفوفة دفعة التصميم](reference/s2-design-batch.md#مصفوفة-التبعيات-والمراجعة) البطاقات المقترحة بـG2 2A وHandover v1.6 وتبعيات GAP-05/09/13/14. يربط [خط الأساس](reference/s1-parallel-evidence-baseline.md) الإصدار والبيئة بالأدلة والفحوص المطلوب إعادتها. ترتبط [سياسة GAP-09 ومصفوفة التحقق](reference/s2-gap09-decisions.md) بـBR-022 وDM-D03/04/05 وINV-D01/02/04 وبـUAT-INV-15 وUAT-DB-08 وUAT-COST-03. سريان السياسة إداريًا مستقل عن نتائج الاختبار وتوقيع FIN. تبقى أدلة S1-14 وS1-AT-01/02 وA09 منفصلة ومعلقة.

### تتبع اعتماد الميزانية وGAP-09 المكمل

| القرار | مرجع نافذ | معايير التصميم أو التبعية التالية |
| --- | --- | --- |
| GAP-09-E1–E5 | سياسة GAP-09، UAT-DB-08، SRS-001 وBR-022 في نطاق الوحدات | [مصفوفة E1–E6](reference/s2-gap09-decisions.md#تحقق-gap-09-e1e6-المكمل)، BUD-VER-05 في الميزانية، وحدود التقريب والقيود في بطاقاتها. |
| GAP-09-E6 | DM-D02–04، BR-011–014، UAT-COST-03/04 | أثر التوزيع التاريخي، تعديلات مستقلة مرتبطة، اعتماد آلية الحساب لجزء الحصة قبل التنفيذ. |
| BUD-01/03/04 | SRS-001/009/011/013/014/017، COST-001، WorkNode وعزل ProjectAccess | BUD-VER-01–06 للميزانية الداخلية؛ نشر المالك مستقل وخاضع لـSEC. |
| BUD-02/07 | COST-001، SRS-054، CTR-D03/04، العقد وإصداره | اشتقاق المالك والأتعاب والمطالبة في مساراتها؛ قواعد الأهلية والتصنيف والتوقيت وFIN حسب العملية. |
| BUD-05/06 | SRS-014/101، COST-001، GAP-14 | رقابة الالتزام والمقارنات والأرقام المشتقة بعد جاهزية المصادر، ومنع ازدواج الالتزام والفعلي والسداد. |

[معايير تصميم بطاقة الإصدار](reference/s2-design-batch.md#معايير-قبول-بطاقة-الإصدار-المقترحة) · [سجل الاعتماد](decisions_ledger.md#اعتماد-الإدارة-لاستكمال-gap-09-وسياسات-الميزانية). هذه إحالات تصميم، وحالات التنفيذ والقبول السابقة باقية.

### تتبع اعتماد GAP-05

| القرار | مرجع نافذ | دليل التصميم والتبعية |
| --- | --- | --- |
| ACC-01/02 | SRS-164/167/176/180 | ACC-VER-01/02، الدليل والرقابة والأستاذ المساعد والمطابقة. |
| ACC-03 | SRS-001/165/169–172، COST-001، DM-D02–04 | ACC-VER-02، مشروع أو إدارة وأبعاد WorkNode ومشترك غير موزع دون ازدواج. |
| ACC-04/05 | SRS-166/173–175/179–181، CTR-D03/04، DEC-02 | ACC-VER-03/04/06، شروط الاعتراف والمصدر وتوازن الأثر وعدم تكراره، وفصل النقد. |
| ACC-06/07/08 | SRS-168/178/182/183، GAP-09/D2 وE4/E6 | ACC-VER-03/05، إعداد المحاسب واعتماد المدير في اليدوي، وقيود الفترات والتصحيح والتدقيق. |

[مصفوفة الترحيل والأبعاد والصلاحيات](reference/s2-gap05-accounting-review.md) · [معايير الدليل والقيد](reference/s2-design-batch.md#معايير-قبول-الدليل-والقيد-المقترحة). الارتباطات تصميمية حتى اعتماد G3 والاختبارات. حالات قبول Sprint 1 باقية.

### تتبع القرارات الجديدة في الاعتماد المجمع

| السياسة | مرجع قائم أو مقيّد | تصميم أو تحقق مقترح |
| --- | --- | --- |
| CST-01–08 | GAP-14، COST-001، DM-D02–04، BUD-05/06، GAP-09/E6 | COST-VER-01–03، والتوزيع والالتزام المفتوح والتوقع والمطابقة. |
| TRS-01–10 | GAP-05، SRS-042–047/176/180، DEC-03 مع تقييد اعتماد الصرف فقط | TRS-VER-01–03 وCHQ-VER-01–03؛ حدود التفويض ومقابلات FIN حسب الصف. |
| PER-01–08 | GAP-13 في الفترات، GAP-30، SRS-178/182/183، DM-D04 | PER-VER-01–03؛ تصميم القفل والتصحيح، ثم الافتتاحيات والقطع وفق بواباتها. |
| OPS-01–07 | GOV-01–04 وOPS-AUTO-04 وCLEAN-01 وS1-AT-01/02 | تشغيل محلي بصلاحيات المخولين ومدير أمين للمواد، ومراجعة مستقلة، وأدلة فعلية مستقلة عن CI. |

[سجل الاعتماد](decisions_ledger.md#الاعتماد-الإداري-المجمع-لتصميم-sprint-2) · [الحزمة المجمعة](reference/s2-consolidated-fin-review.md). تظل إحالات GAP-09 وBUD وACC القائمة مصدر التتبع للقرارات الـ27 المؤكدة.

### S2-01 — إصدارات الميزانية

تربط [مصفوفة N-01–N-26](reference/s2-01-budget-versioning.md#9-مصفوفة-معالجة-الملاحظات) BV-B01–BV-B07 وBUD-01–07 وGAP-09 وCOST-001 وSRS-001 Revision 2 بالتصميم ومعايير BUD-VER-01–06 وBV-T01–08 والدليل المتوقع أو المانع. الحساب المكتبي مستقل عن أدلة التنفيذ والقبول.

| المرجعية | دليل القبول المتوقع |
| --- | --- |
| SRS-011 وSRS-013 وSRS-171 وBUD-01 وCOST-001 وBR-011/012 | BUD-VER-01 ← [BV-T02a–d](reference/s2-01-budget-versioning.md#بند-واحد-بتقديرات-مقاول-وخامات). سطور تكلفة متعددة على WorkNode واحد، وثلاث حالات لتغطية المقاول وحصة الشركة، ورفض التداخل. فحص اتساق التقدير في S2-01؛ يبقى الربط الفعلي والمطابقة في الوحدات التابعة. |

Final Delta على رأس التصميم السابق `eddcc52709`. تتبع [معايير القبول](reference/s2-01-budget-versioning.md#8-معايير-القبول-والتتبع) و[مصفوفة المعالجة](reference/s2-01-budget-versioning.md#9-مصفوفة-معالجة-الملاحظات) فجوات N-27–N-36. تحقق الأمثلة مكتبي، وتبقى أدلة التنفيذ معلّقة.

| الملاحظة | المتطلبات والمعايير ذات الصلة | دليل التتبع في التصميم |
| --- | --- | --- |
| N-27 | SRS-011/013/171 وCOST-001 وBUD-VER-01 | BV-T02a–d/11، سجلات تغطية قابلة للتحقق ومراجعة حدود الأعمال |
| N-28 | BV-B05/06 وBUD-VER-03/06 | BV-T05/09، لحظة قرار واحدة للشروط الزمنية، وفصلها عن الرؤية عند الالتزام، واختبار التراجع والحد |
| N-29 | BUD-04 وBV-B04 وBUD-VER-02 | BV-T04/10، تمييز سحب الصلاحية وإبطال قبول سابق |
| N-30 | GAP-09/E1 وBV-B01 وBUD-VER-04/05/06 | BV-T06/11، قيود القاعدة والمنح والإجراءات المحمية وصلاحيات الخدمة |
| N-31 | BV-B01 وGAP-09/E2 وBUD-VER-05/06 | BV-T07، خطة حمل ممثل مثبتة الأهداف، والقياس NOT RUN |
| N-32 | BUD-03 وBV-B05/06 وBUD-VER-03/06 | BV-T12، فصل مصدر النسخ وأساس التعديل واختبار الأساس المتغير |
| N-33 | BV-B05/06 وBUD-VER-06 | BV-T07/09/13، اختيار النطاق بمنح محدودة، وميزانية قراءة إجمالية وإخفاق قابل للمحاولة |
| N-34 | BUD-04 وBV-B04 وSEC وBUD-VER-02/04 | BV-T04/08/13، فئة التفويض الحالية مستقلة عن تاريخ العرض، مع فحص التدقيق والمقارنة وحجب المشروع الآخر |
| N-35 | BUD-01/03/05 وBV-B01 وBUD-VER-01/05 | BV-T15، [اعتماد N-35](decisions_ledger.md#اعتماد-n-35--المسودة-الخالية-والميزانية-الصفرية)، تحرير الخالي ورفض إرساله أو اعتماده، والصفر المعتمد مقابل غياب النافذ |
| N-36 | SRS-011/013 وBUD-01 وBUD-VER-01/05 | BV-T14، إدخال مختصر وحفظ مكافئ بمورد واحد |
| عقد القياس | BV-B03/07 وBUD-07 وGAP-09 وCOST-001 | BV-T16 و[ورقة التوقيع المحاسبي](reference/s2-consolidated-fin-review.md#عقد-قياس-التكلفة-الاقتصادية-لبطاقة-s2-01)، والتوقيع على المقترح معلق |
