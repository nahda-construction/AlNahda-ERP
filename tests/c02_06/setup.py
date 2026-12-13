"""Provision only the disposable C02-06 cluster attested by the lab settings."""
import os
from pathlib import Path

import django
import psycopg
from psycopg import sql

from .settings import RETURNS_SETUP, db


def connect(web=False):
    return psycopg.connect(
        host=db["HOST"], port=db["PORT"], dbname=db["NAME"],
        user="returns_web" if web else db["USER"],
        password=os.environ["RETURNS_WEB_PASSWORD"] if web else db["PASSWORD"],
        autocommit=True, options="-c statement_timeout=15000",
    )


def seed():
    if not RETURNS_SETUP or not __debug__:
        raise SystemExit("Use the C02-06 setup connection with assertions enabled")
    django.setup()
    from django.contrib.auth.models import User

    for name in ("keeper", "manager", "second", "outsider", "remote"):
        User.objects.create_user(name, password=os.environ["RETURNS_PASSWORD"])
    with connect() as admin, admin.transaction():
        admin.execute(sql.SQL("CREATE ROLE returns_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["RETURNS_WEB_PASSWORD"])))
        admin.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(
            sql.Identifier(db["NAME"])))
        # A single update column allows locking the user row without account administration.
        admin.execute("GRANT SELECT, UPDATE(last_login) ON auth_user TO returns_web")
        admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON django_session TO returns_web")
        admin.execute(Path(__file__).with_name("schema.sql").read_text())
        from .fixtures import seed_register
        seed_register(admin)


if __name__ == "__main__":
    seed()
