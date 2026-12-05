from django.db import migrations, models


MARK_APPROVAL_SQL = """
CREATE FUNCTION public.acc_mark_approval_witnessed()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    NEW.approval_witnessed := true;
    RETURN NEW;
END
$$;

-- PostgreSQL orders triggers of the same kind by name: this follows
-- acc_capture_approval_evidence. A failed witness check aborts the insert.
CREATE TRIGGER acc_mark_approval_witnessed
BEFORE INSERT ON public.accounting_journalaudit
FOR EACH ROW WHEN (NEW.event = 'APPROVED')
EXECUTE FUNCTION public.acc_mark_approval_witnessed();

REVOKE ALL ON FUNCTION public.acc_mark_approval_witnessed() FROM PUBLIC;
"""

REVERSE_MARK_APPROVAL_SQL = """
DO $guard$
BEGIN
    LOCK TABLE public.accounting_journaldraft, public.accounting_journalrevision,
        public.accounting_journalline, public.accounting_journalaudit IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM public.accounting_journaldraft)
       OR EXISTS (SELECT 1 FROM public.accounting_journalrevision)
       OR EXISTS (SELECT 1 FROM public.accounting_journalline)
       OR EXISTS (SELECT 1 FROM public.accounting_journalaudit)
    THEN
        RAISE EXCEPTION 'Accounting approval history must be preserved; use a forward repair'
            USING ERRCODE = '23514';
    END IF;
END
$guard$;
DROP TRIGGER acc_mark_approval_witnessed ON public.accounting_journalaudit;
DROP FUNCTION public.acc_mark_approval_witnessed();
"""


class Migration(migrations.Migration):
    dependencies = [("accounting", "0003_approval_evidence")]

    operations = [
        migrations.AddField(
            model_name="journalaudit",
            name="approval_witnessed",
            field=models.BooleanField(default=False, db_default=False, editable=False),
        ),
        migrations.AddConstraint(
            model_name="journalaudit",
            constraint=models.CheckConstraint(
                condition=models.Q(approval_witnessed=False) | models.Q(event="APPROVED"),
                name="acc_witnessed_only_for_approval",
            ),
        ),
        migrations.RunSQL(MARK_APPROVAL_SQL, REVERSE_MARK_APPROVAL_SQL),
    ]
