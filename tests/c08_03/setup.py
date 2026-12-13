"""Provision only the disposable C08-03 cluster attested by the lab settings."""
import os
from pathlib import Path

import django
import psycopg
from psycopg import sql

from .settings import C08_SETUP, db


def connect(web=False):
    return psycopg.connect(
        host=db["HOST"], port=db["PORT"], dbname=db["NAME"],
        user="draw_web" if web else db["USER"],
        password=os.environ["C08_WEB_PASSWORD"] if web else db["PASSWORD"],
        autocommit=True, options="-c statement_timeout=15000",
    )


def seed():
    if not C08_SETUP or not __debug__:
        raise SystemExit("Use the C08-03 setup connection with assertions enabled")
    django.setup()
    from django.contrib.auth.models import User

    for name in ("maker", "reviewer", "approver", "issuer", "field", "outsider"):
        User.objects.create_user(name, password=os.environ["C08_PASSWORD"])
    with connect() as admin, admin.transaction():
        admin.execute(sql.SQL("CREATE ROLE draw_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["C08_WEB_PASSWORD"])))
        admin.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(
            sql.Identifier(db["NAME"])))
        # A single update column allows locking the user row without account administration.
        admin.execute("GRANT SELECT, UPDATE(last_login) ON auth_user TO draw_web")
        admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON django_session TO draw_web")
        admin.execute(Path(__file__).with_name("schema.sql").read_text())


if __name__ == "__main__":
    seed()
