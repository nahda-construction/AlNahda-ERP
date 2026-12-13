"""C08-03 transactional acceptance in project R, independent of the browser's project."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import time
from uuid import uuid4

from .files import filename, samples
from .service import Conflict, Denied, act, snapshot
from .settings import C08_SETUP
from .setup import connect


def wait_for(observer, waiter, blocker):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if observer.execute("SELECT %s = ANY(pg_blocking_pids(%s))",
                            (blocker.info.backend_pid, waiter.info.backend_pid)).fetchone()[0]:
            return
        time.sleep(0.02)
    raise AssertionError("Missing PostgreSQL lock wait in project R")


def submit(db, form, files):
    with db.transaction():
        return act(db, "R", "maker", form, files)


def expect_error(expected, call):
    try:
        call()
    except expected:
        return
    raise AssertionError(f"Expected {expected.__name__}")


def history(db):
    events = db.execute("""
        SELECT version,actor,receipt::text,token::text,rev,doc,action
        FROM draw_event WHERE project='R' ORDER BY version
    """).fetchall()
    originals = db.execute("""
        SELECT rev,fmt,sha,content FROM draw_file WHERE project='R' ORDER BY fmt
    """).fetchall()
    return events, originals


def verify():
    source = samples()
    files = {fmt: (filename("A", fmt), source["A", fmt]) for fmt in ("dwg", "pdf")}
    with (connect() as admin, connect(web=True) as one, connect(web=True) as two,
          ThreadPoolExecutor(max_workers=1) as workers):
        assert one.execute("SELECT current_user,session_user").fetchone() == ("draw_web", "draw_web")
        with one.transaction():
            ctx = snapshot(one, "R", "maker")
        upload = ctx["forms"][0]
        form = dict(action="upload", doc="drawing", rev="A", token=str(upload["token"]),
                    version=str(ctx["version"]), stage="تصميم أولي", start="2026-12-01",
                    due="2026-12-15", progress="20")
        assert history(admin) == ([], [])

        # Complete the service call, verify writes within its transaction, then abort it.
        with one.transaction(force_rollback=True):
            probe = act(one, "R", "maker", form, files)
            events, originals = history(one)
            assert len(events) == 1 and events[0][2] == str(probe) and len(originals) == 2
            assert history(admin) == ([], [])
        assert history(admin) == ([], [])
        with one.transaction():
            assert snapshot(one, "R", "maker")["version"] == ctx["version"]
        print("PASS R rollback after event and both originals, version unchanged")

        rival = dict(form, token=str(uuid4()))
        with one.transaction():
            receipt = act(one, "R", "maker", form, files)
            pending = workers.submit(submit, two, rival, files)
            wait_for(admin, two, one)
        expect_error(Conflict, pending.result)
        saved = history(admin)
        events, originals = saved
        assert events == [(ctx["version"] + 1, "maker", str(receipt), form["token"],
                           "A", "drawing", "upload")]
        assert originals == [("A", fmt, sha256(payload).hexdigest(), payload)
                             for fmt, (_, payload) in sorted(files.items())]
        assert submit(two, form, files) == receipt
        expect_error(Conflict, lambda: submit(two, dict(form, progress="21"), files))
        assert history(admin) == saved
        print("PASS R concurrent distinct keys serialized, stale conflict, exact replay and mismatch", receipt)

        # A valid version alone grants neither review authority nor premature issue.
        for user, step in (("maker", "review"), ("issuer", "issue"), ("outsider", "review")):
            request = dict(action=step, doc="drawing", rev="A", version="1", token=str(uuid4()))
            with one.transaction():
                expect_error(Denied, lambda: act(one, "R", user, request, {}))
        assert history(admin) == saved
        print("PASS wrong actor, premature issue and foreign project denied without writes")

        # The inactive account is visible only in this rollback-only transaction.
        with admin.transaction(force_rollback=True):
            assert admin.execute("UPDATE auth_user SET is_active=false WHERE username='maker'").rowcount == 1
            admin.execute("SET LOCAL ROLE draw_web")
            expect_error(Denied, lambda: submit(admin, form, files))
        assert submit(one, form, files) == receipt

        with admin.transaction():
            changed = admin.execute("""
                UPDATE draw_access SET enabled=false
                WHERE project='R' AND actor='maker' AND enabled
            """)
            assert changed.rowcount == 1
            pending = workers.submit(submit, two, form, files)
            wait_for(one, two, admin)
        expect_error(Denied, pending.result)
        expect_error(Denied, lambda: submit(one, form, files))
        assert history(admin) == saved
        print("PASS R inactive account denied, withdrawal after observed wait blocks replay; history intact")


if __name__ == "__main__":
    if not __debug__ or not C08_SETUP:
        raise SystemExit("Use the isolated C08-03 observer with assertions enabled")
    verify()
