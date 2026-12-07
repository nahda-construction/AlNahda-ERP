from pathlib import Path

from django.db import migrations


def install(apps, schema_editor):
    schema_editor.execute(Path(__file__).with_name("synthetic_workflow_posting.sql").read_text(encoding="utf-8"), params=None)


def remove(apps, schema_editor):
    schema_editor.execute("""
        LOCK TABLE public.purchasing_workflow_first_payable IN ACCESS EXCLUSIVE MODE;
        DO $guard$
        BEGIN
            IF EXISTS (SELECT FROM public.purchasing_workflow_first_payable) THEN
                RAISE EXCEPTION 'Workflow payable history forbids rollback' USING ERRCODE='23514';
            END IF;
        END
        $guard$;
        DROP TRIGGER purch_guard_workflow_approval ON public.purchasing_supplierinvoiceapproval;
        DROP TRIGGER purch_guard_workflow_ledger ON public.accounting_ledgerposting;
        DROP FUNCTION public.purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date);
        DROP FUNCTION public.purch_workflow_offer(bigint,uuid,integer,uuid);
        DROP FUNCTION public.purch_workflow_postable(bigint,uuid,uuid,date);
        DROP FUNCTION public.purch_guard_workflow_approval();
        DROP FUNCTION public.purch_guard_workflow_ledger();
        DROP TRIGGER purch_guard_workflow_link ON public.purchasing_workflow_first_payable;
        DROP TRIGGER purch_workflow_intent_completed ON public.purchasing_workflow_post_intent;
        DROP FUNCTION public.purch_guard_workflow_link();
        DROP FUNCTION public.purch_workflow_intent_completed();
        DROP TABLE public.purchasing_workflow_first_payable, public.purchasing_workflow_post_intent;
    """)


class Migration(migrations.Migration):
    dependencies = [("purchasing", "0011_synthetic_invoice_policy")]
    operations = [migrations.RunPython(install, remove)]
