from pathlib import Path

from django.db import migrations


def install_commands(apps, schema_editor):
    directory = Path(__file__).parent
    with schema_editor.connection.cursor() as cursor:
        for filename in ("report_writes.sql", "post_writes.sql"):
            cursor.execute((directory / filename).read_text(encoding="utf-8"))


def remove_commands(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            DO $guard$
            BEGIN
                LOCK TABLE public.accounting_journaldraft, public.accounting_journalaudit,
                    public.accounting_ledgerposting, public.accounting_ledgerline,
                    public.accounting_suppliermovement, public.accounting_postingreceipt,
                    public.accounting_analysiscutoff, public.accounting_postingdependency
                    IN ACCESS EXCLUSIVE MODE;
                IF EXISTS (SELECT 1 FROM public.accounting_journaldraft)
                   OR EXISTS (SELECT 1 FROM public.accounting_journalaudit)
                   OR EXISTS (SELECT 1 FROM public.accounting_ledgerposting)
                   OR EXISTS (SELECT 1 FROM public.accounting_ledgerline)
                   OR EXISTS (SELECT 1 FROM public.accounting_suppliermovement)
                   OR EXISTS (SELECT 1 FROM public.accounting_postingreceipt)
                   OR EXISTS (SELECT 1 FROM public.accounting_analysiscutoff)
                   OR EXISTS (SELECT 1 FROM public.accounting_postingdependency)
                THEN
                    RAISE EXCEPTION 'Protected accounting history prevents destructive rollback'
                        USING ERRCODE = '23514';
                END IF;
            END
            $guard$;

            DROP TRIGGER acc_posting_complete ON public.accounting_ledgerposting;
            DROP TRIGGER acc_posted_journal_complete ON public.accounting_journaldraft;
            DROP TRIGGER acc_immutable_posting ON public.accounting_ledgerposting;
            DROP TRIGGER acc_immutable_ledger_line ON public.accounting_ledgerline;
            DROP TRIGGER acc_immutable_supplier_movement ON public.accounting_suppliermovement;
            DROP TRIGGER acc_immutable_posting_receipt ON public.accounting_postingreceipt;
            DROP TRIGGER acc_immutable_reversal_intent ON public.accounting_reversalintent;
            DROP TRIGGER acc_immutable_posted_journal ON public.accounting_journaldraft;
            DROP TRIGGER acc_no_extra_ledger_line ON public.accounting_ledgerline;
            DROP TRIGGER acc_no_extra_supplier_movement ON public.accounting_suppliermovement;
            DROP TRIGGER acc_no_extra_posting_receipt ON public.accounting_postingreceipt;
            DROP TRIGGER acc_protect_posted_revision ON public.accounting_journalrevision;
            DROP TRIGGER acc_protect_posted_source_line ON public.accounting_journalline;
            DROP TRIGGER acc_protect_posted_audit ON public.accounting_journalaudit;
            DROP TRIGGER acc_keep_reversal_revision ON public.accounting_journalrevision;
            DROP FUNCTION public.acc_verify_posting_trigger();
            DROP FUNCTION public.acc_verify_posted_journal_trigger();
            DROP FUNCTION public.acc_assert_posting_complete(uuid);
            DROP FUNCTION public.acc_immutable_posted_row();
            DROP FUNCTION public.acc_guard_ledger_append();
            DROP FUNCTION public.acc_protect_posted_source();
            DROP FUNCTION public.acc_keep_reversal_revision();

            DROP FUNCTION public.acc_receipt(uuid,integer);
            DROP FUNCTION public.acc_approve_and_post(uuid,integer,integer,uuid);
            DROP FUNCTION public.acc_post(uuid,integer,integer,uuid);
            DROP FUNCTION public.acc_post_locked(uuid,integer,integer,uuid,boolean);
            DROP FUNCTION public.acc_prepare_reversal(uuid,integer,date,text,text);
            DROP FUNCTION public.acc_validate_frozen_revision(uuid);
            ALTER FUNCTION public.acc_validate_base_revision(uuid) RENAME TO acc_validate_frozen_revision;
            DROP FUNCTION public.acc_check_reversal(uuid,date);
            DROP FUNCTION public.acc_open_posting_window(uuid,date);

            DROP TRIGGER acc_cutoff_creation_guard ON public.accounting_analysiscutoff;
            DROP TRIGGER acc_cutoff_complete ON public.accounting_analysiscutoff;
            DROP TRIGGER acc_cutoff_posting_insert ON public.accounting_cutoffposting;
            DROP TRIGGER acc_cutoff_payable_insert ON public.accounting_cutoffpayable;
            DROP TRIGGER acc_posting_dependency_insert ON public.accounting_postingdependency;
            DROP TRIGGER acc_guard_analysis_window ON public.accounting_analysiswindow;
            DROP TRIGGER acc_cutoff_fixed ON public.accounting_analysiscutoff;
            DROP TRIGGER acc_cutoff_posting_fixed ON public.accounting_cutoffposting;
            DROP TRIGGER acc_cutoff_payable_fixed ON public.accounting_cutoffpayable;
            DROP TRIGGER acc_posting_dependency_fixed ON public.accounting_postingdependency;
            DROP FUNCTION public.acc_guard_cutoff_creation();
            DROP FUNCTION public.acc_verify_cutoff_complete();
            DROP FUNCTION public.acc_guard_cutoff_member();
            DROP FUNCTION public.acc_seal_cutoff();
            DROP FUNCTION public.acc_guard_posting_dependency();
            DROP FUNCTION public.acc_lock_report_access(integer);
            DROP FUNCTION public.acc_block_fixed_report_change();
            DROP FUNCTION public.acc_register_posting_dependency(uuid,text,text);
            DROP FUNCTION public.acc_close_company_window(uuid);
            DROP FUNCTION public.acc_create_cutoff(uuid);
            DROP FUNCTION public.acc_guard_analysis_window();
            DROP FUNCTION public.acc_lock_company_windows(uuid);
            DROP FUNCTION public.acc_lock_company_calendar(uuid);
        """)


class Migration(migrations.Migration):
    dependencies = [("accounting", "0006_ledger_and_cutoffs")]

    operations = [migrations.RunPython(install_commands, remove_commands)]
