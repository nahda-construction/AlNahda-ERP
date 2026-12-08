"""Extend exact staff publication detail without changing the reader identity."""
from pathlib import Path

from django.db import migrations

_SOURCE = Path(__file__).with_name("synthetic_publication_record.sql")
_START = "CREATE FUNCTION public.progress_publication_read("
_END = "CREATE FUNCTION public.progress_register_publication("
_OUTPUT = " RETURN data;"
_NOTES = """
 IF draft_key IS NOT NULL AND data->>'record_id' IS NOT NULL THEN
  data := data || jsonb_build_object('owner_notes',(
   SELECT coalesce(jsonb_agg(
     jsonb_build_object('id',n.id,'received_at',n.received_at,'text',n.note)
       ORDER BY n.received_at,n.id),'[]'::jsonb)
   FROM public.progress_reports_syntheticownertextprojection p
   JOIN public.progress_reports_syntheticownernotereceipt n ON n.projection_id=p.id
   WHERE p.publication_record_id=(data->>'record_id')::bigint
  ));
 END IF;
"""


def _reader(with_notes):
    original = _SOURCE.read_text(encoding="utf-8")
    start, end = original.index(_START), original.index(_END)
    definition = original[start:end].replace(_START, _START.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"), 1)
    if definition.count(_OUTPUT) != 1:
        raise RuntimeError("Unexpected historical publication reader")
    return definition.replace(_OUTPUT, _NOTES + _OUTPUT, 1) if with_notes else definition


def install(apps, schema_editor):
    schema_editor.execute(_reader(True), params=None)


def remove(apps, schema_editor):
    schema_editor.execute(_reader(False), params=None)


class Migration(migrations.Migration):
    dependencies = [("progress_reports", "0012_syntheticownerreplacementimage_and_more")]
    operations = [migrations.RunPython(install, remove)]
