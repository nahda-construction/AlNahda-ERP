from pathlib import Path

from django.db import migrations


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError(f"Expected one match in the historical expense SQL: {old!r}")
    return source.replace(old, new, 1)


def reader_sql():
    source = Path(__file__).with_name("synthetic_expense_evidence.sql").read_text(encoding="utf-8")
    start = "CREATE FUNCTION public.expense_fixture_read("
    end = "CREATE FUNCTION public.expense_fixture_create("
    if source.count(start) != 1 or source.count(end) != 1:
        raise RuntimeError("Expected unique reader boundaries in the historical expense SQL")
    _, _, following = source.partition(start)
    definition, separator, _ = following.partition(end)
    if not separator:
        raise RuntimeError("Expected expense create function after the historical reader")
    return "CREATE OR REPLACE FUNCTION public.expense_fixture_read(" + definition


def install(apps, editor):
    definition = replace_once(
        reader_sql(),
        "v.document_reference AS reference,",
        "v.document_reference AS reference, approved.id AS approval_event_id,",
    )
    definition = replace_once(
        definition,
        "to_jsonb(visible)-'reason'",
        "to_jsonb(visible)-'reason'-'approval_event_id'",
    )
    editor.execute(definition, params=None)


def remove(apps, editor):
    editor.execute(reader_sql(), params=None)


class Migration(migrations.Migration):
    dependencies = [("expense_evidence", "0002_synthetic_expense_contract")]
    operations = [migrations.RunPython(install, remove)]
