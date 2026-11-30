# مصفوفة أدلة القبول — S1-12 إلى S1-16

خط أساس القراءة `7986495cfcadf8c8d16b47559ae902af9dd87d27`. هذه إضافة إلى [59 معياراً](semantic-acceptance-59.md) و[المتابعة التفصيلية](semantic-evidence-followup.md)، لا إعادة قبول. الحالات تفصل تقرير التنفيذ عن الإثبات الميداني وعن حالة الحوكمة. المعرفات داخل عنوان البطاقة مختصرة؛ خارجها تستخدم الصيغة المؤهلة S1-XX/Axx. CI الجديد فحص انحدار لا إعادة قبول. لم تُشغل الاختبارات هنا ولم تُراجع كل assertion؛ الأدلة الحديثة من البطاقات وPR وتقارير CI. المسؤول المقترح لمتابعة فجوات الأدلة QA، وللميدان مسؤول التشغيل وQA والإدارة حسب البطاقة؛ لا تعيين أشخاص.

## S1-12 — SRS-205=B/209، GAP-28

النطاق الآلي PASS؛ القبول الكامل BLOCKED حتى الجلسة المشتركة.

تصميم [المراجعة وخطة التنفيذ](s1-12-execution-plan.md)، [اختبار المتصفح](../../tests/s1_12_acceptance.py)، [مشغل القبول](../../tests/run_s1_12_acceptance.sh)، [PR #19](https://github.com/nahda-construction/AlNahda-ERP/pull/19)، [CI الرأس](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46129899416)، [CI الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46131790832). رأس `bc6b547497d3ba696c05bbc3f4bfe709cfc1f2c9`، دمج `31430be4adaccfaae4dabaaefeac6bf2049d08aa`؛ Compose/Chromium/HTTPS اصطناعي.

| معيار | سيناريو / بيانات / نتيجة التقرير | حالة الدليل |
| --- | --- | --- |
| A01 | عزل الخروج مع استمرار HTTPS المحلي وفتح سياقين جديدين؛ [مشغل S1-12: تجميع A01](../../tests/run_s1_12_acceptance.sh#L558)؛ [فحص الوصول](../../tests/run_s1_12_acceptance.sh#L398) | PASS آلي؛ فتح من جهازين حقيقيين معلق |
| A02 | حسابان ومشروعان ومعاملتان ومرفقان؛ حفظ وبصمة ومنع وصول متقاطع؛ [store/reopen/cross](../../tests/s1_12_acceptance.py#L450-L467) | PASS آلي؛ جلسة المكتب معلقة |
| A03 | 80 سطراً وإجمالي 800.00 وPDF متعدد الصفحات و429 وإعادة الطلب والأصول؛ [PDF](../../tests/s1_12_acceptance.py#L222)؛ [print](../../tests/s1_12_acceptance.py#L468-L482) | PASS آلي؛ فحص بصري ميداني معلق |
| A04a | فقد الوصول قبل الحفظ، صفر آثار، استبقاء الحقول والمفتاح وإعادة اختيار الملف ثم الحفظ مرة واحدة؛ [outage](../../tests/s1_12_acceptance.py#L285)؛ [ledger](../../tests/run_s1_12_acceptance.sh#L504-L517) | PASS آلي؛ حالة المكتب مستقلة |
| A04b | حجب 303/Location بعد الالتزام، مهلة 60 ثانية، إعادة الطلب بنفس المفتاح ومرجع واحد؛ [outage](../../tests/s1_12_acceptance.py#L285)؛ [ledger](../../tests/run_s1_12_acceptance.sh#L526-L533) | PASS آلي؛ حالة المكتب مستقلة |
| A05 | S1-AT-01 ومحضر النسخ المشترك: معاملة A ومرفقها ومعرّف المهمة وSnapshot ID وImage Digest؛ [المحضر المطلوب](../open_blockers.md#القبول-التشغيلي-المؤجل) | BLOCKED / مؤجل؛ مسؤول التشغيل وQA |
| A06 | TLS وCSRF والمضيف والوسيط وعدم كشف منافذ DB والطباعة؛ [permissions](../../tests/s1_12_acceptance.py#L364)؛ [المشغل](../../tests/run_s1_12_acceptance.sh#L564) | PASS آلي؛ لا SEC إنتاجي |
| A07 | مثيل نظيف وإعادة تشغيل الخدمات وبقاء المرجع والبصمة والطباعة؛ [restart_flow](../../tests/run_s1_12_acceptance.sh#L565) | PASS آلي؛ لا اعتماد إنتاج |

## S1-13 — SRS-217–219، GAP-28/32

النطاق الاصطناعي PASS؛ القبول الكامل BLOCKED حتى الأدلة الميدانية.

[البطاقة](s1-13-backup-restore-card.md) · [التشغيل](s1-13-operations.md) · [اختبارات النسخ](../../tests/test_s1_13_backup.py) · [الالتقاط](../../tests/test_s1_13_capture.py) · [المشغل](../../tests/run_s1_13_acceptance.sh) · [PR #20](https://github.com/nahda-construction/AlNahda-ERP/pull/20) · [CI الرأس](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46169019741) · [CI الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46191714121). رأس `52c4e5e8fd2d1f222c47bbb43ce517fb92d22e42`، دمج `1cbcc5b933868823896fda15d4a6a205e7285f51`؛ PostgreSQL 18.7/Restic اصطناعي؛ 15 اختباراً واستعادة متكاملة وفق تقرير PR.

| معيار | سيناريو / نتيجة التقرير | حالة الدليل |
| --- | --- | --- |
| A01 | الرجوع المستقل عن قفل المشغل؛ [watchdog](../../tests/test_s1_13_capture.py#L79) | PASS آلي؛ إقلاع المضيف بلا دخول معلق |
| A02 | نقص ونفاد السعة ورفض حزمة مرفق مفقود واستئناف تسليم؛ [capacity](../../tests/test_s1_13_capture.py#L108)؛ [ENOSPC](../../tests/test_s1_13_capture.py#L182)؛ [bundle](../../tests/test_s1_13_backup.py#L135)؛ [journal](../../tests/test_s1_13_capture.py#L126) | PASS آلي |
| A03 | تراكم المهام وإعادة المحاولة وفحص النسخ ورفض غير السليم وثبات المؤشر؛ [queue/RPO](../../tests/test_s1_13_backup.py#L177)؛ [manifest](../../tests/test_s1_13_backup.py#L238)؛ [corruption](../../tests/test_s1_13_backup.py#L255) | PASS آلي؛ الإقلاع الفعلي معلق |
| A04 | استعادة بعد إزالة المنشأ الاصطناعي، مطابقة الصورة والأعداد والمجاميع والمرفق والمنح وعزل الوصول وكتابة مصرح بها؛ [actual copy](../../tests/test_s1_13_backup.py#L285)؛ [restore](../../tests/run_s1_13_acceptance.sh#L249-L287)؛ [web](../../tests/test_s1_13_backup.py#L357) | PASS اصطناعي؛ S1-AT-02 واستقلال الوجهة ومواد الاسترداد ميدانياً BLOCKED |
| A05 | استئناف نفس مهمة النسخ بعد عودة إنترنت المكتب وربط المحضر بـS1-12؛ [المحضر المطلوب](../open_blockers.md#القبول-التشغيلي-المؤجل) | BLOCKED / مؤجل |

## S1-14 — GAP-04/28

[البطاقة](s1-14-office-host-assessment.md) · [الإجراء والقالب](s1-14-office-host-test-procedure.md) · [PR #21](https://github.com/nahda-construction/AlNahda-ERP/pull/21). رأس `8c085abe0aef75704a4960376e75049689b12a55`، دمج `fb310293c1c01ccb8012f54c952035d246b7b072`؛ لا وصول إلى المضيف أو الجهازين. نتائج محاكاة المطابقة ليست قياسات.

| معيار | دليل القبول المطلوب | الحالة |
| --- | --- | --- |
| A01 | جرد ودعم وطبقات التخزين وهامش الأمان وربط Git والصور بالحاويات؛ [إجراءات الجرد](s1-14-office-host-test-procedure.md#L5) | NOT RUN ميدانياً |
| A02 | حمل متزامن من جهازين، عينة PDF، صحة المعاملات والمرفقات والخدمات؛ [إجراءات القياس](s1-14-office-host-test-procedure.md#L95) | NOT RUN ميدانياً |
| A03 | تحليل الأسباب والتوصية المعتمدة وفق A01/A02؛ [التقرير](s1-14-office-host-test-procedure.md#L118) | Inconclusive؛ قبول ميداني BLOCKED |

## S1-16 — P1، GAP-33

الحوكمة CLOSED/PASS وفق اعتماد المالك؛ تأكيد فتح Excel دليل يدوي منفصل عن CI.

[البطاقة](s1-16-arabic-excel-sample.md) · [اختبارات Excel](../../tests/test_s1_16_excel.py) · [PR #22](https://github.com/nahda-construction/AlNahda-ERP/pull/22) · [CI الرأس](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46201715112) · [CI الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46203272932) · [Codex](https://github.com/nahda-construction/AlNahda-ERP/pull/22#issuecomment-7247208222) · [الإغلاق](https://github.com/nahda-construction/AlNahda-ERP/pull/22#issuecomment-7247900763). رأس `99aa1d970bf7c87fb21e81bbc0768960809a9554`؛ دمج `7986495cfcadf8c8d16b47559ae902af9dd87d27`؛ 11/11 اختباراً مخصصاً حسب تقرير الرأس، CI 4/4 على الدمج. Excel LTSC MSO 2608 Build 16.0.20326.20318.

| معيار | سيناريو / نتيجة التقرير | الحالة |
| --- | --- | --- |
| A01 | تنزيل XLSX؛ إعادة فتح عينة RTL-Recheck، العمود A يميناً، إجمالي 4.92؛ SHA-256 `ce801b5deb292864741dedf59e980cd3914a41813cd7733cdb83cf6ddb2590c9`؛ [بنية المصنف](../../tests/test_s1_16_excel.py#L186)؛ [تأكيد المالك في PR #22](https://github.com/nahda-construction/AlNahda-ERP/pull/22) | PASS يدوي بتأكيد المالك؛ سبب الاختلاف الأول غير محسوم |
| A02 | رقمية الخلايا والإجمالي 4.92، الدقة والحدود والنص الآمن؛ [الدقة](../../tests/test_s1_16_excel.py#L251-L283)؛ [النص](../../tests/test_s1_16_excel.py#L446) | PASS في نطاق تقرير الاختبار؛ لا إعادة فحص مستقل لكل شرط فرعي |
| A03 | إذن العرض والطباعة، عزل المشروع والمضيف، رؤوس التنزيل والفشل بلا ملف؛ [الاسم والفشل والإذن والعزل](../../tests/test_s1_16_excel.py#L284-L353) | PASS في نطاق تقرير الاختبار؛ لا SEC إنتاجي |
| A04 | لقطة واحدة واتساق القراءة والانحدار والمراجعة وCI؛ [snapshot](../../tests/test_s1_16_excel.py#L354)؛ [CI الرأس](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46201715112) | PASS حسب دليل الاختبارات؛ الحوكمة: إغلاق فني معتمد |

### تتبع عينتي Excel

وفق [وصف PR #22](https://github.com/nahda-construction/AlNahda-ERP/pull/22): العينة الأولى SHA-256 `a327adb5565edeea28534d19961b22f6a9a89183b91e6ec258661fd53e7ca3e7` ظهرت من اليسار إلى اليمين لدى المالك رغم وجود rightToLeft في المصنف. عينة RTL-Recheck SHA-256 `ce801b5deb292864741dedf59e980cd3914a41813cd7733cdb83cf6ddb2590c9` على الرأس النهائي: العمود A أقصى اليمين دون تعديل يدوي وإجمالي 4.92. البصمتان من التقرير، لا إعادة حساب للعينتين؛ السبب الأول غير محسوم. لا تعديل لقبول S1-16/A01 أو استحداث شرط إلزامي.

## حدود القبول

لا يُغلق S1-15 أو Sprint 1 حتى A09. محضرا S1-AT-01 وS1-AT-02 مستقلان؛ قياس S1-14 مستقل. لا إسقاط لتحفظات #17 أو فجوة S1-10-3 أو ادعاء قبول UAT/FIN/SEC. [القبول المؤجل](../open_blockers.md#القبول-التشغيلي-المؤجل) و[بطاقة S1-15](s1-15-acceptance-consolidation.md).

## دليل محلي وفق قرار المسارين

يضاف [خط أساس Sprint 1](s1-parallel-evidence-baseline.md) مرجعًا للبيئة والإصدار والأدلة المحلية وإعادة التحقق، وتبقى نتائج المصفوفة وS1-15/A09 كما هي.
