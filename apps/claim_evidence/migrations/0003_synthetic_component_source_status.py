"""A non-financial read extension, preserving the commissioned reader ACL."""
from pathlib import Path

from django.db import migrations


_ORIGINAL = Path(__file__).with_name("synthetic_claim_evidence.sql")
_START = "CREATE FUNCTION public.claim_fixture_read("
_END = "CREATE FUNCTION public.claim_fixture_record("
_ANCHOR = "   'candidates',coalesce(("
_STATUS = """   'component_status',coalesce((
     SELECT jsonb_agg(jsonb_build_object('project_code',g.project_code,'contract_code',g.contract_code,
                          'revision_no',g.revision_no,'component_code',g.component_code,
                          'link_status',CASE
       WHEN EXISTS (
         SELECT FROM public.claim_evidence_fixtureevidence e
         JOIN public.claim_evidence_fixturesource s ON s.id=e.source_id
         WHERE e.scope_id=g.scope_id AND (s.project_id,s.revision_id,s.component_id)
             =(g.project_id,g.revision_id,g.component_id)
       ) THEN 'LINKED'
       WHEN EXISTS (
         SELECT FROM public.claim_evidence_fixturesource s WHERE (s.project_id,s.revision_id,s.component_id)
             =(g.project_id,g.revision_id,g.component_id)
       ) THEN 'SOURCE_REGISTERED'
       ELSE 'SOURCE_UNAVAILABLE' END)
       ORDER BY g.project_code,g.contract_code,g.revision_no,g.component_code,g.scope_id)
     FROM public.claim_fixture_scope_rows(actor) g
   ),'[]'::jsonb),
"""


def _reader(with_status):
    original = _ORIGINAL.read_text(encoding="utf-8")
    definition = original[original.index(_START):original.index(_END)].replace(
        _START,_START.replace("CREATE FUNCTION","CREATE OR REPLACE FUNCTION"),1)
    if definition.count(_ANCHOR)!=1:
        raise RuntimeError("Unexpected historical claim reader")
    return definition.replace(_ANCHOR,_STATUS+_ANCHOR,1) if with_status else definition


def install(apps,schema_editor):
    schema_editor.execute(_reader(True),params=None)


def remove(apps,schema_editor):
    schema_editor.execute(_reader(False),params=None)


class Migration(migrations.Migration):
    dependencies=[("claim_evidence","0002_synthetic_contract")]
    operations=[migrations.RunPython(install,remove)]
