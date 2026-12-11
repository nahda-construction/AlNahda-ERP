# سجل الإصدارات وخط الأساس

**الحالة الحالية في [حالة المشروع](../project_state.md)، وشروط الاستئناف في [طابور التنفيذ](../authorized_queue.md). هذا الملف للأدلة والإصدارات التاريخية فقط.**

لقطة تاريخية (٤ ديسمبر ٢٠٢٦): `00c2e913697d6f33fed09fff717e3c6392be3afa` على main يمثل حالة قراءة هذا التحديث بعد دمج [#23](https://github.com/nahda-construction/AlNahda-ERP/pull/23)؛ آخر دمج وظيفي [#22](https://github.com/nahda-construction/AlNahda-ERP/pull/22). رأس التصميم [#24](https://github.com/nahda-construction/AlNahda-ERP/pull/24) `ba2920a7e47a96f6bc69c40bf8d7cf39381c7e54` ورأس التنفيذ [#25](https://github.com/nahda-construction/AlNahda-ERP/pull/25) `c0694c1b4349d8d2927a0a42bbd7d550d3c65138` مجرد مسودتين. #25 مبني فوق #24؛ فرّق عند المراجعة بين فرق التصميم وفرق التشغيل. لا وسم ولا إذن دمج بهذه الإحالة.

## الإصدارات التاريخية

| النوع | المرجع | الحالة |
| --- | --- | --- |
| متطلبات | [Handover v1.6](handover-v1.6/README.md) / [SRS v0.7](handover-v1.6/master_srs.md) | لقطة تاريخية، حجية القرارات حسب السجل |
| تخطيط | G2 / 2A / 2B | محضر الإغلاق في الفهرس |
| تصميم | G3 مراجعة 2 | سجل الاعتماد 25 نوفمبر |
| تنفيذ تاريخي (خط أساس وظائف Sprint 1) | `7986495cfcadf8c8d16b47559ae902af9dd87d27` | S1-16 عبر #22؛ لا إصدار تشغيلي |
| تنفيذ تاريخي | `3cd376b0a4d1cb1596421f11a4b1ba25b4a681de` | أساس #17 قبل الدمج؛ آخر تنفيذ آنذاك S1-11 عبر #15 |
| مرجعية تاريخية | `d9b2f083d95a12814980b8263f1fb058fc7afc9d` | دمج #17 ومرجع الاستئناف بالـSHA. الاعتماد النهائي للوسم ما زال معلقًا |
| إصدار تشغيلي | غير معين | لا بصمة صورة معتمدة ولا قبول LAN/FIN/SEC |

تحدد النسخة بدقة بواسطة Git commit، وتبقى وسوم التاريخ. وافق المالك على إغلاق #17 في نطاقها التوثيقي ونجح CI على SHA الدمج. يبقى تعيين وسم `requirements-baseline-v1` أو إصدار تشغيلي خاضعًا لاعتماد منفصل. أي تغيير لاحق يسجل القرار وتاريخ النفاذ والمراجع المتأثرة والاختبارات في PR؛ لا نسخ متوازية نافذة من النص نفسه. لا حذف أو أرشفة مادية دون اعتماد.

[مراجعة الاتساق والتغطية الدلالية](semantic-review.md): تمييز التنفيذ التأسيسي عن اكتمال المتطلبات الوظيفية؛ لا اعتماد جديد.

مرجع تدقيق سابق للرأس: `ae913273c66b54c5fed9775534bbe9a7394a25d1`؛ خط أساس مرشح قابل للتعيين بواسطة SHA، لا وسم نهائي. نتائج فحص كل رأس تسجل في PR #17 لا في التزام يشير إلى نفسه.

المصادر الأصلية S6/S7/S8/H3 والأرشيف الاختياري ليست كاملة في المستودع؛ 241/241 تغطية معرفات في التجميع لا إثبات مستقل لكل نص أصلي. استثناء Codex Review لهذه الدفعة وحدها: [قرار المالك](https://github.com/nahda-construction/AlNahda-ERP/pull/17#issuecomment-7212696910)، مع بقاء CI والمراجعة المستقلة والاستئناف المعزول واعتماد الدمج. لا تغيير دائم للحوكمة.

نجح CI على رأس #17 المعتمد `559102a67e042806434612f10de23d0d4baedca9` وعلى SHA الدمج. [CI قبل الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45978006946) · [CI بعد الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46066455316).

[سجل مراجعة المعايير الـ59](semantic-acceptance-59.md).

## تحديث خط أساس التنفيذ — S1-15

| البطاقة | رأس التنفيذ المعتمد | Merge Commit | CI على main / الحد |
| --- | --- | --- | --- |
| S1-10/11 (تاريخي) | `254c14fed6af25712ceb309139ecf6da6bfe5c89` | `a274aadbacd1a41a715d684ba6c3a3fca86d4603` | [PR #15](https://github.com/nahda-construction/AlNahda-ERP/pull/15)؛ [CI main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45943900808) |
| S1-12 | `bc6b547497d3ba696c05bbc3f4bfe709cfc1f2c9` | `31430be4adaccfaae4dabaaefeac6bf2049d08aa` | [نجاح 3 وظائف](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46131790832)؛ آلي فقط |
| S1-13 | `52c4e5e8fd2d1f222c47bbb43ce517fb92d22e42` | `1cbcc5b933868823896fda15d4a6a205e7285f51` | [نجاح 4 وظائف](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46191714121)؛ اصطناعي فقط |
| S1-14 | `8c085abe0aef75704a4960376e75049689b12a55` | `fb310293c1c01ccb8012f54c952035d246b7b072` | [PR #21](https://github.com/nahda-construction/AlNahda-ERP/pull/21)؛ [CI main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46197147569) ناجح؛ تصميم وإجراءات لا قبول مضيف |
| S1-16 | `99aa1d970bf7c87fb21e81bbc0768960809a9554` | `7986495cfcadf8c8d16b47559ae902af9dd87d27` | [نجاح 4 وظائف](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46203272932)؛ [إغلاق فني](https://github.com/nahda-construction/AlNahda-ERP/pull/22#issuecomment-7247900763) |

الصفوف السابقة الخاصة بـ#17 تاريخية. خط أساس التنفيذ في لقطة Sprint 1 `7986495cfcadf8c8d16b47559ae902af9dd87d27` مستقل عن خط أساس المتطلبات التاريخي. لا إصدار تشغيلي أو Tag جديد. دليل S1-15 التوثيقي وحالة رأسه ودمجه يثبتان في [PR #23](https://github.com/nahda-construction/AlNahda-ERP/pull/23) وسجل إغلاقه بعد فحص الرأس؛ لا إشارة ذاتية إلى SHA لم يوجد بعد.
