from pathlib import Path

from django.db import migrations


def install_controls(apps, schema_editor):
    sql = Path(__file__).with_name("match_controls.sql").read_text(encoding="utf-8")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(sql)


def remove_controls(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            LOCK TABLE public.purchasing_purchaseevidence, public.purchasing_purchaseline,
                public.purchasing_receiptevidence, public.purchasing_receiptline,
                public.purchasing_supplierinvoice, public.purchasing_invoiceline,
                public.purchasing_matchdecision, public.purchasing_matchallocation IN ACCESS EXCLUSIVE MODE;
            DO $guard$
            BEGIN
                IF EXISTS (SELECT FROM public.purchasing_purchaseevidence)
                   OR EXISTS (SELECT FROM public.purchasing_supplierinvoice)
                   OR EXISTS (SELECT FROM public.purchasing_matchdecision)
                THEN
                    RAISE EXCEPTION 'Protected purchasing history prevents destructive rollback'
                        USING ERRCODE = '23514';
                END IF;
            END
            $guard$;
            DROP FUNCTION public.purch_match_invoice(uuid,integer);
            DROP TRIGGER purch_check_receipt_line ON public.purchasing_receiptline;
            DROP FUNCTION public.purch_check_receipt_line();
            DROP TRIGGER purch_freeze_allocation ON public.purchasing_matchallocation;
            DROP TRIGGER purch_freeze_match_result ON public.purchasing_matchdecision;
            DROP TRIGGER purch_freeze_supplier_invoice_line ON public.purchasing_invoiceline;
            DROP TRIGGER purch_freeze_supplier_invoice ON public.purchasing_supplierinvoice;
            DROP TRIGGER purch_freeze_receipt_line ON public.purchasing_receiptline;
            DROP TRIGGER purch_freeze_receipt ON public.purchasing_receiptevidence;
            DROP TRIGGER purch_freeze_purchase_line ON public.purchasing_purchaseline;
            DROP TRIGGER purch_freeze_purchase ON public.purchasing_purchaseevidence;
            DROP FUNCTION public.purch_freeze_source();
        """)


class Migration(migrations.Migration):
    dependencies = [
        ("accounting", "0009_service_accrual_controls"),
        ("purchasing", "0001_initial"),
    ]
    operations = [migrations.RunPython(install_controls, remove_controls)]
