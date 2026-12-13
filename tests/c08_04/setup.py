"""Provision only the disposable C08-04 cluster attested by the lab settings."""
import os
from pathlib import Path

import django
import psycopg
from psycopg import sql

from tests.c08_03.files import samples
from .settings import C08_SETUP, db


def connect(web=False):
    return psycopg.connect(
        host=db["HOST"], port=db["PORT"], dbname=db["NAME"],
        user="quality_web" if web else db["USER"],
        password=os.environ["C08_WEB_PASSWORD"] if web else db["PASSWORD"],
        autocommit=True, options="-c statement_timeout=15000",
    )


def seed():
    if not C08_SETUP or not __debug__:
        raise SystemExit("Use the C08-04 setup connection with assertions enabled")
    django.setup()
    from django.contrib.auth.models import User

    for name in ("planner", "foreman", "inspector", "repairer", "consultant", "manager", "outsider"):
        User.objects.create_user(name, password=os.environ["C08_PASSWORD"])
    with connect() as admin, admin.transaction():
        admin.execute(sql.SQL("CREATE ROLE quality_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["C08_WEB_PASSWORD"])))
        admin.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(
            sql.Identifier(db["NAME"])))
        # A single update column allows locking the user row without account administration.
        admin.execute("GRANT SELECT, UPDATE(last_login) ON auth_user TO quality_web")
        admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON django_session TO quality_web")
        admin.execute(Path(__file__).with_name("schema.sql").read_text())
        originals = samples()
        for fmt in ("dwg", "pdf"):
            admin.execute("INSERT INTO quality_drawing VALUES (%s,%s)", (fmt, originals["B", fmt]))


if __name__ == "__main__":
    seed()
