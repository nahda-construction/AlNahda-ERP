from pathlib import Path

from django.db import migrations


def install(apps, editor):
    editor.execute(Path(__file__).with_name("synthetic_claim_evidence.sql").read_text(encoding="utf-8"), params=None)


def remove(apps, editor):
    editor.execute("""
      LOCK TABLE public.claim_evidence_fixtureevidence IN ACCESS EXCLUSIVE MODE;
      DO $guard$ BEGIN
        IF EXISTS (SELECT FROM public.claim_evidence_fixtureevidence) THEN
          RAISE EXCEPTION 'Recorded synthetic claim evidence forbids rollback' USING ERRCODE='23514';
        END IF;
      END $guard$;
      DROP TRIGGER claim_fixture_keep_scope ON public.claim_evidence_fixturescope;
      DROP TRIGGER claim_fixture_freeze_evidence ON public.claim_evidence_fixtureevidence;
      DROP TRIGGER claim_fixture_freeze_source ON public.claim_evidence_fixturesource;
      DROP FUNCTION public.claim_fixture_keep_scope_identity(),public.claim_fixture_freeze(),
        public.claim_fixture_record(integer,uuid,uuid),public.claim_fixture_read(integer,uuid),
        public.claim_fixture_scope_rows(integer),public.claim_fixture_runtime();
    """)


class Migration(migrations.Migration):
    dependencies = [
        ("claim_evidence", "0001_initial"),
        ("access_control", "0004_authorization_anchor"),
    ]
    operations = [migrations.RunPython(install, remove)]
