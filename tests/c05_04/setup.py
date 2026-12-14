"""Isolated source owners. No financial input from a report request."""

import os, json
from pathlib import Path
from psycopg.types.json import Jsonb
from tests.c07_03 import setup as fin, service as s, publisher
from tests.c08_02.domain import seal, sha
from .issuer import projects


def replay():
    fin.upstream()
    with fin.connect() as db, db.transaction():
        fin.install(db)
    with fin.connect(True) as db:
        for project, refs in [
            (s.A, ["S1", "S2"]),
            (s.B, ["unit", "release", "invoice", "advance", "advance_bill"]),
        ]:
            for ref in refs:
                with db.transaction():
                    view = s.screen(db, project, "manager")
                    c = next(c for c in view["cards"] if c["cert"]["ref"] == ref)
                    s.act(
                        db,
                        project,
                        "manager",
                        dict(
                            key=c["key"], ref=ref, channel="register", token=c["token"]
                        ),
                    )
        publisher.publish()
        for actor in ["maker", "checker", "handler", "inspector"]:
            for code in s.LANES:
                with db.transaction():
                    view = s.screen(db, s.B, actor)
                    card = next(c for c in view["controls"] if c["doc"]["id"] == code)
                    form = card["forms"][0].copy()
                    form.pop("allocation")
                    s.act(
                        db,
                        s.B,
                        actor,
                        dict(
                            form,
                            scope=str(view["scope_version"]),
                            code=code,
                            reason="مطابقة الأثر",
                        ),
                    )
        for ref in ["revision", "earn"]:
            with db.transaction():
                c = next(
                    c
                    for c in s.screen(db, s.B, "manager")["cards"]
                    if c["cert"]["ref"] == ref
                )
                s.act(
                    db,
                    s.B,
                    "manager",
                    dict(key=c["key"], ref=ref, channel="register", token=c["token"]),
                )


def register(db, p, v, data):
    db.execute(
        "INSERT INTO signed54 VALUES (%s,%s,%s,%s)", (p, v, Jsonb(data), seal(data))
    )


def install():
    path = Path(os.environ["DASH_DIR"], "progress")
    raw = path.read_bytes()
    assert sha(raw) == path.with_suffix(".sha").read_text()
    feed = json.loads(raw)
    assert (
        seal(feed["body"]) == feed["stamp"]
        and feed["body"]["approval_scope"] == "internal"
    )
    with fin.connect() as db, db.transaction():
        db.execute(Path(__file__).with_name("schema.sql").read_text())
        register(db, "EP", 1, feed)
        for p in (s.A, s.B):
            root, _, _ = s.source(db, p)
            register(
                db,
                p,
                1,
                dict(issuer="archive-office", root=root, known="2026-03-03", version=1),
            )
        for p, doc in projects().items():
            register(db, p, 1, doc)
        for p in ["R", "S", "EP", s.A, s.B]:
            db.execute(
                "INSERT INTO scope54 VALUES ('manager',%s,true,true,true,true)", (p,)
            )
        db.execute(
            "INSERT INTO scope54 SELECT 'checker',project,true,true,false,true FROM scope54 WHERE actor='manager'"
        )
        db.execute("INSERT INTO scope54 VALUES ('recorder' ,'R',false,true,true,true)")
        print(
            "C07-03/C06-03 receipts",
            db.execute(
                "SELECT code,receipt FROM ct_event WHERE stage='match'"
            ).fetchall(),
        )


if __name__ == "__main__" and fin.VALUATION_SETUP and __debug__:
    replay()
    install()
