"""Functional interleavings on a disposable PG18 instance, all writes by c10_web."""
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction


def main():
    from tests.test_c10_01_permissions import require_lab
    require_lab(False)
    from django.contrib.auth import get_user_model
    from apps.access_control.synthetic_c10 import services as lab
    from apps.test_transactions.models import AuditEvent, IdempotencyRecord, TestTransaction, TestTransactionLine

    manager, accountant, worker = [get_user_model().objects.get(username=n)
                                   for n in ("manager", "accountant", "worker")]

    def change(op, actor):
        plan = lab.preview(manager, dict(op=op, person=actor.username, scope="A-01",
                                         reason="اختبار ترتيب الالتزام", minutes="1"))
        lab.apply(manager, plan["token"])

    def draft(actor, task):
        return lab.execute(actor, task, str(uuid4()), "1.00")

    def verify(count):
        for model in (TestTransaction, TestTransactionLine, AuditEvent, IdempotencyRecord):
            assert model.objects.count() == count
        for query in ("SELECT count(*) AS n FROM c10.result",
                      "SELECT count(*) AS n FROM c10.audit WHERE op='create'"):
            assert lab._rows(query)[0]["n"] == count

    def waiting(pool, fn, *args):
        ready, pids = Event(), []

        def run():
            try:
                pids.append(lab._rows("SELECT pg_backend_pid() AS pid")[0]["pid"])
                ready.set()
                return fn(*args)
            finally:
                connection.close()

        job = pool.submit(run)
        assert ready.wait(5)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if job.done():
                raise AssertionError(job.result())
            if lab._rows("SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s)) AS blocked", pids[0])[0]["blocked"]:
                return job
            time.sleep(0.01)
        raise AssertionError("No observed PG lock dependency")

    denied = TestCase().assertRaises
    change("grant", worker)
    change("grant", accountant)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            draft(accountant, "T1")
            rival = waiting(pool, draft, worker, "T1")
        with denied(PermissionDenied):
            rival.result(5)
        verify(1)
        print("PASS two actors, distinct keys, observed PostgreSQL wait, one effect")

        with transaction.atomic():
            draft(worker, "T4")
            revoke = waiting(pool, change, "revoke", worker)
        revoke.result(5)
        with denied(PermissionDenied):
            draft(worker, "T5")
        verify(2)
        print("PASS commit then withdrawal preserves history")

        with transaction.atomic():
            change("revoke", accountant)
            attempt = waiting(pool, draft, accountant, "T5")
        with denied(PermissionDenied):
            attempt.result(5)
        verify(2)
        print("PASS withdrawal first, blocked worker cannot create")

        # Use a short, real database expiry for a synthetic authority only.
        for target, fallback in ((worker, False), (accountant, True)):
            if fallback:
                change("grant", target)
            change("delegate", target)
            with transaction.atomic():
                project = lab._mandate(manager.pk)["project_id"]
                lab._pin(project)
                attempt = waiting(pool, draft, target, "T5")
                lab._rows("""SELECT pg_sleep(greatest(0,extract(epoch FROM ends-clock_timestamp()))+0.05)
                             FROM c10.delegation WHERE recipient=%s AND NOT revoked""", target.pk)
            if fallback:
                assert attempt.result(5)["task"] == "T5"
                verify(3)
            else:
                with denied(PermissionDenied):
                    attempt.result(5)
                verify(2)
            print("PASS expiry while blocked, independent fallback", fallback)

    original = lab._audit

    def fail_after_audit(*args):
        original(*args)
        verify(4)
        raise ValidationError("Synthetic rollback after writing all effects")

    with patch.object(lab, "_audit", fail_after_audit), denied(ValidationError):
        draft(accountant, "T6")
    verify(3)
    draft(accountant, "T6")
    verify(4)
    print("PASS late rollback and successful retry")


if __name__ == "__main__":
    main()
