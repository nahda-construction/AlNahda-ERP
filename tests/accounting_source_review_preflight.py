"""Non-mutating verification of a separately commissioned disposable target."""
import re

import psycopg
from django.core.exceptions import ImproperlyConfigured


def require_commissioned(db, scope):
    name, oid, owner, owner_oid = scope
    if (not re.fullmatch(r"erp_accounting_source_[a-f0-9]{12}", name)
            or not re.fullmatch(r"acct_nav_owner_[a-f0-9]{10}", owner)
            or type(oid) is not int or oid <= 0 or type(owner_oid) is not int or owner_oid <= 0
            or (db["NAME"], db["USER"], db["HOST"]) != (name, owner, "127.0.0.1")
            or not db.get("PASSWORD")):
        raise ImproperlyConfigured("Dedicated accounting source-review lab identity required")
    try:
        with psycopg.connect(host="127.0.0.1", port=int(db.get("PORT") or 5432),
                             dbname=name, user=owner, password=db["PASSWORD"],
                             autocommit=True, connect_timeout=5) as conn:
            found = conn.execute("""
                SELECT d.datname,d.oid,r.rolname,r.oid, d.datdba=r.oid,
                       current_user=session_user,host(inet_server_addr()),host(inet_client_addr()),
                       current_setting('server_version_num')::int / 10000
                FROM pg_catalog.pg_database d JOIN pg_catalog.pg_roles r
                    ON r.rolname=session_user AND r.rolcanlogin
                WHERE d.datname=current_database()
            """).fetchone()
    except (ValueError, psycopg.Error):
        raise ImproperlyConfigured("Commissioned accounting test database is unavailable") from None
    if found != (name, oid, owner, owner_oid, True, True, "127.0.0.1", "127.0.0.1", 18):
        raise ImproperlyConfigured("Commissioned accounting test database identity does not match")
