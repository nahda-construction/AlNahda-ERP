from importlib import import_module

from django.db import migrations


previous_definition = import_module("apps.budgets.migrations.0004_scope_resource_reads").previous_definition
original = previous_definition("0002_content.sql", "budget_insert_line")

# The unique (line_id, position) constraint guarantees at most one match.
lookup = """            SELECT resource.id INTO STRICT resource_id FROM public.budgets_budgetresource AS resource
                WHERE resource.line_id = inserted_line_id
                  AND resource.position = (entry->>'resource_position')::integer
                  AND (resource_id IS NULL OR resource.id = resource_id);"""
if original.count(lookup) != 1:
    raise ValueError("Unexpected budget_insert_line resource lookup")

checked_lookup = lookup.replace("INTO STRICT", "INTO") + """
            IF NOT FOUND THEN
                RAISE EXCEPTION 'BUDGET_COVERAGE_RESOURCE_MISMATCH';
            END IF;"""


class Migration(migrations.Migration):
    dependencies = [("budgets", "0007_transition_reads")]

    operations = [
        migrations.RunSQL(original.replace(lookup, checked_lookup), reverse_sql=original),
    ]
