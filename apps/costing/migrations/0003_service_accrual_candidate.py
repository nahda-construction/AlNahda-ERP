import django.db.models.deletion
from django.db import migrations, models


INSTALL = """
CREATE FUNCTION public.cst_capture_accrual_candidate()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    source_revision integer;
    source_content jsonb;
BEGIN
    SELECT request.revision INTO STRICT source_revision
    FROM public.costing_costrequest AS request
    WHERE request.id = NEW.request_id AND request.kind = 'PROOF';

    source_content := jsonb_build_object(
        'effect_id', NEW.id, 'request_id', NEW.request_id, 'scope_id', NEW.scope_id,
        'source_revision', source_revision, 'window_id', NEW.window_id,
        'date', to_char(NEW.performance_date, 'YYYY-MM-DD'),
        'start', NEW.coverage_start, 'end', NEW.coverage_end,
        'quantity', NEW.quantity, 'amount', NEW.amount, 'evidence', NEW.snapshot
    );
    INSERT INTO public.costing_serviceaccrualcandidate (effect_id, source_revision, source_fingerprint)
    VALUES (NEW.id, source_revision, encode(sha256(convert_to(source_content::text, 'UTF8')), 'hex'));
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION public.cst_capture_accrual_candidate() FROM PUBLIC;
REVOKE ALL ON TABLE public.costing_serviceaccrualcandidate FROM PUBLIC;

CREATE TRIGGER cst_capture_accrual_candidate
AFTER INSERT ON public.costing_costeffect
FOR EACH ROW WHEN (
    NEW.classification = 'ORIGINAL' AND NEW.original_id IS NULL
    AND NEW.proof_id IS NULL AND NEW.amount > 0
) EXECUTE FUNCTION public.cst_capture_accrual_candidate();

CREATE FUNCTION public.cst_reject_accrual_candidate_change()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION 'Service accrual candidates are immutable' USING ERRCODE = '23514';
END
$$;
REVOKE ALL ON FUNCTION public.cst_reject_accrual_candidate_change() FROM PUBLIC;

CREATE TRIGGER cst_accrual_candidate_immutable
BEFORE UPDATE OR DELETE ON public.costing_serviceaccrualcandidate
FOR EACH ROW EXECUTE FUNCTION public.cst_reject_accrual_candidate_change();
"""

REMOVE = """
LOCK TABLE public.costing_costeffect IN ACCESS EXCLUSIVE MODE;
LOCK TABLE public.costing_serviceaccrualcandidate IN ACCESS EXCLUSIVE MODE;
DO $guard$
BEGIN
    IF EXISTS (SELECT 1 FROM public.costing_serviceaccrualcandidate) THEN
        RAISE EXCEPTION 'S2-CST-ACC-01 has protected candidates; use a forward repair';
    END IF;
END
$guard$;
DROP TRIGGER cst_capture_accrual_candidate ON public.costing_costeffect;
DROP TRIGGER cst_accrual_candidate_immutable ON public.costing_serviceaccrualcandidate;
DROP FUNCTION public.cst_capture_accrual_candidate();
DROP FUNCTION public.cst_reject_accrual_candidate_change();
"""


class Migration(migrations.Migration):
    dependencies = [("costing", "0002_protected_writes")]

    operations = [
        migrations.CreateModel(
            name="ServiceAccrualCandidate",
            fields=[
                (
                    "effect",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        serialize=False,
                        to="costing.costeffect",
                    ),
                ),
                ("source_revision", models.PositiveIntegerField()),
                ("source_fingerprint", models.CharField(max_length=64)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(source_revision__gt=0, source_fingerprint__regex=r"^[0-9a-f]{64}$"),
                        name="cst_accrual_candidate_source",
                    ),
                ],
            },
        ),
        migrations.RunSQL(INSTALL, REMOVE),
    ]
