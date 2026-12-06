from importlib import import_module

from django.db import migrations


MANUAL_REVERSAL = """    IF EXISTS (SELECT FROM public.purchasing_manualinvoiceposting WHERE posting_id = NEW.reversal_of_id) THEN"""
LINKED_REVERSAL = """    IF EXISTS (SELECT FROM public.purchasing_manualinvoiceposting WHERE posting_id = NEW.reversal_of_id)
       OR EXISTS (
           SELECT FROM public.accounting_reversalintent AS intent
           JOIN public.accounting_ledgerposting AS original ON original.id = intent.original_id
           JOIN public.purchasing_atomicinvoiceposting AS bridge ON bridge.journal_id = original.journal_id
           WHERE intent.journal_id = NEW.journal_id AND intent.original_id = NEW.reversal_of_id
             AND original.reversal_of_id IS NULL AND bridge.rule_id = scope.invoice_id
       ) THEN"""
ATOMIC_IDENTITY = """        (SELECT rule_id FROM public.purchasing_atomicinvoiceposting WHERE journal_id = target_journal)"""
LINKED_IDENTITY = """        (SELECT rule_id FROM public.purchasing_atomicinvoiceposting
         WHERE journal_id = coalesce((
             SELECT original.journal_id
             FROM public.accounting_ledgerposting AS reversal
             JOIN public.accounting_ledgerposting AS original ON original.id = reversal.reversal_of_id
             WHERE reversal.id = effect
         ), target_journal))"""


def set_reversal_policy(schema_editor, *, allow_atomic_reversal):
    previous = import_module("apps.purchasing.migrations.0008_structured_invoice_identity")
    # Preserve the deployed definitions, including grants and all unrelated checks.
    # Exact body markers make an unexpected definition fail before any replacement.
    replacements = (
        ("public.purch_fence_atomic_ledger()", MANUAL_REVERSAL, LINKED_REVERSAL),
        ("public.purch_posted_invoice_identity(uuid,uuid)", ATOMIC_IDENTITY, LINKED_IDENTITY),
    )
    commands = []
    with schema_editor.connection.cursor() as cursor:
        for signature, old, new in replacements:
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [signature])
            definition = cursor.fetchone()[0]
            if not allow_atomic_reversal:
                old, new = new, old
            commands.append(previous.replace_once(definition, old, new))
    for command in commands:
        schema_editor.execute(command, params=None)


def install(apps, schema_editor):
    set_reversal_policy(schema_editor, allow_atomic_reversal=True)


def remove(apps, schema_editor):
    schema_editor.execute("""
        LOCK TABLE public.accounting_ledgerposting IN SHARE ROW EXCLUSIVE MODE;
        DO $guard$
        BEGIN
            IF EXISTS (
                SELECT FROM public.accounting_ledgerposting AS reversal
                JOIN public.accounting_ledgerposting AS original ON original.id = reversal.reversal_of_id
                JOIN public.purchasing_atomicinvoiceposting AS bridge ON bridge.journal_id = original.journal_id
            ) THEN
                RAISE EXCEPTION 'Protected atomic payable reversal prevents rollback'
                    USING ERRCODE = '23514';
            END IF;
        END
        $guard$;
    """)
    set_reversal_policy(schema_editor, allow_atomic_reversal=False)


class Migration(migrations.Migration):

    dependencies = [("purchasing", "0008_structured_invoice_identity")]

    operations = [migrations.RunPython(install, remove)]
