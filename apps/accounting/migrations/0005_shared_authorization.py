from pathlib import Path

from django.db import migrations


def _replace_authorization(schema_editor, *, lock):
    previous_sql = Path(__file__).with_name("draft_writes.sql").read_text(encoding="utf-8")
    start = "CREATE FUNCTION public.acc_authorize_preposting("
    prefix, delimiter, rest = previous_sql.partition(start)
    if not delimiter:
        raise ValueError("Missing the original accounting authorization definition")
    definition, following, remaining = rest.partition("CREATE FUNCTION public.acc_sample_amount(")
    if not following:
        raise ValueError("Missing the end of the accounting authorization definition")

    definition = "CREATE OR REPLACE FUNCTION public.acc_authorize_preposting(" + definition
    if lock:
        definition = definition.replace(
            "BEGIN\n", "BEGIN\n    PERFORM public.erp_lock_authorization();\n", 1,
        )
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(definition)


def install_authorization(apps, schema_editor):
    _replace_authorization(schema_editor, lock=True)


def restore_authorization(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            DO $guard$
            BEGIN
                LOCK TABLE public.accounting_journaldraft, public.accounting_journalaudit
                    IN ACCESS EXCLUSIVE MODE;
                IF EXISTS (SELECT 1 FROM public.accounting_journaldraft)
                   OR EXISTS (SELECT 1 FROM public.accounting_journalaudit)
                THEN
                    RAISE EXCEPTION 'Accounting authorization history must be preserved'
                        USING ERRCODE = '23514';
                END IF;
            END
            $guard$;
        """)
    _replace_authorization(schema_editor, lock=False)


class Migration(migrations.Migration):
    dependencies = [
        ("access_control", "0004_authorization_anchor"),
        ("accounting", "0004_approval_witness_marker"),
    ]
    operations = [migrations.RunPython(install_authorization, restore_authorization)]
