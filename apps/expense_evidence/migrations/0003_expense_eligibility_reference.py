from pathlib import Path

from django.db import migrations


def reader_sql():
    source = Path(__file__).with_name("synthetic_expense_evidence.sql").read_text(encoding="utf-8")
    definition = source.split("CREATE FUNCTION public.expense_fixture_read(", 1)[1]
    definition = definition.split("CREATE FUNCTION public.expense_fixture_create(", 1)[0]
    return "CREATE OR REPLACE FUNCTION public.expense_fixture_read(" + definition


def install(apps, editor):
    definition = reader_sql().replace(
        "v.document_reference AS reference,",
        "v.document_reference AS reference, approved.id AS approval_event_id,",
    ).replace(
        "to_jsonb(visible)-'reason'",
        "to_jsonb(visible)-'reason'-'approval_event_id'",
    )
    editor.execute(definition, params=None)


def remove(apps, editor):
    editor.execute(reader_sql(), params=None)


class Migration(migrations.Migration):
    dependencies = [("expense_evidence", "0002_synthetic_expense_contract")]
    operations = [migrations.RunPython(install, remove)]
