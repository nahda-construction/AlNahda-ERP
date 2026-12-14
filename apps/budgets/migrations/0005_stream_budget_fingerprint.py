from importlib import import_module
from pathlib import Path

from django.db import migrations


SQL_ROOT = Path(__file__).resolve().parents[1] / "sql"
previous = import_module("apps.budgets.migrations.0003_budget_performance")
PREVIOUS_WRITE = previous.BATCHED_WRITE
PREVIOUS_DIGEST = """            content_digest := encode(sha256(convert_to(jsonb_build_object(
                'content', public.budget_content(version_key), 'references', context_snapshot,
                'basis', current_version.based_on_effective_version_id, 'revision', current_version.revision
            )::text, 'UTF8')), 'hex');"""
SCOPED_DIGEST = """            content_digest := public.budget_content_digest(
                version_key, context_snapshot, current_version.based_on_effective_version_id, current_version.revision
            );"""
if PREVIOUS_WRITE.count(PREVIOUS_DIGEST) != 1:
    raise ValueError("Historical budget fingerprint expression changed")


class Migration(migrations.Migration):
    dependencies = [("budgets", "0004_scope_resource_reads")]

    operations = [
        migrations.RunSQL(
            sql=(SQL_ROOT / "0005_stream_budget_fingerprint.sql").read_text(encoding="utf-8") + "\n"
            + PREVIOUS_WRITE.replace(PREVIOUS_DIGEST, SCOPED_DIGEST),
            reverse_sql="\n".join((
                PREVIOUS_WRITE,
                previous.original_function("0002_content.sql", "budget_content"),
                "DROP FUNCTION public.budget_content_digest(uuid, jsonb, uuid, integer);",
                "DROP FUNCTION public.budget_content_rows(uuid);",
            )),
        ),
    ]
