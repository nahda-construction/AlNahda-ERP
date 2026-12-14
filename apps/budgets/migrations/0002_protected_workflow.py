from pathlib import Path

from django.db import migrations

SQL_ROOT = Path(__file__).resolve().parent.parent / "sql"
FORWARD = (
    "0002_constraints_and_measurement.sql",
    "0002_content.sql",
    "0002_workflow.sql",
    "0002_seed.sql",
)


class Migration(migrations.Migration):
    dependencies = [("budgets", "0001_initial")]

    operations = [
        migrations.RunSQL(
            "\n".join((SQL_ROOT / name).read_text(encoding="utf-8") for name in FORWARD),
            reverse_sql=(SQL_ROOT / "0002_reverse.sql").read_text(encoding="utf-8"),
        ),
    ]
