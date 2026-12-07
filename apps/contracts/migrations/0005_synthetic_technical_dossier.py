from pathlib import Path

from django.db import migrations


def install(apps, schema_editor):
    schema_editor.execute(Path(__file__).with_name("synthetic_technical_dossier.sql").read_text(encoding="utf-8"),
                          params=None)


def remove(apps, schema_editor):
    schema_editor.execute("DROP FUNCTION public.contracts_dossier_read(bigint,bigint,uuid,integer)", params=None)


class Migration(migrations.Migration):
    dependencies = [("contracts", "0004_synthetic_milestone_reference")]
    operations = [migrations.RunPython(install, remove)]
