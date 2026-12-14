"""Observe lock queues, without sleeps inside the business action."""

from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from uuid import uuid4

from tests.invoice_pilot_browser_acceptance import runtime_connection


def queued(owner, job):
    deadline = monotonic() + 10
    while not owner.execute("""SELECT EXISTS(SELECT FROM pg_stat_activity
                WHERE pg_backend_pid()=ANY(pg_blocking_pids(pid)) AND usename='d_web')""").fetchone()[
        0
    ]:
        assert monotonic() < deadline and not job.done()
        owner.execute("SELECT pg_stat_clear_snapshot()")
        sleep(0.02)


def compete(f, s, docs, who, seal, call):
    winner, loser = docs
    other = call(f, s, loser, who)["seal"]
    with ThreadPoolExecutor(1) as pool:
        with runtime_connection(f.db, "d_web", f.env["POSTGRES_PASSWORD"]) as conn:
            conn.execute(
                "SELECT b2.convert(%s,%s,%s,%s,%s)",
                [s.task, s.users[who].pk, winner, seal, uuid4()],
            )
            future = pool.submit(call, f, s, loser, who, other, uuid4())
            queued(conn, future)
        assert future.result()["hold"] == "COVERED"
    print("PASS competing service invoices, one receipt row", winner, loser)


def suspend(f, db, s, inv, call):
    seal = call(f, s, inv, "manager")["seal"]
    actor = s.users["inspect"].pk
    for action in ("source_read", "original", "suspend"):
        db.execute(
            "INSERT INTO d.assignment VALUES(%s,%s,%s,'direct',true)",
            [s.task, actor, action],
        )
    with ThreadPoolExecutor(1) as pool:
        with runtime_connection(f.db, "d_web", f.env["POSTGRES_PASSWORD"]) as c:
            state = c.execute("SELECT d.source(%s,%s)", [s.task, actor]).fetchone()[0]
            row = state["receipts"][0]
            c.execute(
                "SELECT d.record(%s,%s,'suspend',%s,%s,'withdrawn',NULL,%s)",
                [s.task, actor, row["receipt"], row["version"], state["seen"]],
            )
            job = pool.submit(call, f, s, inv, "manager", seal, uuid4())
            queued(c, job)
        assert job.result()["hold"] == "SOURCE_OR_REVIEW"
    print("PASS superseded receipt blocked after waiting")
