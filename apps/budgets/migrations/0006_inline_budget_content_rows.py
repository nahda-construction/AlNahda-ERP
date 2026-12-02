from pathlib import Path

from django.db import migrations


SQL_ROOT = Path(__file__).resolve().parents[1] / "sql"
SQL = (SQL_ROOT / "0005_stream_budget_fingerprint.sql").read_text(encoding="utf-8")
ROWS = SQL.split("\n$$;", 1)[0] + "\n$$;"
PREVIOUS = ROWS.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)

# A function-level SET prevents PostgreSQL from inlining the row query. Both
# callers pin search_path to pg_catalog, the source tables are qualified, and
# runtime roles cannot call this helper directly.
INLINE = PREVIOUS.replace("SET search_path = pg_catalog\n", "", 1)


class Migration(migrations.Migration):
    dependencies = [("budgets", "0005_stream_budget_fingerprint")]

    operations = [migrations.RunSQL(INLINE, PREVIOUS)]
