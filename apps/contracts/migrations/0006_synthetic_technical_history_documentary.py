"""Retain the commissioned PostgreSQL function identities and ACLs."""
from pathlib import Path

from django.db import migrations, models


def install(apps, schema_editor):
    source = Path(__file__).with_name("synthetic_technical_history_documentary.sql")
    schema_editor.execute(source.read_text(encoding="utf-8"), params=None)


def remove(apps, schema_editor):
    schema_editor.execute("""
        LOCK TABLE public.contracts_synthetictechnicalhistorymeasurement IN ACCESS EXCLUSIVE MODE;
        DO $guard$
        BEGIN
           IF EXISTS (SELECT FROM public.contracts_synthetictechnicalhistorymeasurement
                       WHERE execution_document_date IS NOT NULL) THEN
               RAISE EXCEPTION 'Documentary execution evidence forbids rollback' USING ERRCODE='23514';
           END IF;
        END
        $guard$;
    """)
    old = Path(__file__).with_name("synthetic_technical_history.sql").read_text(encoding="utf-8")
    start = old.index("CREATE FUNCTION public.contracts_history_read(")
    end = old.index("CREATE FUNCTION public.contracts_history_check(", start)
    schema_editor.execute(old[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"), params=None)


class Migration(migrations.Migration):
    dependencies = [("contracts", "0005_synthetic_technical_dossier")]
    operations = [
        migrations.AddField(
            model_name="synthetictechnicalhistorymeasurement",
            name="execution_document_date",
            field=models.DateField(null=True),
        ),
        migrations.RunPython(install, remove),
    ]
