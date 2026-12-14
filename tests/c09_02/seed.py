"""Create a disposable trust boundary, then close intake before the first request."""

import os, sys
from pathlib import Path
import django
from psycopg import sql
from .settings import CO_SETUP, db

if __name__ != "__main__" or not CO_SETUP or not __debug__:
    raise SystemExit
django.setup()
from django.db import connection, transaction
from django.contrib.auth.models import User
from apps.projects.models import Party, Project
from tests.c05_01.domain import stamp
import json

with transaction.atomic(), connection.cursor() as c:
    if sys.argv[1:] == ["freeze"]:
        c.execute("REVOKE INSERT(code,body) ON co_offer FROM co_issuer")
        c.execute("ALTER ROLE co_issuer NOLOGIN")
        c.execute(
            """SELECT code,body,seal FROM co_offer WHERE issuer='co_issuer' AND issued<=clock_timestamp() ORDER BY code"""
        )
        rows = c.fetchall()
        assert not Project.objects.exists() and [r[0] for r in rows] == list("ABCDEFG")
        for code, body, seal in rows:
            assert stamp(json.loads(bytes(body))) == seal
            for duty in ("convert", "manager"):
                c.execute(
                    "INSERT INTO co_right(code,actor,duty) SELECT %s,id,%s FROM auth_user WHERE username=%s",
                    [code, duty, duty],
                )
        c.execute("""SELECT bool_and(NOT has_any_column_privilege(rolname,'co_offer','INSERT,UPDATE')
          AND NOT has_table_privilege(rolname,'co_offer','DELETE,TRUNCATE'))
          FROM pg_roles WHERE rolname IN ('co_web','co_issuer')""")
        assert c.fetchone() == (True,)
        print("CV01 issuer frozen, seven immutable envelopes, zero projects")
    else:
        for role, key in [("co_issuer", "CO_ISSUER"), ("co_web", "CO_DB_SECRET")]:
            c.execute(
                sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(os.environ[key])
                )
            )
        c.execute(
            sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(
                sql.Identifier(db["NAME"])
            )
        )
        c.execute(Path(__file__).with_name("schema.sql").read_text())
        for k in "ABCDEFG":
            Party.objects.create(
                code="OWNER-" + k, name="مالك مختبري " + k, identity_kind="EXTERNAL"
            )
        for name in ["convert", "manager", "outside"]:
            User.objects.create_user(username=name, password=os.environ["CO_PASSWORD"])
