"""Extend the commissioned read projection without replacing its grants."""
from pathlib import Path

from django.db import migrations

_ORIGINAL = Path(__file__).with_name("synthetic_technical_dossier.sql")
_FUNCTION = "CREATE FUNCTION public.contracts_dossier_read("
_FIELD = "'recorded_at',m.recorded_at,'checked_at',c.checked_at"


def _definition(with_documentary_date):
    # Reuse the immutable 0005 definition and alter only the quantity projection.
    # Deliberately exclude REVOKE: both directions preserve the existing ACL.
    original, separator, _ = _ORIGINAL.read_text(encoding="utf-8").partition("\nREVOKE ALL ON FUNCTION")
    if not separator or original.count(_FUNCTION) != 1 or original.count(_FIELD) != 1:
        raise RuntimeError("Unexpected historical technical dossier function")
    definition = original.replace(_FUNCTION, "CREATE OR REPLACE FUNCTION public.contracts_dossier_read(", 1)
    if with_documentary_date:
        definition = definition.replace(_FIELD, "'execution_document_date',m.execution_document_date," + _FIELD, 1)
    return definition


def install(apps, schema_editor):
    schema_editor.execute(_definition(True), params=None)


def remove(apps, schema_editor):
    schema_editor.execute(_definition(False), params=None)


class Migration(migrations.Migration):
    dependencies = [("contracts", "0006_synthetic_technical_history_documentary")]
    operations = [migrations.RunPython(install, remove)]
