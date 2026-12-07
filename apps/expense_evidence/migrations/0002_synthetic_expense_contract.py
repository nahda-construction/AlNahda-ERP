from pathlib import Path
from django.db import migrations


def install(apps, editor):
    editor.execute(Path(__file__).with_name("synthetic_expense_evidence.sql").read_text(encoding="utf-8"), params=None)


def remove(apps, editor):
    editor.execute("""
        LOCK TABLE public.expense_evidence_fixtureexpensevoucher IN ACCESS EXCLUSIVE MODE;
        DO $guard$ BEGIN
          IF EXISTS (SELECT FROM public.expense_evidence_fixtureexpensevoucher) THEN
            RAISE EXCEPTION 'Recorded synthetic expense vouchers forbid rollback' USING ERRCODE='23514';
          END IF;
        END $guard$;
        DROP TRIGGER expense_freeze_scope ON public.expense_evidence_fixtureexpensescope;
        DROP TRIGGER expense_freeze_voucher ON public.expense_evidence_fixtureexpensevoucher;
        DROP TRIGGER expense_freeze_event ON public.expense_evidence_fixtureexpenseevent;
        DROP FUNCTION public.expense_fixture_advance(integer,uuid,text),
          public.expense_fixture_create(integer,bigint,uuid,date,numeric,text,text),public.expense_fixture_read(integer,uuid),
          public.expense_fixture_scopes(integer),public.expense_fixture_runtime(),
          public.expense_fixture_immutable(),public.expense_fixture_scope_identity();
    """, params=None)


class Migration(migrations.Migration):
    dependencies = [("expense_evidence","0001_initial"),("access_control","0004_authorization_anchor")]
    operations = [migrations.RunPython(install, remove)]
