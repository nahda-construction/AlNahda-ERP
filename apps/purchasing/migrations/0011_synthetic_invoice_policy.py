from pathlib import Path

from django.db import migrations, models
from django.db.models import deletion


def install(apps, schema_editor):
    schema_editor.execute(Path(__file__).with_name("synthetic_invoice_policy.sql").read_text(encoding="utf-8"), params=None)


def remove(apps, schema_editor):
    schema_editor.execute("""
        LOCK TABLE public.purchasing_syntheticinvoiceworkflowdraft,
            public.purchasing_syntheticinvoiceworkflowpolicy IN ACCESS EXCLUSIVE MODE;
        DO $guard$
        BEGIN
            IF EXISTS (SELECT FROM public.purchasing_syntheticinvoiceworkflowdraft) THEN
                RAISE EXCEPTION 'Protected invoice workflow history forbids rollback' USING ERRCODE='23514';
            END IF;
        END
        $guard$;
        DROP FUNCTION public.purch_workflow_create(bigint,uuid,integer,uuid,uuid,text,text,text,text,text);
        DROP FUNCTION public.purch_workflow_read(bigint,uuid,integer,uuid);
        DROP FUNCTION public.purch_workflow_queue(bigint,uuid,integer);
        DROP FUNCTION public.purch_workflow_sources(bigint,uuid,integer);
        DROP FUNCTION public.purch_workflow_evidence(bigint,uuid);
        DROP FUNCTION public.purch_workflow_policy(bigint,uuid);
    """)


class Migration(migrations.Migration):
    dependencies = [("purchasing", "0010_synthetic_invoice_entry")]
    operations = [
        migrations.CreateModel(
            name="SyntheticInvoiceWorkflowPolicy",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("project", models.OneToOneField(on_delete=deletion.PROTECT, to="projects.project")),
                ("company", models.ForeignKey(on_delete=deletion.PROTECT, to="projects.party")),
                ("expense", models.ForeignKey(on_delete=deletion.PROTECT, related_name="+", to="accounting.account")),
                ("payable", models.ForeignKey(on_delete=deletion.PROTECT, related_name="+", to="accounting.account")),
                ("center", models.ForeignKey(on_delete=deletion.PROTECT, to="accounting.costcenter")),
                ("version", models.CharField(default="SYNTHETIC-INV-POLICY/v1", max_length=40)),
            ],
            options={"constraints": [models.CheckConstraint(
                condition=models.Q(version="SYNTHETIC-INV-POLICY/v1") & ~models.Q(expense=models.F("payable")),
                name="purch_workflow_policy_v1",
            )]},
        ),
        migrations.CreateModel(
            name="SyntheticInvoiceWorkflowDraft",
            fields=[
                ("invoice", models.OneToOneField(on_delete=deletion.PROTECT, primary_key=True,
                    serialize=False, to="purchasing.syntheticinvoiceentry")),
                ("policy", models.ForeignKey(on_delete=deletion.PROTECT, to="purchasing.syntheticinvoiceworkflowpolicy")),
            ],
        ),
        migrations.RunPython(install, remove),
    ]
