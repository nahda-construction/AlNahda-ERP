import re
from pathlib import Path

from django.db import migrations


SQL_ROOT = Path(__file__).resolve().parents[1] / "sql"


def previous_definition(filename, function):
    sql = (SQL_ROOT / filename).read_text(encoding="utf-8")
    match = re.search(rf"^CREATE (?:OR REPLACE )?FUNCTION public\.{function}\(", sql, re.MULTILINE)
    start = match.start()
    end = sql.index("\n$$;", start) + len("\n$$;")
    return "CREATE OR REPLACE FUNCTION " + sql[sql.index("public.", start):end]


class Migration(migrations.Migration):
    dependencies = [("budgets", "0003_budget_performance")]

    operations = [
        migrations.RunSQL(
            sql=(SQL_ROOT / "0004_scope_resource_reads.sql").read_text(encoding="utf-8"),
            reverse_sql="\n".join(previous_definition(file, function) for file, function in (
                ("0003_performance.sql", "budget_clone_content"),
                ("0003_performance.sql", "budget_reference_snapshot"),
                ("0002_content.sql", "budget_validate_content"),
            )),
        ),
    ]
