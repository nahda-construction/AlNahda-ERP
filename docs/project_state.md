# حالة مشروع ERP في 29 نوفمبر 2026

## حالة الاستئناف في ٤ ديسمبر ٢٠٢٦

الهدف النظام الكامل بوظائفه وواجهاته وفق الخطة الأصلية. التطوير والقبول الميداني بالتوازي؛ لا نسخة مصغرة كتسليم بديل. يحصر المانع ما يوقفه، وتُجمع أعمال النطاق المحدد في دفعة، دون إذن عام. راجع [سجل القرار](decisions_ledger.md#مذكرة-تسليم-الإدارة-٤-ديسمبر-٢٠٢٦).

| المسار | الوضع المثبت | الخطوة الممكنة وحدودها |
| --- | --- | --- |
| Sprint 1 المدمج | [#22](https://github.com/nahda-construction/AlNahda-ERP/pull/22) آخر دمج وظيفي؛ [#23](https://github.com/nahda-construction/AlNahda-ERP/pull/23) توثيق. A01–A08 مغلقة في نطاق البديل B التوثيقي فقط وفق [محضر الإغلاق](https://github.com/nahda-construction/AlNahda-ERP/pull/23#issuecomment-7248851039) و[CI على main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46211196681). A09 والقبول الميداني غير مغلقين. | [S1‑14 مراجعة 2](reference/s1-14-office-host-assessment.md) مأذونة تاريخيًا للفحص المحدود؛ لا تشغيل ضمن هذه الدفعة، والفحص مؤجل إلى تنسيق نافذة وإتاحة الجهاز. S1‑AT‑01/02 مؤجلان ويحتاجان إذن الاستئناف الميداني. انظر [الموانع](open_blockers.md). |
| S2-01 | [بطاقة الميزانية عند G3](https://github.com/nahda-construction/AlNahda-ERP/blob/133c398356cf5b1458f88c7cdbccb23168d2456a/docs/reference/s2-01-budget-versioning.md) معتمدة تصميميًا؛ تنفيذ مأذون في نطاق البطاقة فقط. [#25](https://github.com/nahda-construction/AlNahda-ERP/pull/25) مسودة على `c0694c1b4349d8d2927a0a42bbd7d550d3c65138` فوق رأس [#24](https://github.com/nahda-construction/AlNahda-ERP/pull/24) `ba2920a7e47a96f6bc69c40bf8d7cf39381c7e54`. القياس الميداني الأقدم غير مجتاز؛ لا قياس قبول مثبت على الرأس الحالي. | حضّر مطابقة القياس للرأس واطلب إذن استئناف الميدان؛ لا تثبيت للمخطط قبل BV-T07 ولا دمج من دون إذن مستقل. |
| S2-CST-01 | دُمج مصدر تكلفة الخدمة المباشرة في [#29](https://github.com/nahda-construction/AlNahda-ERP/pull/29) عند `3fef97b923020ac72ce917d59a03a87e84d18908`. نجحت D01–D10 ضمن 38 اختبارًا على PostgreSQL 18.7، ثم نجحت [الفحوص الأربع على main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/47299794023). [التصميم](reference/s2-design-batch.md) · [التتبع](traceability.md#s2-cst-01--مصدر-تكلفة-الخدمة-المباشرة) · [التشغيل الاصطناعي والرجوع](reference/s2-cost-source-operations.md). | لا تفعيل حي أو قيد أستاذ أو قبول ميداني. لا تغيير لبطاقة الميزانية أو بوابة BV-T07. |
| بقية Sprint 2 | [#24](https://github.com/nahda-construction/AlNahda-ERP/pull/24) تضم قرارات معتمدة بحدودها وتصاميم أخرى غير معتمدة. [نواة المحاسبة](reference/s2-accounting-core-g3.md) مسودة مستقلة للعرض؛ لا تستمد إذن البرمجة أو اعتماد G3 من دمج مصدر التكلفة. | تُراجع مسودة دليل الحسابات والأبعاد والقيد الاصطناعي على رأس ثابت قبل أي اعتماد G3 أو إذن تنفيذ؛ تبقى FIN والميزانية والقبول الميداني مستقلة. |
| الواجهات | المرجع [G2 2A](reference/source/ERP-02_G2_2A_AR.md) و[Master SRS](reference/handover-v1.6/master_srs.md). التجربة المنفصلة غير مرجعية حاليًا. | تجهّز الواجهات ضمن البطاقات والتبعيات الأصلية ومراجعاتها؛ لا تبدأ على قوة هذه الوثيقة. |

## لقطة Sprint 1 التاريخية قبل تسليم الإدارة

خط أساس التنفيذ المدمج: `7986495cfcadf8c8d16b47559ae902af9dd87d27` (S1-16 عبر [PR #22](https://github.com/nahda-construction/AlNahda-ERP/pull/22) · [CI main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46203272932) · [إغلاق فني](https://github.com/nahda-construction/AlNahda-ERP/pull/22#issuecomment-7247900763)). اعتمد المالك الإغلاق الفني لـS1-16 في المحادثة وأذن بالبديل B لـS1-15: استكمال التوثيق المتاح دون إغلاق القبول الميداني أو بدء Sprint 2. تخضع المتطلبات لمراجع Handover v1.6 وترتيب الحجية في `AGENTS.md`. تُقرأ حالة المراجعة والدمج والإغلاق التوثيقي من [PR #23](https://github.com/nahda-construction/AlNahda-ERP/pull/23) و[سجل نقل تفويض الإدارة](https://github.com/nahda-construction/AlNahda-ERP/pull/23#issuecomment-7248417508)؛ لا يعد S1-15/A08 مستوفى دون سجل إغلاق بعد الدمج ونجاح CI على main.

| البطاقة | الحالة والدليل |
| --- | --- |
| S1-01 | دُمج تأسيس بيئتي التطوير والاختبار في `ea1110a`. تبقى مراجع التسليم والاعتماد متاحة في [فهرس المراجع](reference/README.md). |
| S1-02 | مغلقة؛ سجل توافق البيئة، لا وحدة أعمال. [الدليل](reference/source/ERP-02_S1-02_Compatibility_Record_AR.md). |
| S1-03 | دُمجت المشاريع وأشجار الأعمال ومراجعات عقود المالك في `2235b5a`. |
| S1-04 | اكتمل التنفيذ `0e8d11b` ودُمج في `main` عبر `6beb495`. قواعد الصلاحيات واختبارات العزل المعتمدة مرجعها البطاقة وتنفيذها. |
| CI-01 | دُمج طلب السحب [#1](https://github.com/nahda-construction/AlNahda-ERP/pull/1). تشمل GitHub Actions فحص الأسرار وفحوص Django والترحيلات والاختبارات على PostgreSQL 18. راجع [نتائج القبول](acceptance_tests.md). |
| DEV-ENV-01 | تحقق DOC-01 من Ubuntu على WSL2 ومن إصداري Codex CLI `0.172.0` وعميل Docker `29.10.0`. تحقق أيضًا من حساب GitHub CLI `nahda-construction` ومن وصول GitHub API وGit remote بعد إتاحة الشبكة في `workspace-write`. |
| DOC-01 | أغلقت البطاقة بعد إثبات رفع الفرع وفتح طلب السحب وتشغيل فحوصه. الدليل النهائي هو طلب السحب وسجل GitHub Actions المرفق به. |
| OPS-AUTO-04 | اكتمل اختبار التنفيذ السحابي والمراجعة والدمج المحمي؛ PR #6 مغلق دون دمج، PR #7 مدمج في `bf7c3f31`. |
| CLEAN-01 | توحيد المرجعية وتحديث المتابعات؛ دليل الدمج في طلب السحب الخاص بها. |
| S1-05 | اكتملت المعاملة التجريبية والمرفق الخاص وسجل التدقيق وفصل حساب تشغيل PostgreSQL عن حساب الترحيلات في `e9e3125`. دُمجت عبر [PR #9](https://github.com/nahda-construction/AlNahda-ERP/pull/9). |
| S1-06 | اكتملت إعادة إرسال الطلب بالإيصال نفسه وحماية الإيصال المكتمل في `e5d3398`. دُمجت عبر [PR #9](https://github.com/nahda-construction/AlNahda-ERP/pull/9). |
| S1-07 | اكتملت مجموعات تقييم المخزون والمواقع وأرصدة المواقع في `b2baa99`. دُمجت عبر [PR #11](https://github.com/nahda-construction/AlNahda-ERP/pull/11). |
| S1-08 | دُمجت الحركة الافتتاحية الاصطناعية، وقيود السند والحركة والتدقيق، واختبارات التراجع والصيانة ومنح التشغيل في الالتزام `811f52f` عبر [#13](https://github.com/nahda-construction/AlNahda-ERP/pull/13). |
| S1-09 | دُمج اعتماد الصرف المتزامن بترتيب أقفال ثابت وإعادة التحقق من الصلاحية والمتاح في الالتزام `7b36098` عبر [#13](https://github.com/nahda-construction/AlNahda-ERP/pull/13). |
| S1-10 | دُمجت الطباعة العربية الداخلية وعامل Chromium المعزول، مع قفل مشترك وتعافٍ بعد الفشل، في الالتزام `e8e4119`. يظهر اسم الشركة في المستند وفق قرار تأجيل الشعار المعتمد. [#15](https://github.com/nahda-construction/AlNahda-ERP/pull/15) |
| S1-11 | دُمجت واجهة Django Ninja الداخلية ووثائق OpenAPI المحمية وحفظ إيصال الإنشاء وعزل مضيف المالك المحاكى في الالتزام `254c14f`. [#15](https://github.com/nahda-construction/AlNahda-ERP/pull/15) |
| S1-12 | دُمج نطاق Staging الآلي عبر [#19](https://github.com/nahda-construction/AlNahda-ERP/pull/19). القبول الميداني المشترك وA05 مؤجلان بقرار المالك. [سجل الأعمال المؤجلة](open_blockers.md#القبول-التشغيلي-المؤجل) |
| S1-13 | دُمج النسخ والاستعادة الآليان عبر [#20](https://github.com/nahda-construction/AlNahda-ERP/pull/20) عند `1cbcc5b933868823896fda15d4a6a205e7285f51`. نجحت على `main` وظائف PostgreSQL 18 وطباعة S1-10 وStaging لـS1-12 والنسخ والاستعادة الاصطناعيان لـS1-13. الإغلاق الكامل معلّق حتى اعتماد المحضر المشترك ومحضر S1-AT-02. [فحوص main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46191714121) |
| S1-14 | أذن المالك باستكمال المراجعة 2 وإجراء الفحص ضمن نطاقها. أُعدت البطاقة والإجراءات وقالب المحضر. لا يتوفر وصول إلى مضيف المكتب والجهازين من جلسة التنفيذ الحالية؛ القبول الميداني معلّق بانتظار القياس. [البطاقة](reference/s1-14-office-host-assessment.md) · [إجراءات القياس](reference/s1-14-office-host-test-procedure.md) |
| S1-15 | النطاق التوثيقي S1-15/A01–A08 وفق البديل B؛ حالة المراجعات والدمج في [PR #23](https://github.com/nahda-construction/AlNahda-ERP/pull/23)؛ S1-15/A09 والإغلاق النهائي معلقان. [سجل S1-15](reference/s1-15-acceptance-consolidation.md) |
| S1-16 | مغلقة فنياً؛ الرأس `99aa1d970bf7c87fb21e81bbc0768960809a9554`، دمج `7986495cfcadf8c8d16b47559ae902af9dd87d27`، CI بعد الدمج 4/4 ناجحة؛ S1-16/A01 Excel RTL ناجح. [PR #22](https://github.com/nahda-construction/AlNahda-ERP/pull/22) · [CI main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46203272932) · [إغلاق فني](https://github.com/nahda-construction/AlNahda-ERP/pull/22#issuecomment-7247900763) |

اجتازت ERP-02 الاختبارات الـ66 على PostgreSQL 18.7، مع إثبات التهيئة والترقية والرجوع وفصل الأدوار في بيئتي Compose معزولتين. اجتاز `main` فحص PostgreSQL 18 بعد الدمج. [أدلة قبول الدفعة](https://github.com/nahda-construction/AlNahda-ERP/pull/9#issuecomment-7173434970) · [GitHub Actions بعد الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45698042533/job/139500514695)

اجتازت S1-07 الاختبارات الـ82 على PostgreSQL 18.7. نجحت التهيئة والترقية والرجوع وإعادة التطبيق على بيانات اصطناعية، ثم نجح فحص `main` بعد الدمج. [أدلة قبول S1-07](https://github.com/nahda-construction/AlNahda-ERP/pull/11) · [GitHub Actions بعد الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45734653263/job/139624836295)

اجتازت دفعة S1-08 وS1-09 على `main` بعد الدمج 115 اختبارًا على PostgreSQL 18.7 وفحوص Django والترحيلات والأسرار. في اختبار UAT-DB-02 اعتُمد طلب صرف واحد من طلبين متزامنين لصرف 7 من رصيد 10، وبقي الرصيد 3 في كلا الترتيبين. [أدلة القبول](https://github.com/nahda-construction/AlNahda-ERP/pull/13) · [GitHub Actions بعد الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45739290887/job/139640061381)

اجتازت دفعة S1-10 وS1-11 على `main` بعد الدمج 135 اختبارًا على PostgreSQL 18.7 وفحوص Django والترحيلات والأسرار. في اختبار الطباعة سجّل Docker إنهاءً فعليًا بسبب نفاد الذاكرة عند حد 96 MiB. أعادت الطباعة `503` مع استمرار الويب وPostgreSQL، ثم نجحت عند استعادة حد 1 GiB. [فحص PostgreSQL](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45943900808/job/140324108623) · [فحص الطباعة وذاكرة الحاوية](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45943900808/job/140324108879)

أُغلقت دفعة REF-01 وDOC-02 وRTM-01 وVER-01 في نطاقها التوثيقي بعد دمج [#17](https://github.com/nahda-construction/AlNahda-ERP/pull/17) عند `d9b2f083d95a12814980b8263f1fb058fc7afc9d` ونجاح فحص PostgreSQL 18 وقبول طباعة S1-10 عبر cgroups. راجع [سجل الإغلاق](https://github.com/nahda-construction/AlNahda-ERP/pull/17#issuecomment-7227945757) و[سجل القرارات](decisions_ledger.md) للتحفظات.

يسجل DEV-ENV-01 نجاح Docker من Ubuntu ونجاح تجربة إنشاء فرع محلي وحذفه باستخدام `--approve-for-me` وفق تقرير البيئة. أثبت تقرير البيئة السحابية تشغيل Compose وPostgreSQL 18.7 و30 اختباراً؛ تشغيل Docker داخل Codex المحلي ليس شرطاً للمسار السحابي الحالي. راجع [المتابعات](open_blockers.md).
