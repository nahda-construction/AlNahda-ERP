from pathlib import Path

from django.db import migrations


SQL_ROOT = Path(__file__).resolve().parents[1] / "sql"


def original_function(filename, name):
    sql = (SQL_ROOT / filename).read_text(encoding="utf-8")
    signature = f"CREATE FUNCTION public.{name}("
    definition = sql[sql.index(signature):]
    return definition[:definition.index("\n$$;") + len("\n$$;")].replace(
        "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1,
    )


ORIGINAL_WRITE = original_function("0002_workflow.sql", "budget_write")
CLONE_LOOP = """            FOR entry IN SELECT * FROM jsonb_array_elements(public.budget_content(source_key)) LOOP
                PERFORM public.budget_insert_line(version_key, p_project, entry, true);
            END LOOP;"""
if ORIGINAL_WRITE.count(CLONE_LOOP) != 1:
    raise ValueError("Historical clone loop changed")
BATCHED_WRITE = ORIGINAL_WRITE.replace(
    CLONE_LOOP, "            PERFORM public.budget_clone_content(source_key, version_key, p_project);",
)

ORIGINAL_CONTENT = "\n".join(
    original_function("0002_content.sql", name)
    for name in ("budget_check_attachment_overlap", "budget_reference_snapshot")
)


class Migration(migrations.Migration):
    dependencies = [("budgets", "0002_protected_workflow")]

    operations = [
        migrations.RunSQL(
            sql=(SQL_ROOT / "0003_performance.sql").read_text(encoding="utf-8") + "\n" + BATCHED_WRITE,
            reverse_sql="\n".join((
                ORIGINAL_WRITE, ORIGINAL_CONTENT, "DROP FUNCTION public.budget_clone_content(uuid, uuid, uuid);",
            )),
        ),
    ]
