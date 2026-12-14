INSERT INTO public.budgets_costelement (id, code, meaning, description, reference_version, active)
SELECT md5('erp:cost-element:v1:' || reference.code)::uuid, reference.code, reference.meaning, '', 1, true
FROM (VALUES
    ('MAT', 'خامات'), ('SUB', 'مقاول باطن'), ('LAB', 'عمالة مباشرة'), ('EQP', 'معدات'),
    ('LOG', 'نقل ولوازم توريد مباشرة'), ('IND', 'تكاليف مشروع غير مباشرة مؤهلة'), ('OTHER', 'تكلفة مستقلة مؤهلة')
) AS reference(code, meaning);

INSERT INTO public.budgets_budgetunit (id, code, meaning, description, reference_version, active, fractional)
SELECT md5('erp:budget-unit:v1:' || reference.code)::uuid, reference.code, reference.meaning, '', 1, true,
       reference.fractional
FROM (VALUES
    ('EA', 'قطعة', false), ('TRIP', 'رحلة أو نقلة', false), ('H', 'ساعة', true),
    ('M', 'متر طولي', true), ('M2', 'متر مربع', true), ('M3', 'متر مكعب', true),
    ('KG', 'كيلوجرام', true), ('TON', 'طن متري', true), ('L', 'لتر', true),
    ('DAY', 'يوم', true), ('MONTH', 'شهر', true), ('BAG', 'شيكارة', NULL),
    ('BOX', 'عبوة أو صندوق', NULL), ('SET', 'طقم', false), ('ROLL', 'لفة', NULL)
) AS reference(code, meaning, fractional);
