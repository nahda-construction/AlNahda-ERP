"""Opt-in private installer pinned to an independently commissioned disposable test database."""
import re
from psycopg import sql
from django.conf import settings


def install(connection, *, reader, project):
    if connection.pg_version // 10000 != 18 or not re.fullmatch(r"acct_nav_[a-f0-9]{10}", reader):
        raise RuntimeError("Explicit isolated reader required")
    with connection.cursor() as cur:
        cur.execute("""
            SELECT current_database(), session_user, host(inet_server_addr()), host(inet_client_addr()),
                   d.oid,d.datdba,r.oid
              FROM pg_catalog.pg_database d
              JOIN pg_catalog.pg_roles r ON r.rolname=session_user AND r.rolcanlogin
             WHERE d.datname=current_database() AND current_user=session_user
        """)
        row = cur.fetchone()
        if row is None:
            raise RuntimeError("Dedicated installer login required")
        db, owner, server, client, oid, owner_oid, session_oid = row
        if (not re.fullmatch(r"erp_accounting_source_[a-f0-9]{12}", db) or server != "127.0.0.1" or client != server
                or not getattr(settings, "ERP_ACCOUNTING_SOURCE_REVIEW_TEST_INSTALL", False)
                or owner_oid != session_oid
                or (db, oid, owner, session_oid) != settings.ERP_ACCOUNTING_SOURCE_REVIEW_TEST_SCOPE):
            raise RuntimeError("Dedicated commissioned synthetic DB required")
        cur.execute("""SELECT oid FROM pg_catalog.pg_roles WHERE rolname=%s AND rolcanlogin
                       AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb""", (reader,))
        who = cur.fetchone()
        if not who or reader == owner:
            raise RuntimeError("Dedicated non-owner reader required")
        cur.execute(sql.SQL("""
          CREATE FUNCTION public.synthetic_accounting_source_review(actor integer, approval_key uuid)
          RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
          DECLARE response jsonb;
          BEGIN
            IF (SELECT oid FROM pg_catalog.pg_database WHERE datname=pg_catalog.current_database()) IS DISTINCT FROM {}
               OR (SELECT oid FROM pg_catalog.pg_roles WHERE rolname=session_user) IS DISTINCT FROM {}
               OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
               OR host(inet_client_addr()) IS DISTINCT FROM '127.0.0.1'
               OR current_setting('server_version_num')::int / 10000 <> 18
               OR NOT public.acc_lock_report_access(actor)
               OR NOT public.acc_has_permission(actor,'acc_prepare')
               OR NOT EXISTS (SELECT FROM public.access_control_projectaccess x
                    JOIN public.projects_project p ON p.id=x.project_id AND p.status='ACTIVE'
                    WHERE x.project_id={}::uuid AND x.user_id=actor AND x.active AND x.role='OPERATOR') THEN
              RAISE EXCEPTION 'Synthetic source unavailable' USING ERRCODE='42501';
            END IF;
            SELECT coalesce(jsonb_agg(projected ORDER BY projected->>'invoice_reference', projected->>'id'),'[]'::jsonb)
              INTO response
              FROM (SELECT jsonb_build_object('id',a.id,'supplier',v.name,
                   'invoice_reference',i.supplier_reference,'source_reference',n.reference,
                   'net',n.documented_net,'currency',i.currency) AS projected
            FROM public.purchasing_supplierinvoiceapproval a
            JOIN public.purchasing_supplierinvoice i ON i.id=a.invoice_id
            JOIN public.purchasing_invoicenetevidence n ON n.id=a.evidence_id AND n.invoice_id=i.id
            JOIN public.projects_project p ON p.id=i.project_id AND p.status='ACTIVE'
            JOIN public.projects_party v ON v.id=i.supplier_id AND v.active AND v.identity_kind='EXTERNAL'
            JOIN public.access_control_projectaccess x ON x.project_id=p.id AND x.user_id=actor
                                      AND x.active AND x.role='OPERATOR'
            CROSS JOIN LATERAL (SELECT public.purch_readiness_snapshot(i.id) AS value) readiness
            WHERE (approval_key IS NULL OR a.id=approval_key) AND i.project_id={}::uuid AND i.currency='EGP' AND n.shape='LINE_NET_ONLY'
              AND 1=(SELECT count(*) FROM public.purchasing_invoiceline item WHERE item.invoice_id=i.id)
              AND EXISTS (SELECT FROM public.purchasing_invoiceline item
                  JOIN public.purchasing_purchaseline pl ON pl.id=item.purchase_line_id AND pl.kind='SERVICE'
                  JOIN public.purchasing_purchaseevidence pe ON pe.id=pl.purchase_id AND pe.route='DIRECT'
                    AND pe.project_id=i.project_id AND pe.supplier_id=i.supplier_id AND pe.currency=i.currency
                  WHERE item.invoice_id=i.id)
              AND NOT EXISTS (SELECT FROM public.purchasing_atomicinvoicerule rule WHERE rule.invoice_id=i.id)
              AND NOT EXISTS (SELECT FROM public.purchasing_manualinvoiceposting m WHERE m.invoice_id=i.id)
              AND NOT EXISTS (SELECT FROM public.purchasing_workflow_first_payable w WHERE w.invoice_id=i.id)
              AND coalesce((readiness.value->>'ready')::boolean,false)
              AND readiness.value->>'fingerprint' = a.readiness_fingerprint
              AND (readiness.value->>'net_revision')::integer = n.revision
              ORDER BY i.supplier_reference,a.id LIMIT 100) candidates;
            RETURN response;
          END $f$;
          REVOKE ALL ON FUNCTION public.synthetic_accounting_source_review(integer,uuid) FROM PUBLIC;
          GRANT EXECUTE ON FUNCTION public.synthetic_accounting_source_review(integer,uuid) TO {};
        """).format(sql.Literal(oid), sql.Literal(who[0]), sql.Literal(project), sql.Literal(project), sql.Identifier(reader)))
