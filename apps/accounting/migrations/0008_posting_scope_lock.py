from pathlib import Path

from django.db import migrations


START = "CREATE FUNCTION public.acc_post_locked("
END = "CREATE FUNCTION public.acc_post("
AFTER_AUTHORIZATION = (
    "    draft := public.acc_lock_current_draft(target_journal, actor_id, expected_revision, 'acc_post', 'MANAGER');\n"
)
SCOPE_LOCK = """    -- Membership is already locked. Freeze the active scope before any period wait.
    PERFORM company_row.id FROM public.projects_party AS company_row
    WHERE company_row.id = draft.company_id AND company_row.active AND company_row.identity_kind = 'COMPANY'
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Accounting company scope is no longer available' USING ERRCODE = '42501';
    END IF;
    IF draft.project_id IS NOT NULL THEN
        PERFORM project_row.id FROM public.projects_project AS project_row
        WHERE project_row.id = draft.project_id AND project_row.status = 'ACTIVE'
        FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Accounting project scope is no longer available' USING ERRCODE = '42501';
        END IF;
    END IF;
"""


def _replace_command(schema_editor, *, lock_scope):
    sql = Path(__file__).with_name("post_writes.sql").read_text(encoding="utf-8")
    _, start, remainder = sql.partition(START)
    body, end, _ = remainder.partition(END)
    if not start or not end or body.count(AFTER_AUTHORIZATION) != 1:
        raise ValueError("Missing original protected posting definition")
    if lock_scope:
        body = body.replace(AFTER_AUTHORIZATION, AFTER_AUTHORIZATION + SCOPE_LOCK)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(START.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION") + body)


def install_scope_lock(apps, schema_editor):
    _replace_command(schema_editor, lock_scope=True)


def restore_scope_lock(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            DO $guard$
            BEGIN
                LOCK TABLE public.accounting_journaldraft, public.accounting_journalaudit,
                    public.accounting_ledgerposting, public.accounting_analysiscutoff
                    IN ACCESS EXCLUSIVE MODE;
                IF EXISTS (SELECT 1 FROM public.accounting_journaldraft)
                   OR EXISTS (SELECT 1 FROM public.accounting_journalaudit)
                   OR EXISTS (SELECT 1 FROM public.accounting_ledgerposting)
                   OR EXISTS (SELECT 1 FROM public.accounting_analysiscutoff)
                THEN
                    RAISE EXCEPTION 'Protected accounting history prevents destructive rollback'
                        USING ERRCODE = '23514';
                END IF;
            END
            $guard$;
        """)
    _replace_command(schema_editor, lock_scope=False)


class Migration(migrations.Migration):
    dependencies = [("accounting", "0007_posting_controls")]
    operations = [migrations.RunPython(install_scope_lock, restore_scope_lock)]
