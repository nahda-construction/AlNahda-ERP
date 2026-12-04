from pathlib import Path

from django.db import migrations


def protected_writes(apps, schema_editor):
    sql = Path(__file__).with_name("protected_writes.sql").read_text(encoding="utf-8")
    schema_editor.execute(sql, params=None)


def remove_protected_writes(apps, schema_editor):
    schema_editor.execute("""
        DO $guard$
        BEGIN
            LOCK TABLE public.costing_costeffect IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM public.costing_costeffect) THEN
                RAISE EXCEPTION 'S2-CST-01 has approved effects; use a forward repair or an approved recovery';
            END IF;
        END
        $guard$;
        DROP FUNCTION public.cst_post(uuid, integer, integer, uuid, text, jsonb);
        DROP FUNCTION public.cst_validate_correction(uuid, jsonb, numeric, numeric, numeric);
        DROP FUNCTION public.cst_validate_allocation(uuid, uuid, jsonb, jsonb, numeric);
        DROP FUNCTION public.cst_balances(uuid);
        DROP FUNCTION public.cst_grant_period(uuid, integer, integer, uuid, text);
        DROP FUNCTION public.cst_transition(uuid, integer, integer, text, text, uuid, text);
        DROP FUNCTION public.cst_save_request(uuid, uuid, integer, text, integer, jsonb);
        DROP FUNCTION public.cst_create_scope(uuid, uuid, integer, text, text, text, numeric, boolean);
        DROP FUNCTION public.cst_cut_window(uuid, uuid, boolean);
        DROP FUNCTION public.cst_lock_request_windows(uuid, integer);
        DROP FUNCTION public.cst_approval_permission(text);
        DROP FUNCTION public.cst_lock_windows(uuid);
        DROP FUNCTION public.cst_lock_scope(uuid, integer, text[]);
        DROP FUNCTION public.cst_lock_project(uuid, integer, text[]);
        DROP FUNCTION public.cst_authorize(uuid, integer, text[], text);
        DROP FUNCTION public.cst_audit(uuid, uuid, integer, text, integer, text);
        DROP FUNCTION public.cst_exact_numeric(text, integer);
    """)


class Migration(migrations.Migration):
    dependencies = [
        ("access_control", "0002_cost_permissions"),
        ("costing", "0001_initial"),
    ]

    operations = [migrations.RunPython(protected_writes, remove_protected_writes)]
