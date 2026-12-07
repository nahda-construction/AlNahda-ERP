from pathlib import Path

from django.conf import settings
from django.db import migrations, models
from django.db.models import deletion


def install(apps, schema_editor):
    schema_editor.execute(Path(__file__).with_name("synthetic_service_acceptance.sql").read_text(encoding="utf-8"),
                          params=None)


def remove(apps, schema_editor):
    schema_editor.execute("""
        LOCK TABLE public.purchasing_syntheticserviceacceptanceentitlement,
            public.purchasing_syntheticserviceacceptancerecord IN ACCESS EXCLUSIVE MODE;
        DO $guard$
        BEGIN
            IF EXISTS (SELECT FROM public.purchasing_syntheticserviceacceptancerecord) THEN
                RAISE EXCEPTION 'Service evidence history forbids rollback' USING ERRCODE='23514';
            END IF;
        END
        $guard$;
        DROP FUNCTION public.purch_service_acceptance_record(bigint,uuid,integer,uuid,text,text,text,text,text);
        DROP FUNCTION public.purch_service_acceptance_read(bigint,uuid,integer);
        DROP FUNCTION public.purch_service_acceptance_scope(bigint,uuid,integer);
    """)


class Migration(migrations.Migration):
    dependencies = [
        ("purchasing", "0012_synthetic_workflow_posting"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="SyntheticServiceAcceptanceEntitlement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("project", models.OneToOneField(on_delete=deletion.PROTECT, to="projects.project")),
                ("purchase_line", models.OneToOneField(on_delete=deletion.PROTECT, to="purchasing.purchaseline")),
                ("recorder", models.ForeignKey(on_delete=deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("version", models.CharField(default="SYN-SERVICE-ACCEPT/v1", max_length=40)),
            ],
            options={"constraints": [
                models.CheckConstraint(condition=models.Q(version="SYN-SERVICE-ACCEPT/v1"), name="purch_service_evidence_v1"),
            ]},
        ),
        migrations.CreateModel(
            name="SyntheticServiceAcceptanceRecord",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("entitlement", models.OneToOneField(on_delete=deletion.PROTECT,
                    to="purchasing.syntheticserviceacceptanceentitlement")),
                ("receipt_line", models.OneToOneField(on_delete=deletion.PROTECT, to="purchasing.receiptline")),
                ("recorded_by", models.ForeignKey(on_delete=deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("recorded_at", models.DateTimeField()),
                ("request_key", models.UUIDField()),
                ("request_digest", models.CharField(max_length=64)),
                ("rejection_reason", models.CharField(blank=True, max_length=240)),
            ],
            options={"constraints": [models.CheckConstraint(condition=models.Q(request_digest__regex=r"^[a-f0-9]{64}$"),
                name="purch_service_record_digest")]},
        ),
        migrations.RunPython(install, remove),
    ]
