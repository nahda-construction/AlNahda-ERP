"""Keep recorded evidence addressable; don't offer the same source a second time."""
from importlib import import_module

from django.db import migrations


_PREVIOUS = import_module("apps.claim_evidence.migrations.0003_synthetic_component_source_status")
_END = """     JOIN public.claim_evidence_fixturesource s ON (s.project_id,s.revision_id,s.component_id)
                                                  =(g.project_id,g.revision_id,g.component_id)
   ),'[]'::jsonb),"""
_FILTERED = _END.replace("   ),", """     WHERE NOT EXISTS (
       SELECT FROM public.claim_evidence_fixtureevidence linked
       WHERE (linked.scope_id,linked.source_id)=(g.scope_id,s.id)
     )
   ),""", 1)


def install(apps, schema_editor):
    definition = _PREVIOUS._reader(True)
    if definition.count(_END) != 1:
        raise RuntimeError("Unexpected historical claim candidate projection")
    schema_editor.execute(definition.replace(_END, _FILTERED, 1), params=None)


def remove(apps, schema_editor):
    schema_editor.execute(_PREVIOUS._reader(True), params=None)


class Migration(migrations.Migration):
    dependencies = [("claim_evidence", "0003_synthetic_component_source_status")]
    operations = [migrations.RunPython(install, remove)]
