"""Seal the persisted A stream only. B–G are the original downstream controls."""

import os
import re

import psycopg

from tests.c09_02.issue import issue

from .domain import ORDER, check, digest, raw, replay


def envelope(c, owner):
    profile = c.execute("SELECT payload FROM crm_profile").fetchone()[0]
    rows = c.execute(
        "SELECT seq,action,actor,body,stamp FROM crm_event ORDER BY seq"
    ).fetchall()
    events = replay(profile, rows)
    check(len(events) == len(ORDER) and owner == profile["owner"])
    by = {e["action"]: e["result"] for e in events}
    history = [by["first"], by["second"]]
    seal = history[-1]["seal"]
    proof = [by[k] for k in ("approved", "sent", "accepted")]
    check(all(e["seal"] == seal for e in proof))
    # Independent post-acceptance readiness documents for the existing conversion lab.
    ready = {
        k: dict(id=k + "-A", seal=seal)
        for k in ("contract", "rights", "scope", "budget", "schedule")
    }
    annex = dict(
        id="ADD-A",
        base=seal,
        from_date="2025-03-01",
        price=110,
        signed_by=profile["mandate"]["rep"],
        component="E1",
        owner=owner,
    )
    return dict(
        code="A",
        history=history,
        proof=proof,
        authority=profile["authority"],
        mandate=profile["mandate"],
        survey=dict(
            ref=by["visit"]["document"]["id"],
            opportunity=by["lead"]["opportunity"],
            amount=f"{by['visit']['survey']}.00",
        ),
        ready=ready,
        start="2025-02-01",
        annex=annex,
        annex_seal=digest(annex),
    )


if __name__ == "__main__":
    db = os.environ["POSTGRES_DB"]
    check(re.fullmatch("erp_co_[a-f0-9]{12}", db) and __debug__)
    with psycopg.connect(
        host="127.0.0.1",
        port=os.environ["POSTGRES_PORT"],
        dbname=db,
        user="co_issuer",
        password=os.environ["POSTGRES_PASSWORD"],
    ) as c:
        check(
            c.execute("SELECT current_setting('cluster_name'),session_user").fetchone()
            == ("nahda-co-" + db[-12:], "co_issuer")
        )
        for owner, code in c.execute(
            "SELECT id,code FROM projects_party ORDER BY code"
        ).fetchall():
            k = code[-1]
            body = envelope(c, str(owner)) if k == "A" else issue(k, str(owner))
            c.execute("INSERT INTO co_offer(code,body) VALUES(%s,%s)", [k, raw(body)])
            if k == "A":
                print("O5 issued", digest(body), body["history"][-1]["seal"])
