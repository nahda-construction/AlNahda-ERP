# نتائج القبول ومراجع الاختبار

| البطاقة | الدليل والنتيجة |
| --- | --- |
| S1-01 | [سجل القبول التشغيلي](reference/source/S1-01-acceptance-20261125-022514.log.md) مسترجع؛ سكربت التسليم الخارجي غير مودع. |
| S1-04 | اختبارات العزل والصلاحيات المدمجة تشمل [طلبات HTTP](../tests/test_s1_04_access_http.py) و[سياسات الوصول](../tests/test_s1_04_access_policy.py) و[قيود النماذج](../tests/test_s1_04_access_models.py). يظل نطاق قبول البطاقة كما اعتُمد. |
| CI-01 | نجح فحص PostgreSQL 18 على [طلب السحب #1](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45550371753/job/138989861955). |
| CI-01 | نجح [تشغيل `main` بعد الدمج](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45551265159) عند `485410cd17d0a690f279a93844141da408c9e46a`. تؤكد بيانات الخطوات نجاح فحص الأسرار، والتحقق من إصدار PostgreSQL، وفحوص Django والترحيلات وتطبيقها، وتشغيل اختبارات Django. |
| DOC-01 | معايير القبول تشمل حصر الفرق في الوثائق المصرح بها وفحص المسافات والأسرار والتحقق من طلب السحب ونجاح GitHub Actions. تسجل نتائج التنفيذ في طلب السحب نفسه. |

يتضمن سير العمل `python manage.py check` و`python manage.py makemigrations --check --dry-run` في بيئة الاختبار على PostgreSQL 18. تغييرات DOC-01 وثائقية، وأثرها على الترحيلات معدوم. الرجوع عند الحاجة بعد الدمج يكون بعكس التزام الوثائق.

## أدلة الأتمتة والدفعات اللاحقة

| المرجع | الدليل والحدود |
| --- | --- |
| PR #6 | head `daaad71948b94967b648bc64726cc736441d4901`؛ CI [45625570893](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45625570893)، مراجعة Codex مكتملة بلا ملاحظات، التصحيح تحقق من الدالة الاصطناعية؛ مغلق دون دمج. تقرير Cloud: 30 اختباراً على PostgreSQL 18.7. |
| PR #7 | head `96677d47ec3ff40bce5b1f6e55d23ae9f227ba22`؛ CI [45627127910](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45627127910)، مراجعة مكتملة بلا ملاحظات، دمج `bf7c3f31`؛ [دليل القبول](https://github.com/nahda-construction/AlNahda-ERP/pull/7#issuecomment-7164383093). اختبار دمج إيجابي لا اختبار رفض. |
| CLEAN-01 | تعديل وثائق فقط؛ لا Migration. دليل قبول هذه الدفعة في PR الخاص بها بعد CI والمراجعة والدمج. |
| S1-05 وS1-06 | دُمجتا عبر [#9](https://github.com/nahda-construction/AlNahda-ERP/pull/9)، واجتاز main فحص PostgreSQL 18 بعد الدمج. [النتيجة](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/45698042533/job/139500514695) |

هذا الملف أدلة التنفيذ لا بديل عن RTM واختبارات UAT في Handover.

## سجلات التشغيل المسترجعة

- [قبول S1-01](reference/source/S1-01-acceptance-20261125-022514.log.md): نجاح الاختبارين والصحة وعزل البيئتين وإعادة التشغيل.
- [توافق S1-02](reference/source/S1-02-compatibility-20261125-024553.log.md): S1-02_COMPAT_OK، الترحيلات والقيود والقفل والنسخ والاستعادة.

السجلان تاريخيان؛ لا يعاد تصنيفهما كقبول للرأس الحالي أو قبول إنتاجي.

## أدلة S1-03 وS1-04 المسترجعة
- [S1-03](reference/source/S1-03-acceptance-20261125-031647.log.md): S1-03_ACCEPT_OK، ترقية ورجوع وإعادة تطبيق وصحة HTTP 200.
- [S1-04](reference/source/S1-04-acceptance.log.md): S1-04_ACCEPT_OK، ترقية ورجوع وحفظ بيانات وصحة HTTP 200.
سجلات تاريخية، لا قبول للرأس الحالي. بقية الأدلة في [التتبع](traceability.md).

## أدلة S1-12–16 (استكمال S1-15)

| المرجع | النتيجة وحدودها |
| --- | --- |
| S1-12 | [PR #19](https://github.com/nahda-construction/AlNahda-ERP/pull/19)؛ [CI main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46131790832)؛ S1-12/A01,A02,A03,A04a,A04b,A06,A07 ناجحة في المحاكاة؛ S1-12/A05 والجلسة الميدانية معلقة. |
| S1-13 | [PR #20](https://github.com/nahda-construction/AlNahda-ERP/pull/20)؛ [CI main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46191714121)؛ 15 اختباراً ثم استعادة متكاملة اصطناعية حسب تقرير PR؛ S1-13/A04 الميداني وS1-13/A05 ودليل الإقلاع الفعلي معلقون. |
| S1-14 | [PR #21](https://github.com/nahda-construction/AlNahda-ERP/pull/21)؛ إجراءات وقالب جاهزان؛ S1-14/A01,A02 ونتيجة S1-14/A03 الميدانية غير منفذة، Inconclusive. |
| S1-16 | [PR #22](https://github.com/nahda-construction/AlNahda-ERP/pull/22) · [CI main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/46203272932) · [إغلاق فني](https://github.com/nahda-construction/AlNahda-ERP/pull/22#issuecomment-7247900763)؛ CI على رأس الدمج 4/4، تقرير الرأس 11/11 اختباراً مخصصاً، وS1-16/A01 Excel RTL ناجح بعد إعادة الفتح؛ السبب الأولي غير محسوم. |
| S1-15 | [البطاقة](reference/s1-15-acceptance-consolidation.md) و[المصفوفة](reference/acceptance-trace-s1-12-16.md)؛ تجميع أدلة لا إعادة تشغيل للقبول التاريخي. S1-15/A09 معلق؛ لا قبول Sprint 1. |

CI أعلاه على إصداراته المحددة لا يثبت البيئة الميدانية. تُقرأ حالة اعتماد هذا التحديث من [PR #23](https://github.com/nahda-construction/AlNahda-ERP/pull/23) وسجل الإغلاق؛ إعادة تشغيل CI على PR التوثيقي فحص انحدار، وليس إعادة قبول تاريخي أو ميداني.

## ربط الأدلة وفق GOV-02

[خط أساس Sprint 1](reference/s1-parallel-evidence-baseline.md) يميز أدلة CI والأدلة المحلية والميدانية ويحدد فحوص عدم التراجع وإعادة القبول. معايير البطاقات الست المطروحة في [دفعة التصميم](reference/s2-design-batch.md) مسودات لـG3. تحدد [مصفوفة GAP-09](reference/s2-gap09-decisions.md#مصفوفة-التحقق-المقترحة) نتائج الحالات الممكن اشتقاقها من السياسة المعتمدة إداريًا، بما فيها آخر صرف وتصفير فرق التقريب في UAT-INV-15. تظل الاختبارات حسب اعتماد G3 وFIN عند انطباقه. لا تغيير لحالة S1-14 ولا S1-AT-01/02 ولا A09.

## اختبارات الميزانية وGAP-09 المكمّل المقترحة

[معايير BUD-VER-01–06](reference/s2-design-batch.md#معايير-قبول-بطاقة-الإصدار-المقترحة) تغطي عزل المشروع، ومنع ازدواج إجمالي البند وتفاصيله، وصلاحية المدير دون تجاوز الفصل القائم، والخط الأصلي والإصدارات التاريخية والنفاذ، والتدقيق والتزامن والتراجع. تُختبر حدود السطر والموارد والمستند مستقلّة وفق [حالات E1–E6 وورقة السعة](reference/s2-gap09-decisions.md). تُعرض الحدود للاعتماد بعد إثباتها وقبل تثبيت المخطط. الحالات المقترحة **غير منفذة**.

للقبول اللاحق تُختبر التنبيهات على حدود 80% و90% وفق الضبط. يُختبر رفض طلب التزام متجاوز أو بلا ميزانية قبل إنشائه ما لم يعتمد المدير السبب، مع حفظ فعلي حدث بالفعل وإرساله للمراجعة. تُختبر تسوية الالتزام مع تحقق الفعلي والسداد دون عد مزدوج بعد اعتماد GAP-14. تُختبر أهلية المطالبة التعاقدية واعتماد نشر المالك فيما يخصهما، ومنع ظهور الربحية الداخلية أو تحويل التوقع إلى مطالبة. لا تدخل هذه الحالات في قبول بطاقة الإصدار الداخلية الأولى. لا ترقية لحالات قبول Sprint 1.
