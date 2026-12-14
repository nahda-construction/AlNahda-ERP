"""Independent synthetic certificates bound to the two real lab receipts."""

from base64 import b64encode
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from psycopg import sql
from tests.c08_01.service import snapshot
from tests.c08_01.setup import connect, CPM_SETUP
from .domain import raw, sha, seal, basis


def documents(project, day):
    # Small synthetic site image and a dated delivery obstruction record.
    from struct import pack
    import zlib

    def chunk(key, value):
        return (
            pack(">I", len(value)) + key + value + pack(">I", zlib.crc32(key + value))
        )

    image = b"\x89PNG\r\n\x1a\n" + chunk(
        b"IHDR", pack(">IIBBBBB", 32, 24, 8, 2, 0, 0, 0)
    )
    pixels = b"".join(
        b"\0" + (b"\x51\xaa\xe0" if i < 12 else b"\xda\xb1\x73") * 32 for i in range(24)
    )
    image += chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")
    note = "B-13 · تأخر النقل · لم يصل التوريد في نافذة 15–17 · مهندس الموقع".encode()
    return {
        name: dict(
            ref=name,
            project=project,
            day=day,
            scope="W1",
            activity=stage,
            source="سجل الموقع / 1",
            kind=kind,
            stamp=sha(body),
            data=b64encode(body).decode(),
        )
        for name, stage, kind, body in (
            ("A-13", "A", "image/png", image),
            ("B-13", "B", "text/plain", note),
        )
    }


def sources():
    path = Path(os.environ["CPM_DIR"], "cost")
    data = path.read_bytes()
    assert sha(data) == path.with_suffix(".sha").read_text()
    cost = json.loads(data)
    s = cost["packet"]
    with connect(True) as db, db.transaction():
        state = snapshot(db, "P", "manager")
        time = {
            k: state[k]
            for k in ("source", "edition", "source_id", "history", "project")
        }
    nodes = s["source"]["destinations"]
    mapping = dict(
        version="EP-1",
        schedule=time["project"],
        project=s["project"],
        owner=s["owner"],
        company=s["company"],
        currency=s["currency"],
        nodes=dict(W1=nodes["CR-A"], W2=nodes["CR-B"]),
        activities=dict(A="W1", B="W1", C="W2", D="W2"),
        baseline=s["budget"]["original"]["fingerprint"],
        plan=time["history"][-1]["receipt"],
        valuation=cost["events"]["approve"]["receipt"],
        time_hash=seal(time),
        cost_hash=seal(cost),
        until="2026-12-13T17:00:00+02:00",
        known=datetime.now(timezone.utc).isoformat(),
        weights=dict(W1=60, W2=40),
        profile=dict(
            A=["2026-12-13 14:00", 50],
            B1=["2026-12-13 17:00", 10],
            B2=["2026-12-15 09:00", 40],
            C1=["2026-12-13 12:00", 25],
            C2=["2026-12-13 14:00", 25],
            D=["2026-12-15 11:00", 50],
        ),
    )
    mapping["from"] = "2026-11-01"
    day = mapping["until"][:10]
    evidence = dict(
        day=day,
        quantity=50,
        unit="م²",
        stages=["C1"],
        measurement="SURVEY-A-13",
        acceptance="STAGE-C1-13",
        activity_log=time["source"]["actual"]["A"]["origin"],
        delay=dict(
            node="B",
            hours=2,
            origin="P-DEL7",
            document="B-13",
            owner="مهندس الموقع",
            reason="تأخر النقل",
        ),
        docs=documents(s["project"], day),
    )
    for name, stage, unit, amount in (
        ("measurement", "A", "م²", 50),
        ("acceptance", "C1", "مرحلة", 25),
    ):
        scope = mapping["activities"][stage[0]]
        evidence[name] = dict(
            ref=evidence[name],
            project=mapping["project"],
            node=nodes["CR-A" if scope == "W1" else "CR-B"],
            activity=stage[0],
            stage=stage,
            day=day,
            unit=unit,
            amount=amount,
            version=1,
            verified_by="reviewer",
            plan=mapping["plan"],
        )
    # Independent previous close certificates precede the first activity.
    previous = {
        k: dict(
            end=end,
            ref="ZERO-" + k,
            project=s["project"],
            verified_by="reviewer",
            quantity=0,
            stages=[],
        )
        for k, end in (
            ("daily", "2026-12-12"),
            ("weekly", "2026-12-12"),
            ("monthly", "2026-11-30"),
        )
    }
    return dict(time=time, cost=cost, map=mapping, evidence=evidence, previous=previous)


if __name__ == "__main__":
    assert CPM_SETUP and __debug__
    bundle = sources()
    basis(bundle)
    with connect() as db, db.transaction():
        db.execute(
            sql.SQL("CREATE ROLE ep_web LOGIN NOINHERIT PASSWORD {}").format(
                sql.Literal(os.environ["EP_PASSWORD"])
            )
        )
        db.execute(Path(__file__).with_name("schema.sql").read_text())
        db.execute(
            "INSERT INTO ep_source(project,body,stamp) VALUES('P',%s,%s)",
            (raw(bundle), seal(bundle)),
        )
        for actor, duty in (
            ("manager", "manager"),
            ("planner", "engineer"),
            ("reviewer", "technical"),
        ):
            db.execute(
                "INSERT INTO ep_right(project,actor,duty) VALUES('P',%s,%s)",
                (actor, duty),
            )
    print("EP alignment", seal(bundle))
