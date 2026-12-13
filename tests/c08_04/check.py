"""C08-04 transactional acceptance on lot R, separate from the browser lots."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import time
from uuid import uuid4

from .assets import assets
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
    raise AssertionError("Missing PostgreSQL lock wait on lot R")


def submit(db, form, actor="planner"):
    with db.transaction():
        return act(db, "R", actor, form, {})


def expect_error(expected, call):
    try:
        call()
    except expected:
        return
    raise AssertionError(f"Expected {expected.__name__}")


def history(db):
    events = db.execute("""
        SELECT version,actor,receipt::text,token::text,action,data,at
        FROM quality_event WHERE lot='R' ORDER BY version
    """).fetchall()
    originals = db.execute("""
        SELECT version,kind,name,sha,content FROM quality_file WHERE lot='R' ORDER BY kind
    """).fetchall()
    return events, originals


def verify():
    with (connect() as admin, connect(web=True) as one, connect(web=True) as two,
          ThreadPoolExecutor(max_workers=1) as workers):
        assert one.execute("SELECT current_user,session_user").fetchone() == ("quality_web", "quality_web")
        with one.transaction():
            ctx = snapshot(one, "R", "planner")
        assert ctx["version"] == 0
        plan = next(item for item in ctx["forms"] if item["action"] == "plan")
        form = dict(lot="R", action="plan", token=str(plan["token"]), version="0",
                    stage="تركيب", point="فحص السطح", stop="قبل التغطية", site="القطاع الشرقي")
        assert history(admin) == ([], [])
        for actor in ("foreman", "outsider"):
            expect_error(Denied, lambda: submit(one, form, actor))
        assert history(admin) == ([], [])
        print("PASS R wrong role and outsider denied without writes")

        rival = dict(form, token=str(uuid4()))
        with one.transaction():
            receipt = act(one, "R", "planner", form, {})
            pending = workers.submit(submit, two, rival)
            wait_for(admin, two, one)
        expect_error(Conflict, pending.result)
        saved = history(admin)
        events, originals = saved
        assert len(events) == 1 and not originals
        assert events[0][:5] == (1, "planner", str(receipt), form["token"], "plan")
        assert submit(two, form) == receipt
        expect_error(Conflict, lambda: submit(two, dict(form, point="فحص الحواف")))
        assert history(admin) == saved
        print("PASS R concurrent distinct keys serialized, stale conflict, exact replay and mismatch", receipt)

        source = assets("R")
        files = {kind: source[kind] for kind in ("sample", "lab", "safety")}
        evidence = dict(lot="R", action="evidence", version="1", token=str(uuid4()))
        # Observe all writes before rollback, and their invisibility from a separate connection.
        with one.transaction(force_rollback=True):
            probe = act(one, "R", "foreman", evidence, files)
            entries, blobs = history(one)
            assert len(entries) == 2 and entries[:1] == events
            assert entries[1][:5] == (2, "foreman", str(probe), evidence["token"], "evidence")
            assert blobs == [(2, kind, name, sha256(payload).hexdigest(), payload)
                             for kind, (name, payload) in sorted(files.items())]
            assert history(admin) == saved
        assert history(admin) == saved
        with one.transaction():
            assert snapshot(one, "R", "foreman")["version"] == 1
        print("PASS R evidence event and three files rolled back together, plan intact")

        with admin.transaction(force_rollback=True):
            assert admin.execute("UPDATE auth_user SET is_active=false WHERE username='planner'").rowcount == 1
            admin.execute("SET LOCAL ROLE quality_web")
            expect_error(Denied, lambda: submit(admin, form))
        assert submit(one, form) == receipt

        with admin.transaction():
            changed = admin.execute("""
                UPDATE quality_access SET enabled=false
                WHERE lot='R' AND actor='planner' AND enabled
            """)
            assert changed.rowcount == 1
            pending = workers.submit(submit, two, form)
            wait_for(one, two, admin)
        expect_error(Denied, pending.result)
        expect_error(Denied, lambda: submit(one, form))
        assert history(admin) == saved
        print("PASS R inactive account denied, withdrawal after observed wait blocks replay; history intact")


if __name__ == "__main__":
    if not __debug__ or not C08_SETUP:
        raise SystemExit("Use the isolated C08-04 observer with assertions enabled")
    verify()
