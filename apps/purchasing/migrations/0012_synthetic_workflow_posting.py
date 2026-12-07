from pathlib import Path

from django.conf import settings
from django.db import migrations, models
from django.db.models import deletion


def install(apps, schema_editor):
    schema_editor.execute(Path(__file__).with_name("synthetic_workflow_posting.sql").read_text(encoding="utf-8"), params=None)


def remove(apps, schema_editor):
    schema_editor.execute("""
        LOCK TABLE public.purchasing_syntheticinvoiceworkflowdraft,
            public.purchasing_workflow_post_intent, public.purchasing_workflow_first_payable IN ACCESS EXCLUSIVE MODE;
        DO $guard$
        BEGIN
            IF EXISTS (SELECT FROM public.purchasing_syntheticinvoiceworkflowdraft)
               OR EXISTS (SELECT FROM public.purchasing_workflow_first_payable)
               OR EXISTS (SELECT FROM public.purchasing_workflow_post_intent) THEN
                RAISE EXCEPTION 'Workflow cohort or payable history forbids rollback' USING ERRCODE='23514';
            END IF;
        END
        $guard$;
        DROP TRIGGER purch_guard_workflow_approval ON public.purchasing_supplierinvoiceapproval;
        DROP TRIGGER purch_guard_workflow_ledger ON public.accounting_ledgerposting;
        DROP FUNCTION public.purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date);
        DROP FUNCTION public.purch_workflow_offer(bigint,uuid,integer,uuid);
        DROP FUNCTION public.purch_workflow_postable(bigint,uuid,uuid,date);
        DROP FUNCTION public.purch_guard_workflow_approval();
        DROP FUNCTION public.purch_guard_workflow_ledger();
        DROP TRIGGER purch_guard_workflow_link ON public.purchasing_workflow_first_payable;
        DROP TRIGGER purch_workflow_intent_completed ON public.purchasing_workflow_post_intent;
        DROP FUNCTION public.purch_guard_workflow_link();
        DROP FUNCTION public.purch_workflow_intent_completed();
        DROP TABLE public.purchasing_workflow_first_payable, public.purchasing_workflow_post_intent;
    """)


class Migration(migrations.Migration):
    dependencies = [
        ("purchasing", "0011_synthetic_invoice_policy"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [migrations.SeparateDatabaseAndState(
        database_operations=[migrations.RunPython(install, remove)],
        state_operations=[
            migrations.CreateModel(
                name="SyntheticWorkflowPostIntent",
                fields=[
                    ("invoice", models.OneToOneField(primary_key=True, on_delete=deletion.PROTECT,
                        serialize=False, to="purchasing.syntheticinvoiceworkflowdraft")),
                    ("company", models.ForeignKey(db_index=False, on_delete=deletion.PROTECT, to="projects.party")),
                    ("journal_id", models.UUIDField(unique=True)),
                    ("actor", models.ForeignKey(db_index=False, on_delete=deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                    ("request_key", models.UUIDField()),
                    ("fingerprint", models.CharField(max_length=64)),
                    ("transaction_id", models.BigIntegerField()),
                    ("login_role", models.CharField(max_length=63)),
                ],
                options={"db_table": "purchasing_workflow_post_intent", "constraints": [models.CheckConstraint(
                    condition=models.Q(fingerprint__regex=r"^[a-f0-9]{64}$"), name="purch_workflow_intent_fingerprint",
                )]},
            ),
            migrations.CreateModel(
                name="SyntheticWorkflowFirstPayable",
                fields=[
                    ("pk", models.CompositePrimaryKey("company_id", "invoice_id", blank=True, editable=False,
                                                       primary_key=True, serialize=False)),
                    ("invoice", models.OneToOneField(on_delete=deletion.PROTECT, to="purchasing.syntheticinvoiceworkflowdraft")),
                    ("company", models.ForeignKey(db_index=False, on_delete=deletion.PROTECT, to="projects.party")),
                    ("approval", models.OneToOneField(on_delete=deletion.PROTECT, to="purchasing.supplierinvoiceapproval")),
                    ("journal", models.OneToOneField(on_delete=deletion.PROTECT, to="accounting.journaldraft")),
                    ("posting", models.OneToOneField(on_delete=deletion.PROTECT, to="accounting.ledgerposting")),
                    ("receipt", models.OneToOneField(on_delete=deletion.PROTECT, to="accounting.postingreceipt")),
                ],
                options={"db_table": "purchasing_workflow_first_payable"},
            ),
        ],
    )]
