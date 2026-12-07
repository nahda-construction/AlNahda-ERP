from pathlib import Path

from django.db import migrations, models


def sql_body(name):
    return Path(__file__).with_name(name).read_text(encoding="utf-8")


def previous_note():
    return sql_body("synthetic_owner_note.sql").split("CREATE TRIGGER", 1)[0].replace(
        "CREATE FUNCTION public.progress_record_owner_note", "CREATE OR REPLACE FUNCTION public.progress_record_owner_note", 1)


def install(apps, editor):
    editor.execute(sql_body("synthetic_owner_current.sql"), params=None)
    # Keep receipt behavior intact; serialize the current-version check with
    # later pointer transitions, after the existing auth/draft/grant locks.
    old_note = previous_note()
    needle = " PERFORM public.progress_owner_read(actor,projection_key);"
    lock = """
 PERFORM FROM public.progress_owner_series series
 JOIN public.progress_owner_series_version member ON
  (member.projection_id,member.series_id,member.project_id)=(series.current_projection_id,series.id,series.project_id)
 WHERE member.projection_id=projection_key FOR SHARE OF series;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic owner note' USING ERRCODE='42501'; END IF;
"""
    if old_note.count(needle) != 1:
        raise RuntimeError("Unexpected synthetic owner note contract")
    editor.execute(old_note.replace(needle, lock + needle, 1), params=None)


def remove(apps, editor):
    editor.execute("""
      LOCK TABLE public.progress_reports_syntheticownertextprojection IN SHARE ROW EXCLUSIVE MODE;
      LOCK TABLE public.progress_owner_series,public.progress_owner_series_version IN ACCESS EXCLUSIVE MODE;
      DO $guard$ BEGIN
        IF EXISTS (SELECT FROM public.progress_reports_syntheticownertextprojection) THEN
          RAISE EXCEPTION 'Synthetic publication history forbids owner visibility downgrade' USING ERRCODE='23514';
        END IF;
      END $guard$;
    """, params=None)
    read = sql_body("synthetic_owner_projection.sql").split(
        "CREATE FUNCTION public.progress_owner_read", 1)[1].split(
        "CREATE FUNCTION public.progress_release_owner_projection", 1)[0]
    editor.execute("CREATE OR REPLACE FUNCTION public.progress_owner_read" + read, params=None)
    editor.execute(previous_note(), params=None)
    editor.execute("""
      DROP TRIGGER progress_owner_anchor_original ON public.progress_reports_syntheticownertextprojection;
      DROP TRIGGER progress_owner_preserve_series_version ON public.progress_owner_series_version;
      DROP TRIGGER progress_owner_preserve_series ON public.progress_owner_series;
      DROP FUNCTION public.progress_owner_anchor_original(),public.progress_owner_preserve_series_identity();
      ALTER TABLE public.progress_owner_series DROP CONSTRAINT progress_owner_current_exact_series;
      DROP TABLE public.progress_owner_series_version;
      DROP TABLE public.progress_owner_series;
      ALTER TABLE public.progress_reports_syntheticownertextprojection
       DROP CONSTRAINT progress_owner_projection_project_pair;
    """, params=None)


class Migration(migrations.Migration):
    dependencies = [("progress_reports", "0010_synthetic_owner_note")]
    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(install, remove)],
            state_operations=[
                migrations.CreateModel(
                    name="SyntheticOwnerPublicationSeries",
                    fields=[
                        ("id", models.UUIDField(primary_key=True, editable=False, serialize=False)),
                        ("project_id", models.UUIDField(editable=False)),
                        ("current_projection_id", models.UUIDField(null=True, editable=False)),
                    ],
                    options={"db_table":"progress_owner_series","default_permissions":()},
                ),
                migrations.CreateModel(
                    name="SyntheticOwnerPublicationVersion",
                    fields=[
                        ("projection_id", models.UUIDField(primary_key=True, editable=False, serialize=False)),
                        ("series_id", models.UUIDField(editable=False)),
                        ("project_id", models.UUIDField(editable=False)),
                        ("parent_projection_id", models.UUIDField(null=True, editable=False)),
                    ],
                    options={"db_table":"progress_owner_series_version","default_permissions":()},
                ),
            ],
        ),
    ]
