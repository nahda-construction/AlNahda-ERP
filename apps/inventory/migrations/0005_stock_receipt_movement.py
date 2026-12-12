from django.db import migrations, models
from django.db.models import PROTECT, Q


# First operation on reversal. Hold the lock through the atomic migration so a
# receipt cannot commit between the check and removal of its source column.
GUARD_REVERSE = """
LOCK TABLE inventory_stockmovement IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM inventory_stockmovement WHERE event_kind = 'RECEIPT') THEN
        RAISE EXCEPTION 'Cannot reverse inventory.0005 while RECEIPT movements exist'
        USING ERRCODE = '23514', CONSTRAINT = 'stock_receipt_rollback_blocked';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0004_stock_posting_constraints"),
        ("purchasing", "0014_synthetic_direct_purchase_proof"),
    ]

    operations = [
        migrations.AddField(
            model_name="stockmovement",
            name="receipt_line",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=PROTECT, related_name="movements", to="purchasing.receiptline",
            ),
        ),
        migrations.AlterField(
            model_name="stockmovement",
            name="event_kind",
            field=models.CharField(
                choices=[("OPENING", "Opening"), ("ISSUE", "Issue"), ("RECEIPT", "Receipt")],
                max_length=7,
            ),
        ),
        migrations.AddConstraint(
            model_name="stockmovement",
            constraint=models.UniqueConstraint(
                fields=("receipt_line",),
                condition=Q(event_kind="RECEIPT"),
                name="uq_stock_movement_receipt_line",
            ),
        ),
        migrations.RemoveConstraint(model_name="stockmovement", name="stock_movement_source_sign_valid"),
        migrations.AddConstraint(
            model_name="stockmovement",
            constraint=models.CheckConstraint(
                condition=(
                    Q(event_kind="OPENING", issue_line__isnull=True, receipt_line__isnull=True, signed_qty__gt=0)
                    | Q(event_kind="ISSUE", issue_line__isnull=False, receipt_line__isnull=True, signed_qty__lt=0)
                    | Q(event_kind="RECEIPT", issue_line__isnull=True, receipt_line__isnull=False, signed_qty__gt=0)
                ),
                name="stock_movement_source_sign_valid",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, reverse_sql=GUARD_REVERSE),
    ]
