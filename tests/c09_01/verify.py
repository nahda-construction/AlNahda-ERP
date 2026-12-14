"""Join the persisted upstream, the original consumer and its activation receipt."""

import json
import os
from pathlib import Path

import psycopg

from tests.c09_02.settings import CO_SETUP, db

from .domain import digest, raw, replay

if __name__ != "__main__" or not CO_SETUP or not __debug__:
    raise SystemExit
with psycopg.connect(
    host=db["HOST"],
    port=db["PORT"],
    dbname=db["NAME"],
    user=db["USER"],
    password=db["PASSWORD"],
) as c:
    profile = c.execute("SELECT payload FROM crm_profile").fetchone()[0]
    events = replay(
        profile,
        c.execute(
            "SELECT seq,action,actor,body,stamp FROM crm_event ORDER BY seq"
        ).fetchall(),
    )
    assert raw(events) == Path(os.environ["CO_DIR"], "trace").read_bytes()
    by = {e["action"]: e["result"] for e in events}
    data, seal = c.execute(
        "SELECT body,seal FROM co_offer WHERE code='A' AND issuer='co_issuer'"
    ).fetchone()
    source = json.loads(data)
    assert raw(source) == bytes(data)
    assert source["history"] == [by["first"], by["second"]]
    assert source["proof"] == [by[k] for k in ("approved", "sent", "accepted")]
    assert source["survey"] == dict(
        ref="VISIT-A", opportunity="LEAD-A", amount="750.00"
    )
    assert (
        source["mandate"] == profile["mandate"]
        and source["authority"] == profile["authority"]
    )
    assert seal == digest(source)
    ((body, receipt),) = c.execute(
        "SELECT body,receipt FROM co_event WHERE code='A' AND action='convert'"
    ).fetchall()
    pending = json.loads(body)
    assert pending["source"] == seal and pending["result"] == dict(
        offer=by["second"]["quote"], proof=source["proof"], status="PENDING"
    )
    active = json.loads(
        c.execute(
            "SELECT body FROM co_event WHERE code='A' AND action='activate'"
        ).fetchone()[0]
    )
    assert (
        active["previous"]["convert"] == str(receipt)
        and active["result"]["offer"] == by["second"]["seal"]
    )
    assert c.execute("""SELECT bool_and(NOT has_any_column_privilege(rolname,'crm_event','INSERT,UPDATE')
    AND NOT has_any_column_privilege(rolname,'co_offer','INSERT,UPDATE'))
    FROM pg_roles WHERE rolname IN ('co_web','co_issuer','crm_web')""").fetchone() == (
        True,
    )
    print(
        "PASS O5 consumer receipt", receipt, "source", seal, "survey retained on LEAD-A"
    )
