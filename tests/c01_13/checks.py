"""Assertions use read-back through the observer and requests through the restricted role."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from playwright.sync_api import expect
from psycopg import errors

from tests.c01_invoice_from_written_receipts_browser import (
    fo,
    runtime_connection,
    staging,
)

from .evidence import certify
from .races import compete, queued, suspend


def call(f, s, inv, actor, seal=None, key=None):
    with runtime_connection(f.db, "d_web", f.env["POSTGRES_PASSWORD"]) as conn:
        return conn.execute(
            "SELECT b2.convert(%s,%s,%s,%s,%s)",
            [s.task, f.people[actor].pk, inv, seal, key],
        ).fetchone()[0]


def reject(error, func, *args):
    try:
        func(*args)
    except error:
        return
    raise AssertionError("unexpected acceptance")


def effects(db):
    return db.execute("""SELECT (SELECT count(*) FROM b2.approval),
        (SELECT count(*) FROM b2.allocation),(SELECT count(*) FROM b2.posting),
        (SELECT count(*) FROM b2.supplier_item),(SELECT count(*) FROM b2.receipt),
        (SELECT count(*) FROM b2.request)""").fetchone()


def waited(f, db, s, inv, seal, gate):
    with ThreadPoolExecutor(1) as pool:
        with db.transaction():
            if gate:
                db.execute("UPDATE b2.gate SET enabled=false WHERE task=%s", [s.task])
            else:
                db.execute("UPDATE b2.period SET opened=false")
            future = pool.submit(call, f, s, inv, "manager", seal, uuid4())
            queued(db, future)
        if gate:
            reject(errors.InsufficientPrivilege, future.result)
            db.execute("UPDATE b2.gate SET enabled=true WHERE task=%s", [s.task])
        else:
            assert future.result()["hold"] == "PERIOD"
            db.execute("UPDATE b2.period SET opened=true")
    print("PASS observed blocked writer, rechecked", "grant" if gate else "period")


def controls(f, db, cases):
    s, (inv,) = cases["FULL"]
    empty = effects(db)
    assert empty == (0,) * 6
    result = call(f, s, inv, "manager")
    assert result["hold"] == "PREPARER_UNPROVEN", result
    with runtime_connection(f.db, "d_web", f.env["POSTGRES_PASSWORD"]) as c:
        assert not c.execute("""SELECT bool_or(has_table_privilege(oid,'INSERT,UPDATE,DELETE,TRUNCATE'))
            FROM pg_class WHERE relnamespace='b2'::regnamespace AND relkind='r'""").fetchone()[
            0
        ]
    foreign = f.people["foreign"].pk
    db.execute("INSERT INTO b2.gate(task,actor) VALUES(%s,%s)", [s.task, foreign])
    for action in ("read", "original"):
        db.execute(
            "INSERT INTO d.assignment VALUES(%s,%s,%s,'direct',true)",
            [s.task, foreign, action],
        )
    reject(errors.InsufficientPrivilege, call, f, s, inv, "foreign")
    certify(db, s, inv, 12000, "ZERO")
    seal = call(f, s, inv, "manager")["seal"]
    reject(errors.CheckViolation, call, f, s, inv, "manager", "0" * 64, uuid4())
    for who in ("accountant", "approve", "outsider"):
        reject(errors.InsufficientPrivilege, call, f, s, inv, who)
    reject(errors.InsufficientPrivilege, call, f, s, cases["SERVICE"][1][0], "manager")
    for gate in (True, False):
        waited(f, db, s, inv, seal, gate)
    db.execute("""CREATE FUNCTION b2.fail_late() RETURNS trigger LANGUAGE plpgsql AS $$
       BEGIN RAISE EXCEPTION 'synthetic receipt interruption'; END $$;
       CREATE TRIGGER fault AFTER INSERT ON b2.receipt FOR EACH ROW EXECUTE FUNCTION b2.fail_late()""")
    reject(errors.RaiseException, call, f, s, inv, "manager", seal, uuid4())
    db.execute("DROP TRIGGER fault ON b2.receipt")
    assert effects(db) == empty
    print(
        "PASS missing maker, stale fingerprint, scope and late receipt rollback", empty
    )


def exercise(f, db, cases):
    db.execute("INSERT INTO b2.period VALUES('SYN-N','2026-12-01',true)")
    for code, (s, docs) in cases.items():
        who = "approve" if code == "PART" else "manager"
        db.execute(
            "INSERT INTO b2.gate(task,actor) VALUES(%s,%s)", [s.task, s.users[who].pk]
        )
        if code != "FULL":
            for inv, net in zip(
                docs,
                [4800, 7200, 12000]
                if code == "PART"
                else ([500, 500] if code == "SERVICE" else [12000]),
                strict=True,
            ):
                certify(
                    db,
                    s,
                    inv,
                    11999 if code == "NET" else net,
                    "UNKNOWN" if code == "TAX" else "NA",
                )
    controls(f, db, cases)
    stale, docs = cases["STALE"]
    suspend(f, db, stale, docs[0], call)
    print("PASS controls")
    screen(f, db, cases)


def screen(f, db, cases):
    env = f.env | {
        "ERP_DURABLE_INVOICE": "0",
        "ERP_PROCUREMENT_LAB": "0",
        "DJANGO_SETTINGS_MODULE": "tests.c01_13.settings",
        "B2_ISOLATED": "1",
    }
    blocks = {
        "S2": "OWNER_ONLY",
        "S3": "AGENCY_ONLY",
        "S4": "PST-026",
        "S1U": "RECOVERY_UNKNOWN",
        "NO_GRNI": "PST-004",
        "TAX": "RULE_OR_TAX",
        "NET": "NET",
        "STALE": "SOURCE_OR_REVIEW",
    }
    with staging(env) as (origin, _):
        pages = {
            who: fo.login(f, origin, f.people[who])
            for who in ("manager", "approve", "outsider")
        }
        for code, (s, docs) in cases.items():
            who = "approve" if code == "PART" else "manager"
            page = pages[who]
            for n, inv in enumerate(docs):
                url = origin + f"/employees/b2/{s.task}/{inv}/"
                assert pages["outsider"].request.get(url).status == 404
                assert page.goto(url).status == 200
                before = effects(db)
                reason = (
                    "COVERED"
                    if (code == "PART" and n == 2) or (code == "SERVICE" and n == 1)
                    else blocks.get(code)
                )
                if reason:
                    expect(page.locator("#hold")).to_contain_text(reason)
                    expect(page.locator("form")).to_have_count(0)
                    assert call(f, s, inv, who, "invalid", uuid4())["hold"] == reason
                    if code in ("S4", "S1U"):
                        expect(page.locator("#known")).to_contain_text("12000")
                    assert effects(db) == before
                    if code == "SERVICE":
                        db.execute(
                            "INSERT INTO b2.notice VALUES(%s,'Same service previously covered')",
                            [s.task],
                        )
                        assert call(f, s, inv, who)["hold"] == "PRIOR_COVERAGE"
                    print("PASS HOLD", code, reason, inv)
                    continue
                seal = page.locator("[name=seal]").input_value()
                key = page.locator("[name=key]").input_value()
                if code == "SERVICE":
                    compete(f, s, docs, who, seal, call)
                if code == "S1":
                    with ThreadPoolExecutor(2) as pool:
                        jobs = [
                            pool.submit(call, f, s, inv, who, seal, uuid4())
                            for _ in range(2)
                        ]
                    assert len({job.result()["receipt"] for job in jobs}) == 1
                page.locator("button").click()
                token = page.locator("#receipt").inner_text()
                for replay in (key, uuid4()):
                    response = call(f, s, inv, who, seal, replay)
                    assert response["receipt"] == token and response["same"] == (
                        code == "PART"
                    )
                amount = {"PART": [4800, 7200][n], "SERVICE": 500}.get(code, 12000)
                assert response["amount"] == amount
                assert db.execute(
                    """SELECT p.debit,p.credit,p.amount,s.amount,s.supplier=i.supplier
                   FROM b2.posting p JOIN b2.supplier_item s USING(invoice)
                   JOIN d.draft i ON i.id=p.invoice WHERE p.invoice=%s""",
                    [inv],
                ).fetchone() == (
                    "expense" if code == "SERVICE" else "GRNI",
                    "AP",
                    amount,
                    amount,
                    True,
                )
                balance = db.execute(
                    """SELECT coalesce((SELECT sum(amount) FROM b2.grni WHERE task=%s),0)
                     -coalesce((SELECT sum(p.amount) FROM b2.posting p JOIN d.draft i ON i.id=p.invoice
                        WHERE p.debit='GRNI' AND i.task=%s),0)""",
                    [s.task, s.task],
                ).fetchone()[0]
                assert balance == (7200 if code == "PART" and n == 0 else 0)
                print(
                    "PASS",
                    code,
                    inv,
                    amount,
                    "receipt",
                    token,
                    "GRNI left",
                    balance,
                    "same",
                    response["same"],
                )
                if code == "FULL":
                    reject(
                        errors.UniqueViolation,
                        call,
                        f,
                        cases["PART"][0],
                        cases["PART"][1][0],
                        "approve",
                        seal,
                        key,
                    )
                    reject(
                        errors.CheckViolation,
                        db.execute,
                        "UPDATE b2.approval SET maker=actor",
                    )

                    db.execute(
                        "UPDATE b2.gate SET enabled=false WHERE task=%s", [s.task]
                    )
                    assert page.request.get(url).status == 404
                    reject(
                        errors.InsufficientPrivilege, call, f, s, inv, who, seal, key
                    )
                    assert db.execute(
                        "SELECT token::text FROM b2.receipt WHERE invoice=%s", [inv]
                    ).fetchone() == (token,)
                if code == "S1":
                    db.execute(
                        "INSERT INTO b2.notice VALUES(%s,'Owner payment reported, no discharge')",
                        [s.task],
                    )
                    assert call(f, s, inv, who)["receipt"] == token
                    assert db.execute(
                        "SELECT amount FROM b2.supplier_item WHERE invoice=%s", [inv]
                    ).fetchone() == (12000,)
    assert effects(db)[:5] == (5, 7, 5, 5, 5)
    print("PASS 5 approvals / 7 allocations / 5 balanced pairs / 5 AP / 5 receipts")
