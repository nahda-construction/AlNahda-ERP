from importlib import import_module
from pathlib import Path

from django.db import migrations


SQL_ROOT = Path(__file__).resolve().parents[1] / "sql"
previous_definition = import_module("apps.budgets.migrations.0004_scope_resource_reads").previous_definition


class Migration(migrations.Migration):
    dependencies = [("budgets", "0006_inline_budget_content_rows")]

    operations = [
        migrations.RunSQL(
            sql=(SQL_ROOT / "0007_transition_reads.sql").read_text(encoding="utf-8"),
            reverse_sql="\n".join((
                previous_definition("0004_scope_resource_reads.sql", "budget_validate_content"),
                previous_definition("0005_stream_budget_fingerprint.sql", "budget_content_digest"),
            )),
        ),
    ]
