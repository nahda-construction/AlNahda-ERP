from pathlib import Path

from django.db import migrations, models


START = "CREATE FUNCTION public.purch_approve_invoice("
END = "\nREVOKE ALL ON FUNCTION"
REPLAY = """    IF FOUND THEN
        RETURN jsonb_build_object('approved', true, 'replayed', true, 'approval', to_jsonb(approval));
    END IF;"""
PENDING = """    -- The synthetic scenario with distinct known actors is independent of
    -- the undecided purchasing policy for same-actor or unproven preparation.
    IF evidence.prepared_by_id IS NULL OR evidence.prepared_by_id = actor THEN
        RETURN jsonb_build_object(
            'approved', false, 'reasons', '["PREPARER_POLICY_PENDING"]'::jsonb,
            'preparation_status', CASE WHEN evidence.prepared_by_id IS NULL THEN 'UNPROVEN' ELSE 'SAME_ACTOR' END
        );
    END IF;
    INSERT INTO public.purchasing_supplierinvoiceapproval
        (id, invoice_id, evidence_id, approver_id, readiness_fingerprint, approved_at)
    VALUES (gen_random_uuid(), target_invoice, evidence.id, actor, expected_fingerprint, clock_timestamp())
    RETURNING * INTO approval;
    RETURN jsonb_build_object('approved', true, 'replayed', false, 'approval', to_jsonb(approval));"""

REPLAY_WITH_PREPARER = """    IF FOUND THEN
        SELECT * INTO STRICT evidence FROM public.purchasing_invoicenetevidence WHERE id = approval.evidence_id;
        RETURN jsonb_build_object('approved', true, 'replayed', true, 'approval',
            to_jsonb(approval) || jsonb_build_object('prepared_by_id', evidence.prepared_by_id));
    END IF;"""

APPROVE = """    IF evidence.prepared_by_id IS NULL THEN
        RETURN jsonb_build_object('approved', false, 'reasons', '["PREPARER_UNPROVEN"]'::jsonb);
    END IF;
    INSERT INTO public.purchasing_supplierinvoiceapproval
        (id, invoice_id, evidence_id, approver_id, readiness_fingerprint, approved_at, same_preparer_and_approver)
    VALUES (gen_random_uuid(), target_invoice, evidence.id, actor, expected_fingerprint, clock_timestamp(),
            evidence.prepared_by_id = actor)
    RETURNING * INTO approval;
    RETURN jsonb_build_object('approved', true, 'replayed', false, 'approval',
        to_jsonb(approval) || jsonb_build_object('prepared_by_id', evidence.prepared_by_id));"""

GUARD = """
CREATE FUNCTION public.purch_validate_approval_preparer()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM public.purchasing_invoicenetevidence AS evidence
        WHERE evidence.id = NEW.evidence_id AND evidence.invoice_id = NEW.invoice_id
          AND evidence.prepared_by_id IS NOT NULL
          AND NEW.same_preparer_and_approver = (evidence.prepared_by_id = NEW.approver_id)
    ) THEN
        RAISE EXCEPTION 'Invoice approval preparer provenance is inconsistent' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION public.purch_validate_approval_preparer() FROM PUBLIC;
CREATE TRIGGER purch_validate_approval_preparer BEFORE INSERT ON public.purchasing_supplierinvoiceapproval
FOR EACH ROW EXECUTE FUNCTION public.purch_validate_approval_preparer();
"""


def prior_command():
    sql = Path(__file__).with_name("invoice_approval.sql").read_text(encoding="utf-8")
    _, start, rest = sql.partition(START)
    body, end, _ = rest.partition(END)
    if not start or not end or body.count(REPLAY) != 1 or body.count(PENDING) != 1:
        raise ValueError("Missing supplier invoice approval checkpoint definition")
    return start.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION") + body


def install(apps, schema_editor):
    schema_editor.execute(GUARD, params=None)
    schema_editor.execute(
        prior_command().replace(REPLAY, REPLAY_WITH_PREPARER).replace(PENDING, APPROVE), params=None,
    )


def remove(apps, schema_editor):
    schema_editor.execute("""
        LOCK TABLE public.purchasing_supplierinvoiceapproval IN ACCESS EXCLUSIVE MODE;
        DO $guard$
        BEGIN
            IF EXISTS (SELECT FROM public.purchasing_supplierinvoiceapproval WHERE same_preparer_and_approver) THEN
                RAISE EXCEPTION 'Protected same-actor invoice approvals prevent rollback' USING ERRCODE = '23514';
            END IF;
        END
        $guard$;
        DROP TRIGGER purch_validate_approval_preparer ON public.purchasing_supplierinvoiceapproval;
        DROP FUNCTION public.purch_validate_approval_preparer();
    """)
    schema_editor.execute(prior_command(), params=None)


class Migration(migrations.Migration):
    dependencies = [("purchasing", "0004_invoice_approval")]
    operations = [
        migrations.AddField(
            model_name="supplierinvoiceapproval", name="same_preparer_and_approver",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(install, remove),
    ]
