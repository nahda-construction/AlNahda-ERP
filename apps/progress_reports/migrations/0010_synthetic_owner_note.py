from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import migrations, models
from django.db.models.deletion import PROTECT
from django.utils.timezone import now


def install(apps, editor):
    editor.execute(Path(__file__).with_name("synthetic_owner_note.sql").read_text(encoding="utf-8"), params=None)


def remove(apps, editor):
    editor.execute("""
      LOCK TABLE public.progress_reports_syntheticownernotereceipt IN ACCESS EXCLUSIVE MODE;
      DO $guard$ BEGIN
        IF EXISTS (SELECT FROM public.progress_reports_syntheticownernotereceipt) THEN
          RAISE EXCEPTION 'Recorded synthetic owner notes forbid rollback' USING ERRCODE='23514';
        END IF;
      END $guard$;
      DROP FUNCTION public.progress_record_owner_note(integer,uuid,uuid,text);
      DROP TRIGGER progress_preserve_owner_note ON public.progress_reports_syntheticownernotereceipt;
    """)


class Migration(migrations.Migration):
    dependencies = [
        ("progress_reports", "0009_synthetic_private_v2_image"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="SyntheticOwnerNoteReceipt",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid4, editable=False, serialize=False)),
                ("projection", models.ForeignKey(on_delete=PROTECT, to="progress_reports.syntheticownertextprojection")),
                ("owner", models.ForeignKey(on_delete=PROTECT, to=settings.AUTH_USER_MODEL)),
                ("request_key", models.UUIDField(editable=False)),
                ("note", models.CharField(max_length=800)),
                ("received_at", models.DateTimeField(default=now)),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("projection", "owner", "request_key"),
                                        name="progress_syn_owner_note_replay"),
                models.CheckConstraint(condition=~models.Q(note__regex=r"^\s*$"),
                                       name="progress_syn_owner_note_text"),
            ]},
        ),
        migrations.RunPython(install, remove),
    ]
