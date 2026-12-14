"""Commission only through the original CPM writer, including its review chain."""

from tests.c08_01.service import act, snapshot
from tests.c08_01.setup import connect, CPM_SETUP


def record(db, actor, action, **values):
    with db.transaction():
        state = snapshot(db, "P", actor)
        return act(db, "P", actor, dict(token=state["token"], action=action, **values))


def commission(revise=False):
    assert CPM_SETUP and __debug__
    with connect(True) as db:
        if revise:
            record(
                db,
                "planner",
                "record",
                kind="تأخير",
                node="B",
                owner="مهندس الموقع",
                priority="عالية",
                due="2026-12-15",
                status="موثق",
                remedy="تعديل نافذة التركيب",
                reason="تأخر النقل وفق محضر B-13",
                duration="2",
                impact="تعطل التركيب",
                parties="المورد والموقع",
            )
        record(
            db,
            "planner",
            "submit",
            hours="5" if revise else "3",
            mode="normal",
            reason="مراجعة بسبب النقل" if revise else "برنامج العينة",
        )
        record(db, "reviewer", "review")
        receipt = record(db, "manager", "approve")
        with db.transaction():
            state = snapshot(db, "P", "manager")
            assert state["history"][-1]["receipt"] == receipt
            return {
                k: state[k]
                for k in ("source", "edition", "source_id", "history", "project")
            }


if __name__ == "__main__":
    print("Original CPM approval", commission()["history"][-1]["receipt"])
