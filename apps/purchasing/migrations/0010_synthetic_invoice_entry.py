from pathlib import Path

from django.conf import settings
from django.db import migrations, models
from django.db.models import deletion


def install(apps, schema_editor):
    schema_editor.execute(
        Path(__file__).with_name("synthetic_invoice_entry.sql").read_text(encoding="utf-8"),
        params=None,
    )


def remove(apps, schema_editor):
    schema_editor.execute("""
        LOCK TABLE public.purchasing_syntheticinvoiceentry IN ACCESS EXCLUSIVE MODE;
        DO $guard$
        BEGIN
            IF EXISTS (SELECT FROM public.purchasing_syntheticinvoiceentry) THEN
                RAISE EXCEPTION 'Committed invoice entries prevent destructive rollback' USING ERRCODE='23514';
            END IF;
        END
        $guard$;
        DROP FUNCTION public.purch_entry_create(uuid,integer,uuid,uuid,text,text,text,text,text);
        DROP FUNCTION public.purch_entry_read(uuid,integer,uuid);
        DROP FUNCTION public.purch_entry_sources(uuid,integer);
        DROP FUNCTION public.purch_entry_queue(uuid,integer);
        DROP FUNCTION public.purch_entry_authorize(uuid,integer,boolean);
    """)


class Migration(migrations.Migration):
    dependencies = [
        ("purchasing", "0009_atomic_payable_reversal"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="SyntheticInvoiceEntry",
            fields=[
                ("invoice", models.OneToOneField(on_delete=deletion.PROTECT, primary_key=True,
                                                 serialize=False, to="purchasing.supplierinvoice")),
                ("receipt_line", models.ForeignKey(on_delete=deletion.PROTECT, to="purchasing.receiptline")),
                ("preparer", models.ForeignKey(on_delete=deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("request_key", models.UUIDField()),
                ("request_digest", models.CharField(max_length=64)),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("preparer", "request_key"), name="purch_entry_replay_once"),
                models.CheckConstraint(condition=models.Q(request_digest__regex=r"^[0-9a-f]{64}$"),
                                       name="purch_entry_digest_shape"),
            ]},
        ),
        migrations.RunPython(install, remove),
    ]
