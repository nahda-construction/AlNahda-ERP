# حالة مشروع ERP ونقطة الاستئناف

## الحالة المؤكدة في ٧ ديسمبر ٢٠٢٦

**هدف المشروع:** النظام الكامل بوظائفه وواجهاته وفق الخطة الأصلية، وليس نسخة مصغرة كتسليم مستقل. يستمر التطوير والقبول الميداني بالتوازي؛ يوقف كل مانع العمل الذي يعتمد عليه فقط. راجع [سجل القرارات](decisions_ledger.md) و[الموانع](open_blockers.md) و[أدلة القبول](acceptance_tests.md).

أحدث دمج وظيفي متحقق على `main`: [#44](https://github.com/nahda-construction/AlNahda-ERP/pull/44) عند `0c4c402876d2a2c191ff7ec853e138803ebf876a`؛ نجحت [الفحوص الأربع بعد الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/47732929303). هذا مسار اصطناعي معزول، غير مفعل افتراضيًا، وليس قبول تشغيل حي أو تفويض ترحيل.

| المسار | الحالة المثبتة | نقطة الاستئناف والمانع |
| --- | --- | --- |
| نواة المشروع والمحاسبة والتكلفة | دُمج أساس Sprint 1، ومصدر تكلفة الخدمة [#29](https://github.com/nahda-construction/AlNahda-ERP/pull/29)، ونواة المحاسبة [#31](https://github.com/nahda-construction/AlNahda-ERP/pull/31)، وربط استحقاق الخدمة الاصطناعي [#32](https://github.com/nahda-construction/AlNahda-ERP/pull/32)، ومصفوفة الصلاحيات [#33](https://github.com/nahda-construction/AlNahda-ERP/pull/33). | القيود اليدوية الحرة في نواة المحاسبة تُستبدل تدريجيًا بعد اختبار بديل كل مسار؛ لا إلغاء عام ولا تعديل للتاريخ. |
| مشتريات وفواتير المورد | دُمجت المطابقة [#34](https://github.com/nahda-construction/AlNahda-ERP/pull/34) والجاهزية [#35](https://github.com/nahda-construction/AlNahda-ERP/pull/35) والاعتماد [#36](https://github.com/nahda-construction/AlNahda-ERP/pull/36) والقيد لعينة [#37](https://github.com/nahda-construction/AlNahda-ERP/pull/37). يبقى الشراء المباشر الموثق ممكنًا دون عرض سعر أو أمر شراء صوري. تثبت [#40](https://github.com/nahda-construction/AlNahda-ERP/pull/40) واجهة عينة مجهزة؛ [#42](https://github.com/nahda-construction/AlNahda-ERP/pull/42) الإدخال من الصفر حتى الجاهزية ([CI](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/47715977255))؛ و[#43](https://github.com/nahda-construction/AlNahda-ERP/pull/43) اختبار الدورة في مرحلتين على الفاتورة نفسها ([CI](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/47727497116)). | أثبت [#44](https://github.com/nahda-construction/AlNahda-ERP/pull/44) إدخال فاتورتين اصطناعيتين لخدمة مباشرة واعتمادهما وقيدهما داخل التطبيق نفسه تحت سياسة واحدة، دون تسجيل كل فاتورة مسبقًا؛ [دليل المتصفح والانحدار](https://github.com/nahda-construction/AlNahda-ERP/pull/44#issuecomment-7469194661). يبقى النطاق لشركة ومشروع اصطناعيين وخدمة بسطر واحد، بلا ترحيل حي. الدفعة التالية: تسجيل محضر قبول خدمة جزئي كدليل مستقل بلا أثر مالي أو مخزني. |
| الميزانية الداخلية | [#25](https://github.com/nahda-construction/AlNahda-ERP/pull/25) مسودة؛ قياس BV-T07 الممثل للمكتب غير مستوفى. | مؤجلة حتى استلام أحدث تقرير Codex Local. لا إعادة اختبار أو دمج لهذه الدفعة على أساس هذه الصفحة. |
| قبول تشغيل المكتب | نجحت فحوص Staging والنسخ والاستعادة الآلية؛ ما زال قبول LAN من جهازين، والفحص على مضيف المكتب، والاستعادة من نسخة خارجية على بيئة مستقلة مفتوحًا. | S1-AT-01/02 وS1-14 حسب [سجل الموانع](open_blockers.md#القبول-التشغيلي-المؤجل). لا يعد CI قبولًا ميدانيًا أو إذن تشغيل. |
| الواجهات | تبقى [G2 2A](reference/source/ERP-02_G2_2A_AR.md) و[Master SRS](reference/handover-v1.6/master_srs.md) مرجعَين؛ تجربة الواجهات المنفصلة غير مرجعية. | [دليل إدخال الفاتورة](reference/s2-purch-invoice-entry-01.md) و[اختبار المرحلتين](reference/s2-purch-invoice-browser-flow.md). فحص المتصفح للشريحة الاصطناعية لا يعني اكتمال شاشات المشتريات أو قبول المكتب؛ لا تثبيت صلاحيات أو تشغيل حي من هذه الصفحة. |
| الطلبات المرجعية المفتوحة | [#24](https://github.com/nahda-construction/AlNahda-ERP/pull/24) و[#30](https://github.com/nahda-construction/AlNahda-ERP/pull/30) غير مدمجين. | لا يُفترض أن كل ما فيهما قرار نافذ، ولا تُدمج أو تُعدّل بناءً على تحديث الحالة. |

### شرط إغلاق كل دفعة

حدّث هذه الصفحة عند إغلاق الدفعة قبل اعتبارها منتهية. سجّل ما دُمج مع بصمة الدمج ودليل CI بعده، وما يبقى مسودة مع بصمتها وأدلتها، والمانع إن وجد، والخطوة التالية ومن عليه الدور. افصل بين الفحص الاصطناعي والقبول الميداني والتشغيل الحي. إن اكتمل الدمج بعد إعداد توثيق الدفعة، فحدّث الصفحة بنتيجة ما بعد الدمج دون انتظار الدفعة التالية. هذا السجل لا يمنح إذن تنفيذ أو دمج إضافيًا.

## لقطة الاستئناف في ٤ ديسمبر ٢٠٢٦ (تاريخية)

الهدف النظام الكامل بوظائفه وواجهاته وفق الخطة الأصلية. التطوير والقبول الميداني بالتوازي؛ لا نسخة مصغرة كتسليم بديل. يحصر المانع ما يوقفه، وتُجمع أعمال النطاق المحدد في دفعة، دون إذن عام. راجع [سجل القرار](decisions_ledger.md#مذكرة-تسليم-الإدارة-٤-ديسمبر-٢٠٢٦).

| المسار | الوضع المثبت | الخطوة الممكنة وحدودها |
| --- | --- | --- |
| Sprint 1 المدمج | [#22](https://github.com/nahda-construction/AlNahda-ERP/pull/22) آخر دمج وظيفي؛ [#23](https://github.com/nahda-construction/AlNahda-ERP/pull/23) توثيق. A01–A08 مغلقة في نطاق البديل B التوثيقي فقط وفق [محضر الإغلاق](https://github.com/nahda-construction/AlNahda-ERP/pull/23#issuecomment-7248851039) و[CI على main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46211196681). A09 والقبول الميداني غير مغلقين. | [S1‑14 مراجعة 2](reference/s1-14-office-host-assessment.md) مأذونة تاريخيًا للفحص المحدود؛ لا تشغيل ضمن هذه الدفعة، والفحص مؤجل إلى تنسيق نافذة وإتاحة الجهاز. S1‑AT‑01/02 مؤجلان ويحتاجان إذن الاستئناف الميداني. انظر [الموانع](open_blockers.md). |
| S2-01 | [بطاقة الميزانية عند G3](https://github.com/nahda-construction/AlNahda-ERP/blob/133c398356cf5b1458f88c7cdbccb23168d2456a/docs/reference/s2-01-budget-versioning.md) معتمدة تصميميًا؛ تنفيذ مأذون في نطاق البطاقة فقط. [#25](https://github.com/nahda-construction/AlNahda-ERP/pull/25) مسودة على `c0694c1b4349d8d2927a0a42bbd7d550d3c65138` فوق رأس [#24](https://github.com/nahda-construction/AlNahda-ERP/pull/24) `ba2920a7e47a96f6bc69c40bf8d7cf39381c7e54`. القياس الميداني الأقدم غير مجتاز؛ لا قياس قبول مثبت على الرأس الحالي. | حضّر مطابقة القياس للرأس واطلب إذن استئناف الميدان؛ لا تثبيت للمخطط قبل BV-T07 ولا دمج من دون إذن مستقل. |
| بقية Sprint 2 | [#24](https://github.com/nahda-construction/AlNahda-ERP/pull/24) تضم قرارات معتمدة بحدودها وتصاميم لم تعتمد. [مصدر التكلفة](https://github.com/nahda-construction/AlNahda-ERP/blob/ba2920a7e47a96f6bc69c40bf8d7cf39381c7e54/docs/reference/s2-design-batch.md#مصدر-التكلفة-والتوزيع-والمقارنة) تصميم فقط؛ أول واقعة وآلية التصحيح الجزئي لم تُعتمدا. | راجع التصميم القائم وجدول القرارات؛ لا بطاقة منافسة أو G3 أو برمجة أو FIN ضمن إذن التوثيق. |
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
