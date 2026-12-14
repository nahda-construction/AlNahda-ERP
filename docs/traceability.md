# التتبع — مرجع حي

## C09-01 — من الفرصة إلى تسليم العرض المقبول

[#253](https://github.com/nahda-construction/AlNahda-ERP/pull/253) · [عقد G3](reference/c09-01-offers-g3.md) · [دليل الإعادة](evidence/c09-01-offers.md) · [نتائج الرأس المزامن](acceptance_tests.md#c09-01) · [دفع main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49319858078)

- SRS-113/114 وUAT-REC-12 · O1 يوثّق التواصل والمتطلبات والمقاسات ومحضر المعاينة النصي والمتابعة والتفاوض لفرصة واحدة.
- SRS-115/116 وUAT-REC-12 · O2 وO3 يفصلان عرض التصميم والإشراف والإدارة عن إصداري العرض المختلط. النسخة المقبولة تضم 100 م² × 100 جنيه ومقطوعية 3,000 مرة واحدة. ترتبط موافقة المدير وتسجيل الإرسال المحاكى وقبول الممثل المفوّض بختم النسخة نفسها.
- SRS-118 وUAT-REC-13 · O4 وO5 يحفظان المعاينة والتسعير والتصميم الأولي على الفرصة دون تحميل تلقائي عند التحويل. تتبع O6 العزل والسحب والإعادة والتراجع. لا قرار محاسبي للفوز أو الخسارة.

## C05-04 — لوحة الإدارة والتقارير المؤرخة

SRS‑097–112 وUAT‑COST‑09/13 وUAT‑OTH‑05 وAUD‑UAT‑07 بما هو موضح في [#251](https://github.com/nahda-construction/AlNahda-ERP/pull/251) · [عقد G3 والملحق](reference/c05-04-dashboard-g3.md) · [مصفوفة الشمول والإعادة](evidence/c05-04-dashboard.md) · [القبولان المستقلان والمراجعة](https://github.com/nahda-construction/AlNahda-ERP/pull/251#issuecomment-7700731592) · [دفع main المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49298983502). ثبّتت المختبر لوحة إدارة واحدة بمرشحات مركبة وفتح الأصول وتطابق التصدير العربي Excel وPDF مع اللقطة. في شاهد الربح، فصلت المصروفات العامة حتى القطع عن المتبقية، فأثبتت ٤٦٬٠٠٠ ربحًا فعليًا و٥٠٬٠٠٠ متوقعًا سواء كان العام المستقبلي ٢٬٠٠٠ منفصلًا أو مشمولًا مرة واحدة. ٥٢٬٠٠٠ فقط مع دليل عدم وجود عبء إضافي، وإلا يظل المجهول غير متاح. في الشواهد المستقلة، الإتمام المتوقع للتكلفة ٨٤٬٠٠٠، والذمة الباقية ١٠٬٠٠٠ بعد ٢٣٠ يومًا، مع فصل أموال المالك وأجل الاستحقاق عن التوقع، وثبات اللقطة عند التصحيح والعزل بعد سحب الحقوق. قبول اصطناعي فقط. لا ربط تشغيلي شامل أو نشر أو ترحيل أو إذن FIN/SEC أو إقفال GAP‑14. لا اعتماد C09‑01/C11‑01/C11‑03.

## C07-03 — الاعتراف والذمة والقبض المؤيد

CTR-D04 وFIN-9 (سياسة العينة الاصطناعية المأذونة) وPST‑050–065 وUAT‑FIN‑01–07 ضمن حدود الدليل: مطالبات #231 وأصل #229 قبل الاعتراف؛ نفس ذمة الأداء والحق غير المشروط تنتقل لإعادة استعمال تنفيذ ومطابقة #235، لا ذمة جديدة من المحضر. ربط المختبر الاستحقاق والمطالبة وإثبات الأداء بإيصال الذمة نفسه، ثم سلّم الذمة لمسار القبض والمطابقة القائم دون إعادة إدخال. إيراد ٦٠٬٠٠٠ مرة واحدة، وتحصيل ٤٠٬٠٠٠، وبقاء ١٠٬٠٠٠ ذمة و١٠٬٠٠٠ أصل عقد. مقدم منفصل ٢٠٬٠٠٠ قبل الأداء، وبعد أداء ٨٬٠٠٠ بقي التزام ١٢٬٠٠٠. ثبت اختلاف تاريخ الأجل عن التوقع، ورفض تداخل حصص المقدم، وحفظ السابق والتصحيح الموثق أو إحالة ما بلا قاعدة. لا تُعطى المعالجات أو التعديلات غير المأذونة أثرًا تلقائيًا. إقفال مختبري فقط. لا اعتماد FIN أو GAP‑10/11/16، ولا ترحيل أو فوترة أو نشر أو ضرائب أو إتاحة تشغيلية. لا إقفال للوحة C05-04 أو إثبات تقرير أعمار عام بتواريخ قطع متعددة. [#249](https://github.com/nahda-construction/AlNahda-ERP/pull/249) · [عقد G3](reference/c07-03-recognition-g3.md) · [إعادة الاختبار](evidence/c07-03-recognition.md) · [القبولان المستقلان ومراجعة الفرق](https://github.com/nahda-construction/AlNahda-ERP/pull/249#issuecomment-7699265598) · [دفع main المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49288985291).

## C09-02 — تحويل العرض المعتمد وتفعيل المشروع

| المرجع | الدليل المختبري | حد التغطية |
| --- | --- | --- |
| SRS-117 · UAT-REC-13 | مصدر اختبار مستقل بإصدار واعتماد مدير وقبول للنسخة نفسها، ملف تجهيز واحد وأصل محفوظ من دون إعادة إدخال. | لا إثبات دورة CRM أو اتصال أو توقيع خارجي. |
| SRS-119 | عقد بإصدار ومقايسة كمية ومقطوعية مرتبطة وبقاء السابق بعد ملحق نافذ. | لا تسوية أو احتساب أثر مالي. |
| SRS-120 | اكتمال قائمة الجاهزية قبل إنشاء المشروع، استثناء تصريح فقط بسبب موثق، سحب الإذن والتراجع. | شهادات الجاهزية اصطناعية مستقلة؛ لا تشغيل المنتج. |

[#248](https://github.com/nahda-construction/AlNahda-ERP/pull/248) · [عقد G3](reference/c09-02-conversion-g3.md) · [دليل الإعادة](evidence/c09-02-conversion.md) · [القبولان المستقلان ومراجعة الفرق](https://github.com/nahda-construction/AlNahda-ERP/pull/248#issuecomment-7696093300) · [دفع main المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49270344074).

## C01-13 — B2 واعتماد فاتورة المورد

B2‑01–18 وG2 2A §6 و#36 وPST‑002/003/004 وPST‑020/021/024–026 ضمن البيانات الاصطناعية المأذونة: اعتماد النسخة المراجعة والمؤهلة مع حفظ هوية فاتورة B1 الأصلية. في المختبر، سُوّيت استلامات بمبلغ ١٢٬٠٠٠ من المحضرين نفسيهما مرة واحدة؛ وفي العينة الجزئية سُوِّي ٤٬٨٠٠ ثم ٧٬٢٠٠ بلا تكرار. ثبت أثر خدمة مؤهلة بقيمة ٥٠٠ وفصل الوكالة والالتزام والخزينة، وحجب نقص الأهلية والفروق وإعادة المحاولة بلا أثر مكرر. بقيت PST‑004 وPST‑026 محجوبتين دون قاعدة مؤيدة. لا ترحيل حي أو سداد أو تفعيل FIN أو تشغيل أو إقفال GAP. [#241](https://github.com/nahda-construction/AlNahda-ERP/pull/241) · [عقد G3](reference/c01-13-invoice-conversion-g3.md) · [دليل الإعادة](evidence/c01-13-invoice-conversion.md) · [القبولان المستقلان ومراجعة الفرق](https://github.com/nahda-construction/AlNahda-ERP/pull/241#issuecomment-7688558003) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49219309624) · [القبول](acceptance_tests.md#c01-13). لا تعميم لشاهد المختبر على FIN أو صلاحية تشغيل.

## C05-03 — تصحيح وتوزيع التكلفة وإصدارات القطع

DM-D04 وBR‑011/014 وUAT‑COST‑02/04/06/08/10 وCR‑01–16. في المختبر، نقل تخصيص ١٥٬٠٠٠ من ٤٠٬٠٠٠/٢٠٬٠٠٠ إلى ٢٥٬٠٠٠/٣٥٬٠٠٠ لا يزيد إجمالي المصدر ٦٠٬٠٠٠. صحّح مستند مؤيد القيمة منفصلًا بمقدار −١٢٬٠٠٠ إلى صافي ٤٨٬٠٠٠. بقي التقرير السابق وبصمته ومرجعه قابلين للإعادة كما كانا، والتسوية المتأخرة ظهرت في نافذة لاحقة مأذونة. ثبت المشترك غير الموزع والمقارنة ومنع التكرار وتغيير النسخة أو استيفاء إجراء بعد سحب صلاحيته. احتفظت شهادة الحق السابق بمبلغها؛ لا قيد أو قبض أو سداد أو مطالبة أو FIN حي، ولا اعتماد ميزانية أو توقع أو إقفال C05-02. [#239](https://github.com/nahda-construction/AlNahda-ERP/pull/239) · [عقد G3](reference/c05-03-cost-correction-g3.md) · [دليل المختبر](evidence/c05-03-cost-correction.md) · [القبولان المستقلان ومراجعة الفرق](https://github.com/nahda-construction/AlNahda-ERP/pull/239#issuecomment-7687977183) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49215496594) · [القبول](acceptance_tests.md#c05-03).

## C06-05 — إقفال الفترات والقوائم والمطابقة والعكس

G2 2A §6 وPER‑01–08 وFIN‑2/10 وUAT‑FIN‑08/12/13 وCL‑01–22. ثبتت في قاعدتين نظيفتين دورة اعتماد الإقفال الشهري وسنة من ١٢ شهرًا، ومطابقة الأستاذ والمساعدات حسب الطرف والمشروع والقطع. في العينة الاصطناعية أصول ٩٧٠٠ مقابل ذمم ١٠٠٠ وحقوق ٨٧٠٠، وميزان ١١٠٠٠ لكل جانب. ثبتت نتيجة −١٣٠٠ وتدفق خارجي −٣٠٠ بلا احتساب التحويل الداخلي مرتين. أدى عكس مؤيد في يناير إلى تصفير رصيد المورد مع ثبات لقطة ديسمبر وإيصالها. حُجب تبديل الحصص رغم تساوي الإجمالي، والفرق غير المسوّى، وسحب الحق، والاعتماد على سنة ناقصة. قبول مختبري فقط؛ لا تشغيل أو ترحيل أو حسم FIN أو اعتماد ضرائب أو تغيير صلاحيات فعلية. [#237](https://github.com/nahda-construction/AlNahda-ERP/pull/237) · [عقد G3](reference/c06-05-closing-g3.md) · [دليل المختبر](evidence/c06-05-closing.md) · [القبولان المستقلان ومراجعة الفرق](https://github.com/nahda-construction/AlNahda-ERP/pull/237#issuecomment-7687666154) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49213032416) · [القبول](acceptance_tests.md#c06-05).

## C06-03 — تسوية الذمم والقبض والسداد والشيكات

G2 2A §6 وTRS‑02–10 وUAT‑FIN‑09–11 وCT‑01–22. في المختبر فقط: سُوّيت ذمة المورد المؤهلة ١٠٨٠ من أصل #209 على دفعتين ٤٨٠ و٦٠٠ دون إنشاء تكلفة ثانية. من ذمة مستقلة ١٠٬٠٠٠ ثبت تحصيل ٤٬٠٠٠ وباقٍ ٦٬٠٠٠، وفي حالة منفصلة بقي ٢٬٠٠٠ من تحصيل ١٢٬٠٠٠ دون تخصيص؛ لا يتحول الزائد إلى رد أو أثر آخر تلقائيًا. ثبتت قنوات النقد والبنك والمحفظة والشيكات وحالاتها، والمقدم والعهدة والتحويل وربط كل حركة مرة واحدة، ومنع التجزئة والتكرار. أُعيد فتح ٢٣ إيصالًا وطوبقت ٢٠ حركة مع ٢٠ رابطًا في كل قبول مستقل، مع اختبار تعارض وسحب صلاحية وتراجع قبل الالتزام. لا قبض أو سداد أو قيد أو FIN حي، ولا نقل اعتماد تشغيلي من الشاهد. [#235](https://github.com/nahda-construction/AlNahda-ERP/pull/235) · [عقد G3](reference/c06-03-settlement-g3.md) · [دليل المختبر](evidence/c06-03-settlement.md) · [القبولان المستقلان ومراجعة الفرق على الرأس المطابق](https://github.com/nahda-construction/AlNahda-ERP/pull/235#issuecomment-7687136473) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49209780653) · [القبول](acceptance_tests.md#c06-03).

## C06-02 — أثر المصروف والعهد والسلف

SRS‑044/045 وUAT‑REC‑09 وCE‑01–18 وفق G2 2A §6. ثبت سند إداري ومباشر متعدد البنود ومرفقات الأصل، توزيع ٦٠٠/٤٠٠ وباقٍ مشترك مستقل، وعهدة ٥٠٠٠ صُرف منها ٣٤٥٠٫٧٥ ورُدَّ ١٥٤٩٫٢٥ فصار الباقي صفرًا. ثبتت سلف الموظف والمورد والمقاول بلا تكرار للتكلفة، والقرار والأثر الرقابي والإيصال في معاملة واحدة. يبقى ترحيل PST‑033/034/040 وGAP‑13 معلقًا للسياسة النافذة، فلا إثبات لنفقات الشركة الحية أو القيد. [#233](https://github.com/nahda-construction/AlNahda-ERP/pull/233) · [عقد G3](reference/c06-02-expense-custody-g3.md) · [دليل المختبر](evidence/c06-02-expense-custody.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49206052421) · [القبولان المستقلان ومراجعة الفرق](https://github.com/nahda-construction/AlNahda-ERP/pull/233#issuecomment-7686563142) · [القبول](acceptance_tests.md#c06-02).

## C07-02 — إصدار المطالبة والاعتراض والتصحيح

SRS‑053–064، قاعدة عدم احتجاز المالك SRS‑062=B ومعايير CL01–07 من العقد. اعتماد ٤٧٠٠ و٦٠٠ من أصلين مع رفض ٥٠٠٠ والمطالبة المنافسة، وإصدار داخلي بمفتاح لا يتكرر. تصحيح من ١٠٬٠٠٠ إلى ٨٬٠٠٠ بفرق واحد دون إنشاء إتاحة جديدة أو تعديل الحق. المجيب لا يغلق اعتراضه حتى لو اكتسب صلاحية المراجع. ثبت الأرشيف والعزل والتراجع الذري. قبول مختبري فقط؛ لا نشر خارجي أو فاتورة ضريبية أو حق دفع أو أثر مالي حي، ولا إقفال C07‑03 أو FIN/GAP‑16. [#231](https://github.com/nahda-construction/AlNahda-ERP/pull/231) · [عقد G3](reference/c07-02-claims-g3.md) · [دليل المختبر](evidence/c07-02-claims.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49181940479) · [القبول](acceptance_tests.md#c07-02).

## C07-01 — سجل الحق قبل إصدار المطالبة

SRS‑053–064، CTR‑D01–05، BR‑040–046، UAT‑CTR‑01–17. سجل استحقاق تعاقدي اصطناعي بالهوية والنسخة النافذة وبصمات أصل مستقلة: أنواع العقود والملحقات ودفعة مقدمة منفصلة، السابق والمتاح والتصحيح دون ازدواج. أثبت ١١٬٧٠٠ مع سابق ٧٬٠٠٠ ومتاح ٤٬٧٠٠، و٨٨٬٠٠٠ متاحة لنطاق جديد بعد حفظ ٣٠٠٬٠٠٠ سابقة، وأتعاب ثابتة مرة لكل نطاق. مختبر فقط؛ لا مطالبة/نشر أو ترحيل أو تفعيل GAP‑16 أو FIN أو إقفال C07‑02/03. [#229](https://github.com/nahda-construction/AlNahda-ERP/pull/229) · [عقد G3](reference/c07-01-entitlement-g3.md) · [دليل المختبر](evidence/c07-01-entitlement.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49179827497) · [القبول](acceptance_tests.md#c07-01).

## C09-03 — التسليم والضمان والإغلاق في المختبر

SRS‑121–128 وUAT‑REC‑14/15 وUAT‑SCOPE‑04 ضمن التسليم والضمان، وCTR‑D01 لفصل العقد والنطاق. ثبت عقد واحد بإصدار معلوم ونطاقان مستقلان، وقبول جزئي موثق وملاحظة وإصلاح وتحقيق مستقل وملف نهائي وضمان وإيقاف واستئناف وإعادة فتح. حُفظ الإغلاق الفني عند رصيد ٤٠٠٠ وحُجب المالي إلى سند تسوية مستقل ومخصص مع فحص الفئات الأربع. دليل #208 مرجع ثابت لنطاق W2 فقط، دون إعادة اختباره أو توريثه. لا تسوية أو سداد أو ضمان حي أو اعتماد GAP‑21/24 أو تفعيل C06/C07 أو إقفال C09‑01/02. [#227](https://github.com/nahda-construction/AlNahda-ERP/pull/227) · [عقد G3](reference/c09-03-handover-g3.md) · [دليل المختبر](evidence/c09-03-handover.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49177117655) · [القبول](acceptance_tests.md#c09-03).

## C03-05 — تصحيح مستخلص المقاول بعد السداد

SRS‑186/192/193/194 وUAT‑SUB‑04–06 وN07 وPST‑035 وPER‑04. ثبت التصحيح من آخر نسخة سارية بسند دفع مستقل وثابت؛ ٣٥٤٥→٣٤٠٥ بفرق −١٤٠، مع مدفوع ثابت ١٢٠٠ وباقٍ ٢٢٠٥. ثبت عرض زيادة مدفوعة ٢٠٠٠ للمراجعة، وحفظ الفترة المقفلة كمسودة دون أثر، ومنع اعتماد المراجع نفسه بعد تغير دوره وإعادة مطالبة العمل الأصلي من فاتورة أخرى. إقفال مختبري فقط؛ لا ترحيل أو ذمة أو دفع أو استرداد أو نشر أو تفعيل FIN/GAP‑12. [#225](https://github.com/nahda-construction/AlNahda-ERP/pull/225) · [عقد G3](reference/c03-05-correction-g3.md) · [دليل المختبر](evidence/c03-05-correction.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49134913541) · [سجل القبول](acceptance_tests.md#c03-05).

## C03-04 — اعتماد المستخلص والاستحقاق المختبري

BR‑031 وWF‑03/05/07 وSRS‑035/036/196: ثبت اعتماد المدير بعد مراجعة مالية لنفس تقييم #221 وإثبات استحقاق واحد بصافي ٣٥٤٥ من إجمالي ٤٢٠٠. منع التداخل مع شاهد الفاتورة في الاتجاهين، وحجب النسخة المتعارضة مع حفظ الجزء المستقل دون صافي جزئي. مختبر فقط؛ لا ذمة أو قيد أو سداد أو مطالبة مالك أو تفعيل GAP‑12/FIN أو إقفال C03‑05. [#223](https://github.com/nahda-construction/AlNahda-ERP/pull/223) · [عقد G3](reference/c03-04-approval-g3.md) · [دليل المختبر](evidence/c03-04-approval.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49132065663) · [القبول](acceptance_tests.md#c03-04).

## C03-03 — تقييم مستخلص المقاول

BR‑031 وUAT‑SUB وGAP‑09. أُعيد فتح مستخلص لبندين بوحدتين ومقطوعية مستقلة. إجمالي الفترة ٤٢٠٠ وصافي العينة ٣٥٤٥ قبل السداد. ثبت تاريخ العمل، والسعر النافذ، وعدم تعديل السابق، وفروق التقريب ٠٫٣٣ ثم ٠٫٣٤ ثم ٠٫٣٣. يحجب نقص أساس المحتجز الصافي لا الحصر. [#221](https://github.com/nahda-construction/AlNahda-ERP/pull/221) · [عقد G3 وتصويب المثال](reference/c03-03-valuation-g3.md) · [دليل الاختبار](evidence/c03-03-valuation.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49129618157) · [سجل القبول](acceptance_tests.md#c03-03). مختبر فقط؛ لا اعتماد إداري للمستخلص أو ذمة أو قيد أو دفع، ولا إقفال GAP‑12/FIN أو C03‑04/05.

## C02-06 — المرتجعات والتالف والفاقد

SRS‑027/175/187–190 وINV‑D01–05 وBR‑026 وUAT‑INV‑02/14. ثبت الرد بتكلفة الصرف (٢٢/٢٤٠٠)، ومرتجع المورد (١٨/١٩٨٠) مع إحالة فرق الإشعار ٤٠، وحجز التالف ثم خصم الفاقد أو الإتلاف مرة واحدة. الجرد والفقد تنافسا على واقعة مشتركة داخل المختبر فقط. لا اتصال حي بالجرد، ولا تحميل مسؤولية أو تغيير ذمة أو قيد أو قبول GAP‑15/FIN أو SEC/G4. [#219](https://github.com/nahda-construction/AlNahda-ERP/pull/219) · [عقد G3](reference/c02-06-returns-g3.md) · [دليل المختبر](evidence/c02-06-returns.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49125995656) · [القبول](acceptance_tests.md#c02-06).

## C02-05 — الجرد والتسوية الرقابية

SRS‑027/190 وBR‑026 وUAT‑INV‑16. محضر جرد مؤرخ؛ لا تعديل عند العد؛ حركة واحدة مرتبطة بعد اعتماد المدير، من ٥٠/٥٠٠٠ إلى ٤٨/٤٨٠٠. هوية القطعة المعينة وتكلفتها من سندها، وحجب التسوية عند غياب السند أو غلق الفترة. لا تحميل مسؤولية أو قيد أو إقفال GAP‑15/FIN. [#217](https://github.com/nahda-construction/AlNahda-ERP/pull/217) · [عقد G3](reference/c02-05-stocktake-g3.md) · [دليل المختبر](evidence/c02-05-stocktake.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49115683617) · [القبول](acceptance_tests.md#c02-05).

## C05-01 — إصدارات الميزانية والقوالب وربط المقايسة

SRS‑001–005 و009/011/012، وCTR‑D02 وUAT‑REC‑01 وAUD‑UAT‑01. [#243](https://github.com/nahda-construction/AlNahda-ERP/pull/243) · [دفع الميزانية المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49246614953) · [#247](https://github.com/nahda-construction/AlNahda-ERP/pull/247) · [عقد G3](reference/c05-01-template-mapping-g3.md) · [دليل المختبر](evidence/c05-01-template-mapping.md) · [القبولان المستقلان ومراجعة الفرق](https://github.com/nahda-construction/AlNahda-ERP/pull/247#issuecomment-7695375264) · [دفع main المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49264827923) · [القبول](acceptance_tests.md#c05-01). ست هويات WorkNode مستقلة في مشروعين مع ثبات أصل V1 بعد تخصيص المشروع واعتماد V2. ربطت المقايسة بالكميات والحصص: ٦٬٧٥٠ + ٤٬٠٠٠ + ٢٬٢٥٠ = ١٣٬٠٠٠ دون ازدواج. قرأ المختبر إصدارات الميزانية الأصلية والنافذة بأوامر #243 واحتفظ بالسابق عند إعادة الربط. التكييف مختبري وليس واجهة تشغيل أو ترحيلًا ماليًا. لا إقفال FIN أو قبول مكتب أو تغيير #25.

## C08-02 — الإنجاز واليوميات والتكلفة في المختبر

SRS‑008/070–073/076–079/107 وشق UAT‑OTH‑01 وUAT‑SCOPE‑01 وAUD‑UAT‑06؛ EP‑01–20 يربط مصدر الجدول والتكلفة ويتيح الاعتماد الداخلي فقط. [#246](https://github.com/nahda-construction/AlNahda-ERP/pull/246) · [عقد G3](reference/c08-02-progress-g3.md) · [دليل المختبر](evidence/c08-02-progress.md) · [القبولان ومراجعة الفرق](https://github.com/nahda-construction/AlNahda-ERP/pull/246#issuecomment-7694657299) · [دفع main المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49260090115) · [القبول](acceptance_tests.md#c08-02). GAP‑23 وGAP‑14 مفتوحتان تشغيليًا.

## C08-01 — المسار الحرج والتقويم في المختبر

SRS-066–069 و074/075/078؛ الشق الزمني من UAT-OTH-01 وUAT-SCOPE-01 وAUD-UAT-06. ربط تقويم عمل وفواصل وتبعيات وخط أساس ومراجعة لاحقة دون محو التاريخ، وسجل مخاطر وتأخير ومصادر توريد وموارد. [#215](https://github.com/nahda-construction/AlNahda-ERP/pull/215) · [عقد G3](reference/c08-01-cpm-g3.md) · [دليل المختبر](evidence/c08-01-cpm.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49107752385) · [القبول](acceptance_tests.md#c08-01). لا استنتاج لإقفال C08-02 أو GAP‑23 أو EVM.

## C08-06 — العهد والاحتياج والتكلفة والإنتاجية في المختبر

SRS‑154–163 و170 وBR‑032/PST‑039، UAT‑COST‑12 وUAT‑SCOPE‑03 وشق المعدات من UAT‑OTH‑04. فصل مصادر التقدير والفعلي والإيجار والوقود والمشغل، وتحميل واحد وسجل العهد والصيانة والنقل. [#213](https://github.com/nahda-construction/AlNahda-ERP/pull/213) · [عقد G3](reference/c08-06-equipment-g3.md) · [دليل الإعادة](evidence/c08-06-equipment.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49105200920) · [القبول](acceptance_tests.md#c08-06). لم تُقفل C08-01/02 أو GAP‑26/13 أو FIN.

## C08-05 — مصادر العمالة والأجر في المختبر

SRS-146–153/169 وBR-032، شق العمالة من UAT-COST-11 وUAT-OTH-04: مصدر حضور/إنتاج مؤهل، كشوف دورية ومراجعة وسلف وتوزيع بلا ازدواج، وإحالة C06 بلا ترحيل حي. [#211](https://github.com/nahda-construction/AlNahda-ERP/pull/211) · [عقد G3](reference/c08-05-labour-g3.md) · [دليل المختبر](evidence/c08-05-labour.md) · [دفع main المطابق قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49102817446) · [القبول](acceptance_tests.md#c08-05). لا يغلق مسار المعدات أو GAP‑26/13.

## C02-07 — انتقال الملكية والتقييم في المختبر

INV-D05 وBR-024 وWF-08 وUAT‑INV‑13 لرقابة أهلية وحقوق الطرفين والقبض الجزئي، وINV-D01 وDM-D05=B لتقييم المستلم وفصل السند والمقابل وتصحيح المصدر دون انتشار. [#210](https://github.com/nahda-construction/AlNahda-ERP/pull/210) · [عقد G3](reference/c02-07-owner-transfer-g3.md) · [دليل الإعادة](evidence/c02-07-owner-transfer.md) · [دفع main المطابق، شرط قبل الإقفال](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49101167155) · [نتائج القبول](acceptance_tests.md#c02-07--انتقال-بين-المالكين). لا إقفال GAP‑08/15/17 أو FIN تشغيليًا.

## C02-04 — الاستلامات غير المفوترة في المختبر

[ربط الحركة المادية #166](https://github.com/nahda-construction/AlNahda-ERP/pull/166)؛ DEC‑02/FIN‑5 وPST‑002/003/004 وPST‑020/021/024–026 في حدود [العقد](reference/c02-04-grni-g3.md)، واختبارات المطابقة الجزئية والكاملة وحجب الفرق وفق DM‑D05=B. [#209](https://github.com/nahda-construction/AlNahda-ERP/pull/209) · [العقد](reference/c02-04-grni-g3.md) · [دليل الإعادة](evidence/c02-04-grni.md) · [دفع main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49099687927) · [نتائج القبول](acceptance_tests.md#c02-04). لا تشغيل حي أو اعتماد FIN أو تفعيل C01-13 أو إقفال C02-07.

## C08-04 — الجودة والتسليم في المختبر

SRS‑134/136/137–141/144/145 وUAT‑REC‑18/19 وشق التسليم من UAT‑REC‑20. يحفظ فحص الرفض ثم التصحيح وإعادة الفحص والأصول؛ إحالتا SRS‑142/143 محفوظتان بلا حكم بالإقفال أو تنفيذ آثار. [#208](https://github.com/nahda-construction/AlNahda-ERP/pull/208) · [العقد](reference/c08-04-quality-g3.md) · [دليل الإعادة](evidence/c08-04-quality.md) · [دفع main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49097752889) · [نتائج القبول](acceptance_tests.md#c08-04).

## C08-03 — مكتبة الرسومات والاستفسارات في المختبر

ربط UAT-REC-16 و17 وSRS-129–133/135 بالنسختين والتوزيع وسحب التداول والارتباط بالأصل، وشق الأصول المختبرية من UAT-REC-06 وSRS-214/216/234 بتطابق بايتات DWG وPDF ومنع الإتاحة خارج النطاق. [#206](https://github.com/nahda-construction/AlNahda-ERP/pull/206) · [عقد G3](reference/c08-03-drawings-g3.md) · [دليل الإعادة](evidence/c08-03-drawings.md) · [دفع main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49095388320) · [نتائج القبول](acceptance_tests.md#c08-03). بقيت SRS-134=B وتعليمات الموقع SRS-142 وGAP‑25/27 وSEC خارج هذا الإثبات.

## C06-04 — المطابقة المختبرية

SRS-047/051/235 وUAT-REC-10 والجزء المنطبق من UAT-REC-06 وUAT-SCOPE-05. [عقد الشمول](reference/c06-04-reconciliation-g3.md) · [القبول المستقل](acceptance_tests.md#c06-04) على [`e416cf802db39a241176a2d5e26de068f877da6d`](https://github.com/nahda-construction/AlNahda-ERP/pull/203/commits/e416cf802db39a241176a2d5e26de068f877da6d) · [#203](https://github.com/nahda-construction/AlNahda-ERP/pull/203) · [دفع main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49081604521) · [دليل الإعادة](evidence/c06-04-reconciliation.md).

## C02-08 — التصحيح داخل مجموعة المصدر

[العقد](reference/c02-08-local-correction-g3.md) · [النتائج والإيصالات](acceptance_tests.md#c02-08). يربط INV-D02 وDM-D05=B وBR-025 بـUAT-INV-06–09 لتوزيع الأثر داخل المصدر وحفظ فرق التحويل دون تغيير الوجهة. يربط SRS-184 بـ10R و10I لترتيب الحركات بتاريخ الواقعة مع حفظ تاريخ التسجيل وإعادة حساب الرصيد، وSRS-183 بـ11 لمسودة المغلق فقط. يربط SEC-UAT-18 وUAT-DB-07 بالتحقق من الحق بعد الانتظار، وتغير النسخة، والتكرار والرجوع الذري. لا يمد الدليل إلى العبور أو القطع المحددة أو التصحيحات المركبة.

## C11-02 — مطابقة بيانات البداية في المختبر

[القرارات SRS-222–229 و231–232](reference/handover-v1.6/decisions_ledger.md#L260-L270) · [عقد C11-02](reference/c11-02-import-g3.md) · [أدلة القبول والبصمات](acceptance_tests.md#c11-02) · [دليل الإعادة](evidence/c11-02-trial.md).

| شرط القبول | الدليل في #200 |
| --- | --- |
| جرد المصادر والحقول والأكواد والوحدات وربط مستند المشروع وبنده | [قالبا Excel وCSV](../tests/c11_formats.py) و[شاشة المعاينة](../tests/c11_trial.html). ستة ملفات اصطناعية معلومة |
| [UAT-MIG-01/02](reference/handover-v1.6/acceptance_tests.md#L206-L207) و[REC-05/07](reference/handover-v1.6/acceptance_tests.md#L438-L440) | [المطابقة](../tests/c11_domain.py) تربط الملكية بمجموعة التقييم وتفصل الموقع والتاريخ عن التكلفة المحددة والمتوسط. بقي العام بلا مشروع والمالك خارج أصول الشركة |
| [UAT-MIG-03/04](reference/handover-v1.6/acceptance_tests.md#L208-L209) | [القطع والرقابة من #190](evidence/c06-opening-contract.md) و[المحاضر والأرشيف](../tests/c11_archive.sql). صافي واحد دون حركات تاريخية، استثناءات وتصحيح مرتبط بلا محو |
| الأذون والرجوع واسترداد الدليل | [مسار المختبر](../tests/c11_web.py) و[رحلة الشاشة](../tests/c11_browser.py). أثبت القبولان ثبات الأعمال والأذون والتراجع الذري. بقي التشغيل المقارن SRS-230 واعتماد الأرصدة و[GAP-30](reference/handover-v1.6/open_blockers.md#L45) خارج القبول |

## C04-03 — عزل بوابة المالك في المختبر

[SRS-080 و086–088 و091–092 و214](reference/handover-v1.6/decisions_ledger.md) ← [عقد C04-03](reference/c04-03-owner-isolation-g3.md) ← [مسار البحث](../tests/c04_03_portal/routes.py) ← [الرحلة](../tests/c04_03_portal_browser.py) ← [القبول](acceptance_tests.md#c04-03). يقرأ البحث من قائمة #82 الحالية. يختبر #198 انتهاء صلاحية الروابط عند استبدال النسخة أو سحبها وفق #83. يبقى أصل الحصر في #186 داخليًا، وملف الرد الخاص في #184 خارج نتائج البحث وتصدير التقرير.

## C10-03 — هوية الجلسة وحق الملف الخاص

[SRS-212–216](reference/handover-v1.6/decisions_ledger.md#L250-L254) و[SEC-UAT-07/08](reference/handover-v1.6/workflows_and_security.md#L371-L372) ← [دليل الإعادة](evidence/c10-03-identity.md) · [سجل القبول والتوقيت](acceptance_tests.md#c10-03) · [مطابقة الشمول](https://github.com/nahda-construction/AlNahda-ERP/pull/196#issuecomment-7666726676) ← [#196](https://github.com/nahda-construction/AlNahda-ERP/pull/196) عند `ade5b10c656b35d9c578da6cccbef36d59906641` · [دفع main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49071815346).

يربط [اختبار المتصفح](../tests/c10_03_browser.py) صلاحية الحساب والمشروع والإصدار بقرار [الخادم](../apps/access_control/synthetic_c10/identity.py) و[فحص البايتات](../apps/access_control/synthetic_c10/private_png.py). يغطي الشاهد ضابط العينة في SRS-216=A. قبول مختبري فقط. تبقى الأنواع الهندسية والمكتبية وربطها في C08-03. لا اعتماد لفحص عام أو سياسة استرداد أو تشغيل خارجي، ولا إقفال GAP-27 أو SEC أو C04-03.

## C10-04 — التكامل الداخلي

[SRS-203 وSRS-236](reference/handover-v1.6/decisions_ledger.md) ← [معايير S1-11](reference/source/S1-10_S1-11_Printing_and_Internal_API_AR.md) و[#15](https://github.com/nahda-construction/AlNahda-ERP/pull/15) ← [عقد القبول](reference/c10-04-integration-g3.md) ← [#194](https://github.com/nahda-construction/AlNahda-ERP/pull/194) عند `e27e3f79421cdc731f7fe4956010842e32cdc295` و[دفع main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49069361292).

يربط [قبول المتصفح](../tests/c10_04_integration_acceptance.py) [المسارات الأربع](../apps/internal_api/api.py) و[حق الوثيقة](../apps/internal_api/access.py) بـ[خدمة المسودة المشتركة](../apps/test_transactions/services.py) وبصمة الإيصال والسحب والتاريخ. يجمع [المشغّل](../tests/run_c10_04_integration.sh) هذه الرحلة واختبارات S1-11 القائمة للتزامن والرجوع. راجع [سجل القبول والتوقيت](acceptance_tests.md#c10-04) و[دليل الإعادة](evidence/c10-04-integration.md).

## C10-01 — حق الموقع في مسودة اختبارية

[SRS-081–085 وSRS-093](reference/handover-v1.6/decisions_ledger.md#L119-L131) و[#120](https://github.com/nahda-construction/AlNahda-ERP/issues/120) ← [العقد المثبت](https://github.com/nahda-construction/AlNahda-ERP/blob/f2149c3eb29c7098c6cfccf4696e29eee9821600/docs/reference/c10-01-permissions-g3.md) و[قرار الإدارة](https://github.com/nahda-construction/AlNahda-ERP/pull/189#issuecomment-7665166422) ← [#192](https://github.com/nahda-construction/AlNahda-ERP/pull/192) عند `c7f1306ca8f4b882eb041a458a87075ffa1b27c3` · [اختبارا قبول الشاشة](https://github.com/nahda-construction/AlNahda-ERP/pull/192#قبولان-مستقلان-على-الرأس-المحدد) · [دليل الإعادة](evidence/c10-01-permissions.md) · [دفع main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49065341265).

يربط [سجل القبول](acceptance_tests.md#c10-01) الشاشة والموقع والمجموعات برحلتي pair وteam، والتفويض والتاريخ باختباري functional وconcurrency. فُحص التشكيلان في كل قبول. يظل حق #33 العام ظاهرًا بصفته العامة، والتقييد المختبري خاص بالمهمة على الخادم. لا إقفال شامل لـ#120 أو تفعيل تشغيلي.

## C06‑01 — عقد محرك الترحيل وقوالب الافتتاحيات المختبرية

[#190](https://github.com/nahda-construction/AlNahda-ERP/pull/190) عند `0abc99aa6dc35465e89392d091a05c0fc6a3d0f3`؛ [فحص الدفع المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49061553659)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/190#issuecomment-7664918560)؛ [الدليل](evidence/c06-opening-contract.md). ثبتت ستة مساعدات وثمانية قوالب افتتاحية، ودليل رقابة مستقل مع فرق الأطراف، ودفعة PREPARED واحدة من قناتين متزامنتين على أصل موثق. ثَبَت التراجع بعد INSERT وقبل COMMIT، والحق التاريخي لا يفتح كتابة جديدة، وثبات جداول الأعمال والأذون. إقفال مختبري فقط. لا ACC_POST أو ترحيل أو اعتماد أرصدة فعلية أو فتح FIN. C01‑13 وC02‑04 لا تتحرران تلقائيًا، وC11‑02 وتجربة التشغيل وفحصها خارج الشاهد.

## C04‑01 — تقرير المالك من دليل فني مؤهل، اعتماد ونشر الساري

[#186](https://github.com/nahda-construction/AlNahda-ERP/pull/186) عند `127e067fd970e6ce50fe716bae74ee0d283a7cd3`؛ [فحص الدفع المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49053758184)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/186#issuecomment-7663947393)؛ [الدليل](evidence/c04a-source-evidence.md). التُقطت شهادة R2 بعد الاعتماد من المصدر الأصلي #173 قبل تنظيفه، وربطت في حاضنة #175 قبل اعتماد المسودة. ثبت قياس ٢٠ م² لـA و١٥ م ط لـB دون جمع وحداتهما، ونشر الساري وتأشيره ثم الاستبدال والتصحيح والسحب دون إرث أو إحياء A1 أو تغيير B1. إقفال مختبري فقط مع #175، لا نشر خارجي أو تشغيل فعلي أو FIN أو SEC. تبقى C04‑03 وGAP‑20/27 وC10‑03 قيودًا للتشغيل الخارجي.

## C04‑02 — SRS‑087/088/089/214: الملاحظة وإصدار التقرير والملف المأذون

[#184](https://github.com/nahda-construction/AlNahda-ERP/pull/184) عند `9fc0799cd8affe969587a40c4626d3f29ffe7959`؛ [فحص الدفع المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49049281788)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/184#issuecomment-7663325215)؛ [الدليل](evidence/c04b-note-files.md). ردّان مختلفان مصرح بهما بإيصالين أصليين منفصلين؛ الثالثة داخلية. ملف PNG أصلي يختاره المدير للرد الأول وحده؛ تطابقت البصمة من المتصفح ومن اتصال مستقل، ولم يظهر للمخول بالتقرير وحده أو على المسار العام. تصحيح أصيل إلى A2 باعتماد ونشر مستقلين، بلا توريث أو إحياء عند السحب وبلا تكرار. يُقفل C04‑02 في المختبر مع شاهد #177؛ تبقى C04‑01/03 وGAP‑20/SEC والنشر الفعلي خارج النتيجة. لا تشغيل حي أو FIN أو إقفال دورة C04 كلها.

## C02‑07 — DM‑D01 وBR‑023/024: إثبات Specific ID دون تغيير المالك

[#182](https://github.com/nahda-construction/AlNahda-ERP/pull/182) عند `ed9b10069ac05bbb600c98ce04b29355dded99ca`؛ [فحص الدفع المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49045592798)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/182#issuecomment-7662792153)؛ [الدليل](evidence/c02-specific-allocation.md). بقي أصلَا الاقتناء ٢٥٠/٢١٠ ثابتين؛ بعد نقل U2 بتكلفتها ١٥٠ أصبحت الحيازة ١٠٠/٣٦٠، ثلاث قطع بقيمة ٤٦٠ لنفس المالك. ثبتت المعاملة بلا تكرار، ورفض نقص التغطية والرصيد خارج النطاق، وسحب الحق ونقطتا الرجوع. شاهد مختبري فقط. يبقى C02‑07 مفتوحًا لنطاق النقل والقيمة والحقوق بين ملاك مختلفين وفق الموافقات النافذة؛ لا إذن إضافي أو FIN/GRNI/PST‑007 أو إقفال UAT‑INV‑02/03 أو تشغيل.

## C02‑07 — BR‑024 وUAT‑INV‑04: شاهد العبور الجزئي

[#180](https://github.com/nahda-construction/AlNahda-ERP/pull/180) عند `565c3f6aaced84d57ebbf1bd43e8d2caf542b748`؛ [فحص الدفع المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49040832473)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/180#issuecomment-7662071157)؛ [الدليل](evidence/c02-same-group-transit.md). في نفس المجموعة والمالك: أرسل ٨ ثم استلم ٣ و٥ بدليلين. A/B/T من ١٥/٥/٠ إلى ٧/٥/٨ ثم ٧/٨/٥ ثم ٧/١٣/٠. قيمة العبور ٨٨٠ ثم ٥٥٠ ثم صفر؛ ثابت ٢٠/٢٢٠٠/١١٠. SU الأصلي رفض ٨ عند متاح ٧، وثبت الرجوع بعد التحديث وعدم تكرار الوصول. لا تشغيل أو FIN/GRNI أو نقل ملكية. يظل C02‑07 مفتوحًا للأدلة الباقية، منها Specific ID بين المجموعتين وتغيير الملكية بضوابطه؛ لا زيادة في العد.

## C04‑02 — SRS‑087/088/089: شاهد المتابعة والرد والتصحيح

[#177](https://github.com/nahda-construction/AlNahda-ERP/pull/177) عند `6f21a1077bf51adf07cc23d57954324799c0fecb`؛ [فحص الدفع ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49034350484)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/177#issuecomment-7660990411)؛ [دليل الإعادة](evidence/c04b-owner-followup.md). ملاحظة أصلية واحدة من #80 وإيصال #93، ثم تعيين مسؤول ورد وإغلاق داخلي. ينشر المدير مقتطفًا منفصلًا لصاحب الملاحظة على النسخة السارية فقط. يتصل طلب تغيير حقيقي بـA1 وينشئ A2 باعتماد ونشر مستقلين، دون توريث الرد أو التأشير. يبقى إثبات عزو الرد عند تعدد الملاحظات والملفات المأذونة؛ لا ظهور تاريخ للمالك، ولا SEC أو تشغيل أو أثر مالي من هذا الشاهد.

## C04-01 — شاهد أصلين وتأشير استلام في المختبر

[SRS‑087/088](reference/handover-v1.6/decisions_ledger.md) ← [عقد G3](reference/c04a-owner-two-origins-g3-commissioning.md) ← [#175](https://github.com/nahda-construction/AlNahda-ERP/pull/175) عند `c34590776b0fed9594f475f3b5a202fbfe344d25`؛ [فحص الدفع المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49028246330)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/175#issuecomment-7660072597)؛ [دليل المختبر](evidence/c04a-owner-two-origins.md). تقريران أصليان A1 وB1 في مشروع واحد؛ الاعتماد الداخلي لا ينشر. ثُبت تأشير واحد على A1، ثم الاستبدال النصي إلى A2 من طلب تعديل حقيقي لا يرث التأشير. سحب A2 لا يرجع A1 ولا يغير B1، مع حفظ التاريخ داخليًا. اجتاز الشاهد والانحدار وbackfill مستقلًا على PostgreSQL 18.7 وChromium 158. شاهد لمنظومة النشر والتأشير في المختبر؛ لا إقفال C04‑01 كاملًا دون الأدلة المؤهلة، ولا رد أو مرفقات أو إتاحة تشغيلية أو SEC أو أثر مالي. تأشير الاستلام ليس موافقة على المحتوى أو اعتمادًا ماليًا.

## C03-02: حصر بندين من مصدرين أصليين — الجزء الفني من #116

[SRS‑031/032/033](reference/handover-v1.6/decisions_ledger.md) ← [عقد G3](reference/c03c-technical-two-item-g3-commissioning.md) ← [#173](https://github.com/nahda-construction/AlNahda-ERP/pull/173) عند `9d8e6b405dd4a9a389b2387b10cce3b1c685ea23`؛ [فحص الدفع المطابق](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49022673063)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/173#issuecomment-7659311145)؛ [دليل المختبر](evidence/c03c-technical-two-item.md). أمر إسناد أصلي ببندين؛ أصل قياس وتحقق لكل بند في المتصفح. حُجبت R1 عند تعليق B، وحُجبت مصادره غير المطابقة. ثَبَت A وR1 في R2 لنفس المسودة؛ ٢٠ م² و١٥ م ط دون جمع الوحدتين، وقرار فني واحد. نجحت الإعادة المستقلة للمتعدد والأحادي #171 و#51/#130 على PostgreSQL 18.7 وChromium 158. يُقفل نطاق C03‑02 الفني في المختبر مع #171 فقط. تبقى #116 لما لم يُثبت في المستخلص وغيره، وGAP‑12/13 وFIN وقبول التشغيل منفصلة؛ لا صافي أو استحقاق أو صرف.

## C03-02: أصل الإسناد ومسودة الحصر الفنية في المختبر

[SRS‑031/032/033](reference/handover-v1.6/decisions_ledger.md) ← [عقد G3](reference/c03b-technical-draft-writer-g3-commissioning.md) ← [#171](https://github.com/nahda-construction/AlNahda-ERP/pull/171) عند `f3842c691ca19f5199ba3034354c19fa56310af5`؛ [فحص الدفع المطابق على main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49018197677)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/171#issuecomment-7658595505)؛ [دليل المختبر](evidence/c03b-technical-draft-writer.md). إذن سابق مستقل وإصدار سند أصلي مرتبط بتكليف #51 في معاملة واحدة. R1 = ٢٠ م² وحجب المصدر B المعلق وإرجاع مسبب بعد سحب إذن المُعد؛ تحقق B في #51 رفع نفس المسودة إلى R2 = ٣٥ م² وقرار فني واحد مع بقاء R1. أُعيدت #51 و#130 مستقلاً على PostgreSQL 18.7 وChromium 158. لا أثر مالي أو تشغيل. تبقى #116 وC03‑02 مفتوحتين: بندان مستقلان بوحدتين من مصدرين متحققين في مستند واحد. اختبار البند الواحد لا يعاد بلا تغير، ولا ينشئ تكليفًا جديدًا.

## C02-07: تخصيص نفس المالك وصرف SU في المختبر

[UAT‑INV‑03/17](reference/handover-v1.6/acceptance_tests.md) وDM‑D01/INV‑D05/BR‑024 ← [عقد الاختبار](reference/c02-same-owner-allocation-g3-commissioning.md) ← [#169](https://github.com/nahda-construction/AlNahda-ERP/pull/169) عند `f647b67aa3c79aa44164f09165290ea5d827cddb`؛ [فحص الدفع المطابق على main](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/49013834349)؛ [القبول المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/169#issuecomment-7657971998). ثبت في المختبر تخصيص ٣٠ وحدة بقيمة ٦٠٠٠ داخل ملكية الشركة؛ العام ٧٠/١٤٠٠٠ والمشروع ٨٠/١٨٠٠٠. ثم صرف SU الأصلي ١٠ من المشروع بقيمة ٢٢٥٠ بحارس مؤجل يربط حركة ISSUE والسند واعتماد المدير والتدقيق والخصم في معاملة واحدة، أو يرجعها كلها. إجمالي المخزون بعد الصرف ٢٩٧٥٠؛ المخزون مع قيمة الصرف يظل ٣٢٠٠٠. [الدليل](evidence/c02-same-owner-allocation.md). لا نقل ملكية أو أثر مالي أو صلاحيات تشغيل. العبور والاستلام الجزئي وSpecific ID بين المجموعات والنقل بين ملاك مختلفين خارج الشاهد؛ لا إقفال C02-07.

## SRS-023/028 وUAT-PR-02 · سجل أدلة الفاتورة في المختبر

[عقد G3](reference/c01-durable-source-invoice-g3-commissioning.md) · [دليل المختبر](evidence/c01-durable-source-invoice.md) · [#151](https://github.com/nahda-construction/AlNahda-ERP/pull/151) عند `91d1dd61023cad7b7dc118c07488f10ffcbe8d89`؛ [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48971391852)؛ [إعادة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/151#issuecomment-7650974402). مصدر رسمي أو مباشر قائم، أصل ونسخة فحص محفوظان وسقف متاح لكل بند، ومراجعة غير مالية بعد حجب التجاوز. لا إقفال C01 أو #115/#116/#120 أو UAT-PR-02، ولا ترحيل أو صلاحيات تشغيل.

## SRS-028 / #115 و#120 وUAT-PR-02 · الربط من القائمة المعتادة

[SRS-023/028](reference/handover-v1.6/decisions_ledger.md) ← [عقد G3](reference/c01-ordinary-invoice-staging-g3-commissioning.md) ← [دليل Staging](evidence/c01-ordinary-invoice-staging.md) ← [#148](https://github.com/nahda-construction/AlNahda-ERP/pull/148) عند `58338d4c1512eb99048329431e253b2d2a0e378d`؛ [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48953319630)؛ [إعادة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/148#issuecomment-7648417093). لا تشغيل أو منح فعلية أو تخصيص أو ترحيل؛ لا يغلق C01 أو #115/#116/#120 أو UAT-PR-02.

## تخصيص سابق عبر محضرين إلى فاتورة لاحقة · C01-ب / UAT-PR-02

[SRS-023/028](reference/handover-v1.6/decisions_ledger.md) ← [عقد الاختبار](reference/c01b-repeat-invoice-g3-commissioning.md) ← [دليل الفاتورة اللاحقة](evidence/c01b-repeat-invoice.md) ← [#146](https://github.com/nahda-construction/AlNahda-ERP/pull/146) عند `540145017bb125cde17241f12c3fff5517dd2e57`؛ [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48948687654)؛ [إعادة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/146#issuecomment-7647542283). دليل مختبري فقط؛ لا حجز أو مطابقة متزامنة، ولا إقفال لـ C01 أو #116 أو UAT-PR-02.

## C01-ب: بضاعة شراء مباشر قائم إلى مراجعة فاتورة

[SRS-022/023/028](reference/handover-v1.6/decisions_ledger.md) ← [عقد الشراء المباشر](reference/c01b-direct-goods-g3-commissioning.md) ← [دليل الشراء المباشر](evidence/c01b-direct-goods.md) ← [#144](https://github.com/nahda-construction/AlNahda-ERP/pull/144) عند `a6dc377facf220b85d367f4eb10636974ee25893`؛ [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48944858115)؛ [إعادة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/144#issuecomment-7646881775). تسجيل واقعة قائمة وأصلي الشراء والفحص من المصدر، لا تفويض شراء أو قبول تشغيل أو FIN.

## C01-ب: محضران مستقلان للأمر نفسه

[SRS-023 وSRS-028](reference/handover-v1.6/decisions_ledger.md) ← [عقد G3](reference/c01b-two-inspections-g3-commissioning.md) ← [دليل المحضرين](evidence/c01b-two-inspections.md) ← [#142](https://github.com/nahda-construction/AlNahda-ERP/pull/142) عند `1a0d7c217e57c4213affb31afbe7cb386efc947f`؛ [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48940746939)؛ [إعادة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/142#issuecomment-7646174675). إثبات مختبري لقراءة المصدرين وحجب فرق أو فقد مصدر، لا دليل تخصيص سابق عليهما أو إقفال UAT-PR-02.

## C01-ب: ربط فاتورة البضاعة بمصدرها

[SRS-028](reference/handover-v1.6/decisions_ledger.md) و[SRS-020–023](reference/handover-v1.6/decisions_ledger.md) ← [عقد الفاتورة](reference/c01b-formal-goods-invoice-g3-commissioning.md) ← [دليل فاتورة البضاعة](evidence/c01b-formal-goods-invoice.md) ← [#139](https://github.com/nahda-construction/AlNahda-ERP/pull/139) عند `7eb021fcdae19a36d25b473e7e4928eec2f9f06f`؛ [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48931022475)؛ [إعادة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/139#issuecomment-7644315749). إثبات غير مالي، بلا ترحيل أو قبول تشغيل.

## C01-ب: الأمر والفحص من المصدر إلى المحاسب

[SRS-020–023](reference/handover-v1.6/decisions_ledger.md) ← [عقد الأمر والفحص](reference/c01b-formal-order-inspection-g3-commissioning.md) ← [دليل رحلة الأمر والمحضر](evidence/c01b-formal-order-inspection.md) ← [#135](https://github.com/nahda-construction/AlNahda-ERP/pull/135) عند `ef58901b6422aa679e690c565420fb1bdc6a8f88`؛ [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48926358832)؛ [إعادة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/135#issuecomment-7643588911). لا أثر مالي أو مخزني أو شراء فعلي. تبقى صلاحيات التشغيل وقواعد GAP‑18/19/21 منفصلة؛ لا إقفال C01 كاملة.

## C02-أ: النقل الكمي وأثره المزدوج

[SRS-027 وINV-D01/D05](reference/handover-v1.6/decisions_ledger.md) ← [عقد G3 للنقل](reference/c02a-stock-transfer-g3-commissioning.md) ← [دليل اختبار النقل الكمي](evidence/c02a-stock-transfer.md) ← [#132](https://github.com/nahda-construction/AlNahda-ERP/pull/132) عند `b304a41584de8d78c0b0cff9f73f8a562f5773d4`؛ [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48922305631)؛ [تجربة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/132#issuecomment-7642804390). لا إثبات للقيمة أو المتوسط أو الاستلام التشغيلي أو العبور، ولا إقفال UAT-INV-04 أو دورة C02.

## C03-أ: الحصر الفني ومسودته

[عقد اختبار المسودة](reference/c03a-technical-draft-handoff-g3-commissioning.md) ← [دليل المسودة الفنية](evidence/c03a-technical-draft-handoff.md) ← [#130](https://github.com/nahda-construction/AlNahda-ERP/pull/130) على `bc708e8398a4f5c15908af9814d514ed5657357f`؛ [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48920132078)؛ [إعادة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/130#issuecomment-7642424008). تعبئة تلقائية لنفس المسودة الثابتة من زوجين أصليين للقياس والتحقق، واستمرار قراءة المهندس المكلف بعد سحب حق المُعد، دون أثر أعمال من القارئ. لا مستخلص تشغيلي أو اعتماد أو تسعير أو استحقاق مالي أو صلاحية فعلية؛ إنشاء المستخلص وسياسة GAP‑12/13 وقبول التشغيل مفتوحة.

**خريطة الاستئناف للمسارات الحالية:** [حالة المشروع](project_state.md) ← [اعتماد/إذن](decisions_ledger.md) ← [القبول والدليل](acceptance_tests.md) ← [الموانع](open_blockers.md). S2‑01 تُراجع على [بطاقة الميزانية عند G3](https://github.com/nahda-construction/AlNahda-ERP/blob/133c398356cf5b1458f88c7cdbccb23168d2456a/docs/reference/s2-01-budget-versioning.md) و[#25](https://github.com/nahda-construction/AlNahda-ERP/pull/25)؛ مصدر التكلفة في مسودة [#24](https://github.com/nahda-construction/AlNahda-ERP/pull/24)؛ الواجهات من [G2 2A](reference/source/ERP-02_G2_2A_AR.md) و[SRS](reference/handover-v1.6/master_srs.md). لا تغيير لمعرفات التتبع أو شروطها.

## SRS-023 — قراءة البضاعة قبل الفاتورة

[#123](https://github.com/nahda-construction/AlNahda-ERP/pull/123) عند `fa4cfeaa3ce7c9875d6ba45c3c89365a57ba0529`، [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48914393289)؛ [دليل قراءة المحضر](evidence/c01b-goods-receipt-read.md) و[إعادة مستقلة](https://github.com/nahda-construction/AlNahda-ERP/pull/123#issuecomment-7641494721). يثبت مجموع الصنف من لقطة كل محاضره، الأصل النافذ ورفض النسخة القديمة وسحب التكليف في الجلسة نفسها، بلا كتابة أعمال. لا يثبت اعتماد شراء أو صلاحية تشغيلية.

## SRS-028 — تعدد بنود فاتورة الخدمة

ثبت الشاهد في [#121](https://github.com/nahda-construction/AlNahda-ERP/pull/121) و[سجل إثبات البندين](evidence/c01a-multiline-invoice-review.md) و[فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48907903160) بمراجعة غير مالية فقط. اختبار الخدمة ببندين لا يثبت بضاعة أو مطابقة/ترحيل متعدد البنود في التشغيل العادي. معيار قابلية العمل بفريق من حسابين أو أكثر وعدم تكرار الإجراء عند تداخل المنح: [#120](https://github.com/nahda-construction/AlNahda-ERP/issues/120) ضمن C10-أ ثم C11.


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

## الصرف من رصيد قائم C02-أ / SU

[تصميم وإذن G3](reference/c02a-su-g3-commissioning.md) ← [اختبار المتصفح](../tests/c02a_stock_issue_browser.py) و[الاختبارات](../tests/test_c02a_stock_issue.py) ← [دليل التكرار](evidence/c02a-su-stock-issue.md) و[#118](https://github.com/nahda-construction/AlNahda-ERP/pull/118) ← [فحص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48900709236). يغطي اختبارًا اصطناعيًا لصنفين واعتمادًا واحدًا والحجب بعد انتظار القفل واستحالة الخصم الجزئي. يبقى ST والتشغيل المكتبي غير مثبتين.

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

## S2-CST-01 — مصدر تكلفة الخدمة المباشرة

[التصميم المعتمد في G3](reference/s2-design-batch.md#بطاقة-g3-s2-cst-01--مصدر-تكلفة-الخدمة-المباشرة) · [CST-SRC-D01–D10](acceptance_tests.md#قبول-تصميم-مصدر-التكلفة) · [دليل بيئة الاختبار والرجوع](reference/s2-cost-source-operations.md).

[اختبارات سير العمل وPostgreSQL](../tests/test_s2_cst_01_acceptance.py) · [اختبارات الحساب](../tests/test_s2_cst_01_calculations.py). يبدأ اسم كل اختبار تكاملي برقم معيار التتبع، ويبين قسم الأدلة في طلب السحب الحالات الفرعية التي شُغّلت فعليًا.

| المعيار | الدليل المستهدف | الحالة |
| --- | --- | --- |
| CST-SRC-D01 | تداخل أجزاء الإنجاز باتصالين، رفض دليل غير مؤهل وسقف النطاق | دليل التنفيذ على رأس الطلب |
| CST-SRC-D02 | فرق 305/302، الإعادة وتعارض المفتاح، وتزامن السلسلة نفسها | دليل التنفيذ على رأس الطلب |
| CST-SRC-D03 | 33.33/33.34/33.33، القرش الصفري، عكس الأحدث وتبعية معلقة | دليل التنفيذ على رأس الطلب |
| CST-SRC-D04 | نقل القيمة بلا أثر إجمالي، أكبر البواقي وتعادل ثابت، عزل الوجهات | دليل التنفيذ على رأس الطلب |
| CST-SRC-D05 | تثبيت العضوية في التقرير، حالة التأخر والإذن التحليلي البديل | دليل التنفيذ على رأس الطلب |
| CST-SRC-D06 | سباق سلالات الفاتورة، تغطية مصححة وحصة مستقلة | دليل التنفيذ على رأس الطلب |
| CST-SRC-D07 | مسار القرش التاريخي، حدود الخصم، انجراف التوزيع، فشل التدقيق الذري | دليل التنفيذ على رأس الطلب |
| CST-SRC-D08 | حدا النافذة، فجوة وتداخل، ترتيب الالتزام والقطع من اتصالين، وتراجع الاعتماد | دليل التنفيذ على رأس الطلب |
| CST-SRC-D09 | أدوار التطبيق وCSRF وعزل المضيف، اتصال تشغيل مقيد، وترقية/رجوع | دليل التنفيذ على رأس الطلب |
| CST-SRC-D10 | دقة التخزين والقرش عند السعة، 32 وجهة، وترحيلات وانحدار | دليل التنفيذ على رأس الطلب |

## S2-ACC-01 — نواة المحاسبة الاصطناعية

[نص معايير القبول](acceptance_tests.md#قبول-s2-acc-01-الاصطناعي) · [دليل التشغيل والرجوع](reference/s2-accounting-core-operations.md).

[اختبارات المسودة والدور المقيد](../tests/test_s2_acc_01_acceptance.py) · [اختبارات المانع على اتصالات مستقلة](../tests/test_s2_acc_01_anchor.py).

| المعيار | دليل التنفيذ في المسودة |
| --- | --- |
| ACC-VER-01 | هرم الدليل، الحساب التجميعي والمعطل، ثبات مرجع الحساب واسمه التاريخي |
| ACC-VER-02 | أبعاد القيد، مطابقة المورد والمرجع من مصدرين عند القطع، كشف القرش والتبديل المتعادل إجمالًا، عزل نطاق القراءة |
| ACC-VER-03 | فصل المعد، صلاحيتا المدير في الإجراء الذري، الناشر المنفصل، الاعتماد التاريخي والنسخة المتغيرة |
| ACC-VER-04 | التوازن والدقة، الحاجز المؤجل، منع الأثر المكرر وفشل التدقيق والإيصال والمساعد |
| ACC-VER-05 | قفل الفترة، ثبات الأثر، العكس التاريخي الكامل مرة واحدة، وسبق التبعية أو العكس |
| ACC-VER-06 | مثال الاستحقاق والذمة وميزان المراجعة، ومقارنة السداد مكتبيًا خارج دورة الخزينة |
| ACC-DB-01 | التهيئة النظيفة والاتصال المقيد ورفض الكتابة المباشرة وفصل دور تجهيز الاختبار |
| ACC-DB-02 | ترقية عينة #29 وبصمات الجداول السابقة |
| ACC-DB-03 | الرجوع وإعادة التطبيق قبل السجل، ورفض الرجوع بعد مسودة أو تدقيق أو قيد مرحّل |
| ACC-DB-04 | مرساة الإذن في الاتجاهين، سباقات الفترة وهوية السند والتبعية، حفظ الاعتماد التاريخي وثبات الأثر، وذرية المسارين |
| ACC-DB-05 | عضويتان مستقلتان في القطع، أثر الالتزام والرجوع، حدود النافذة والمبالغ والسطور، وفروق المطابقة |

[قرار أثر سحب الصلاحية](reference/s2-accounting-core-g3.md#قرار-أحمد-بشأن-أثر-سحب-الصلاحية) · [قرار مساري الموظفين](reference/s2-accounting-core-g3.md#قرار-أحمد-بشأن-مساري-الموظفين) · [تفويض مرساة الصلاحيات](reference/s2-accounting-core-g3.md#تفويض-مرساة-الصلاحيات-المشتركة).

يتضمن [طلب #31 المدمج](https://github.com/nahda-construction/AlNahda-ERP/pull/31) أدلة الرأس وفحوص CI والمراجعات المستقلة وCodex للنطاق الاصطناعي. لا يمنح الدمج إذن FIN أو قبول المكتب.

## S2-CST-ACC-01 — أول استحقاق لخدمة مباشرة غير مخزنية

[العقد وتغطية القبول](reference/s2-cst-acc-01-service-accrual.md) · [القبول الاصطناعي](acceptance_tests.md#قبول-s2-cst-acc-01-الاصطناعي).

- CST-ACC-01 وشريحة الترحيل من CST-ACC-06 مرتبطان بترحيل المصدر الإضافي واختبارات [حفظ الحدث والرجوع والرفض](../tests/test_s2_cst_01_acceptance.py).
- CST-ACC-02–05 والشريحة المالية من CST-ACC-06 مرتبطة بحزمة [الاعتراف الاصطناعي](../tests/test_s2_cst_acc_01_acceptance.py)، وبترحيل الحجز المشترك وعقد تسجيل العينة. يحفظ [طلب #32 المدمج](https://github.com/nahda-construction/AlNahda-ERP/pull/32) التحقق على الرأس المحدد؛ و[#102](https://github.com/nahda-construction/AlNahda-ERP/pull/102) يثبت عرض دليل التكلفة الأصلية المعتمدة، ولا يحسم قرارات FIN. راجع [سجل أدلة الدمج](project_state.md#أدلة-الدفعات-المدمجة-بعد-75).

## متابعة الاستلام داخل المشتريات · 07.8

[#106](https://github.com/nahda-construction/AlNahda-ERP/pull/106) مدمج عند `56419ddc143afd7e7c4746e2fc248dfae1d51310`؛ [فحوص push على main ناجحة 4/4](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48436906884). أثبت التحقق الاصطناعي المعزول عرض كمية كل محضر بحسب مصدرها، وعرض «غير متاح» بدل حساب متبقٍ من محضر واحد عندما لا تتاح الصورة الكاملة. نطاق الدليل داخلي، ولا يغطي انتقال دليل الشراء للمحاسب أو دورة الفاتورة أو الأثر المالي أو القبول المكتبي.

[#111](https://github.com/nahda-construction/AlNahda-ERP/pull/111) مدمج عند `4ce0c7c5b9202bd9893ac59e38f5a91b2be57a93`؛ [فحوص main ٤/٤](https://github.com/nahda-construction/AlNahda-ERP/actions/runs/48878475286). [التحقق المستقل](https://github.com/nahda-construction/AlNahda-ERP/pull/111#issuecomment-7635256699) على الرأس `763e342f14c42b9a4b0981c7b2eebcdc65d6956d` يثبت دورة C01-أ الاصطناعية: جلب بيانات قبول الخدمة، مطابقة، إرجاع بعد تجهيز وعرض الدليل، دخول جديد وتصحيح وإعادة تقديم، رفض النسخة الأقدم، وقرار ذري واحد للنسخة المؤهلة وفق #44. [شروط القبول](evidence/c01a-service-invoice.md). لا سداد، تشغيل حي، إتاحة افتراضية، أو قبول G4.
