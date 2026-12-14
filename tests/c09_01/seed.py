import os
from pathlib import Path

import django
from psycopg import sql
from psycopg.types.json import Jsonb

from tests.c09_02.settings import CO_SETUP

if __name__ != "__main__" or not CO_SETUP or not __debug__:
    raise SystemExit
django.setup()
from apps.projects.models import Party
from django.contrib.auth.models import User
from django.db import connection, transaction

from .domain import STEPS

with transaction.atomic(), connection.cursor() as c:
    c.execute(
        sql.SQL("CREATE ROLE crm_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["CRM_SECRET"])
        )
    )
    c.execute(Path(__file__).with_name("schema.sql").read_text())
    owner = str(Party.objects.get(code="OWNER-A", active=True).pk)
    profile = dict(
        owner=owner,
        template=dict(
            id="FINISH/1",
            approved="LIBRARY/1",
            items=[["W1", "محارة", "م²"], ["W2", "دهان", "م²"]],
        ),
        authority=dict(
            manager="SALES-MANAGER",
            grant="APPROVE-A",
            start="2024-12-01",
            end="2025-01-31",
        ),
        mandate=dict(
            rep="CLIENT-REP-A", client="CLIENT-A", owner=owner, id="MANDATE-A"
        ),
    )
    profile["actors"] = {}
    for name in sorted({step[0] for step in STEPS.values()}):
        u = User.objects.create_user(username=name, password=os.environ["CO_PASSWORD"])
        c.execute("INSERT INTO crm_grant(actor) VALUES(%s)", [u.pk])
        profile["actors"][name] = u.pk
    c.execute("INSERT INTO crm_profile VALUES(1,%s)", [Jsonb(profile)])
