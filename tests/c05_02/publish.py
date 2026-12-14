"""Export sealed, as-of packets from the native writers. No inputs from the browser."""

import json
import os
from pathlib import Path
from uuid import uuid4

import django
from django.conf import settings

if (
    __name__ != "__main__"
    or os.environ["DJANGO_SETTINGS_MODULE"] != "tests.c05_03.settings"
    or not settings.VALUATION_SETUP
):
    raise RuntimeError("disposable publisher only")
django.setup()

from django.contrib.auth.models import User
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.utils.timezone import now
from apps.budgets.reads import budget_page
from apps.budgets.policies import BudgetPermission
from apps.projects.models import WorkNode
from tests.test_s2_01_budget_acceptance import BudgetFixture
from tests.c05_03.service import act, context
from tests.c05_03.source import (
    current,
    expenses,
    history,
    packet,
    query,
    seal,
    serial,
    digest,
)


def capture(reader, project, at):
    live = budget_page(reader, project, at=at)
    original = budget_page(reader, project, live["baseline"]["original"], at=at)

    def version(data):
        v = data["version"]
        assert (
            v["fingerprint"]
            and v["effective_at"] <= at
            and data["total"] == len(data["items"]) == 2
        )
        return dict(
            id=v["id"],
            revision=v["revision"],
            fingerprint=v["fingerprint"],
            effective=v["effective_at"],
            amount=int(data["totals"]["economic_budget_total"] * 100),
            items={
                i["work_node_id"]: [i["id"], int(i["amount"] * 100)]
                for i in data["items"]
            },
        )

    return dict(original=version(original), effective=version(live))


def change(code, maker, manager):
    for actor, phase in [(maker, "prepare"), (manager, "approve")]:
        with transaction.atomic():
            query("SET LOCAL ROLE valuation_web")
            src = packet(actor, code)
            act(
                actor,
                dict(
                    code=code,
                    phase=phase,
                    token=context(src)["token"],
                    key=str(uuid4()),
                    party=src["party"],
                    reason=src["document"],
                ),
            )
            query("RESET ROLE")


def publish():
    b = BudgetFixture()
    b.setup_budget_fixture()
    maker, manager = (User.objects.get(username=u) for u in ("operator", "manager"))
    for user in (maker, manager):
        user.user_permissions.add(b.permission(BudgetPermission.VIEW_APPROVED))
    src = packet(manager, "MOVE")
    order = json.loads(Path(os.environ["VALUATION_DIR"], "order").read_text())
    a, other = [
        WorkNode.objects.get(project=b.project, code="CR-" + label) for label in "AB"
    ]
    assert order["item"] == str(a.pk) == src["destinations"]["CR-A"]
    project = str(b.project.pk)
    assert order["basis"]["project"] == project == src["projects"][0]

    def budget(first):
        b.approve(
            b.submit_and_review(
                b.create_draft(
                    [
                        b.direct_line(first, node=a),
                        b.direct_line("40000.00", node=other),
                    ]
                )
            )
        )

    budget("50000.00")

    def cut():
        assert not transaction.get_connection().in_atomic_block
        at = now()
        return dict(
            cut=at.isoformat(),
            budget=capture(manager, project, at),
            actual=current(src),
        )

    past = cut()
    assert past["actual"]["amount"] == 6000000
    frozen = serial(json.loads(json.dumps(past, cls=DjangoJSONEncoder)))
    query(Path(__file__).with_name("schema.sql").read_text())
    query("INSERT INTO cb_archive VALUES (%s,%s)", [frozen, digest(frozen)])
    change("MOVE", maker, manager)
    moved = cut()
    change("VALUE", maker, manager)
    assert moved["actual"]["balance"] == {"CR-A": 2500000, "CR-B": 3500000, "pool": 0}
    budget("60000.00")
    (row,) = order["basis"]["rows"]
    link = dict(
        project=project,
        supplier=order["basis"]["supplier"],
        currency="EGP",
        authority=order["basis"]["authority"],
        line=row["line"],
        node=str(a.pk),
        record=order["basis"]["record"],
        unit=row["unit"],
        digest=order["basis"]["order_digest"],
    )

    def witness(ref, **values):
        return dict(
            ref=ref, link=link, approved=now().isoformat(), actor=manager.pk, **values
        )

    cancellation = witness("CANCEL-1", qty=50, reason="خفض المتبقي غير المنفذ")
    stock = witness(
        "STOCK-1",
        lots={r["version"]: int(r["accepted"]) for r in row["receipts"]},
        consumed=0,
        basis="remaining accepted lots",
    )
    settlement = witness(
        "CUT-PAY-1", invoice=order["invoice"], receipt=order["receipt"], paid=0
    )
    independent = dict(
        project=project,
        node=str(a.pk),
        currency="EGP",
        material=row["code"],
        unit=row["unit"],
    )
    settlement["link"] = independent
    shared = expenses()
    assert src["owner"] == "OWNER-A" and b.project.code == "DEMO-A"
    mandate = dict(
        company=order["company"],
        project=project,
        owner=str(b.project.owner_party_id),
        alias=src["owner"],
        proof=src["proof"],
        task=order["task"],
        approved=manager.pk,
        reference="SCOPE-A/1",
    )
    for rev, qty, cycle in [(1, 50, "أسبوعي"), (2, 60, "تغيير جوهري"), (3, 60, "شهري")]:
        need = witness(
            "EXTRA-" + str(rev), qty=qty, price=120, evidence="QUOTE-" + str(rev)
        )
        need["link"] = independent
        plan = witness(
            "PLAN-" + str(rev),
            covers=[stock["ref"], row["line"], need["ref"]],
            cycle=cycle,
            revision=rev,
        )
        data = dict(
            **cut(),
            project=project,
            owner=str(b.project.owner_party_id),
            mandate=mandate,
            company="SYN-N",
            currency="EGP",
            source=src,
            corrected=history("VALUE")["approve"],
            move=history("MOVE")["approve"],
            moved=moved,
            order=order,
            cancellations=[cancellation],
            stock=stock,
            need=need,
            plan=plan,
            paid=settlement,
            shared=shared,
            other=str(b.other_project.pk),
            past=digest(frozen),
            maker=maker.pk,
            manager=manager.pk,
        )
        value = json.loads(json.dumps(data, cls=DjangoJSONEncoder))
        query(
            "INSERT INTO cb_basis(rev,body,stamp) VALUES(%s,%s,%s)",
            [rev, serial(value), seal(value)],
        )
    assert bytes(query("SELECT body FROM cb_archive")[0][0]) == frozen
    print(
        "CB02–05 source, MOVE, VALUE, shared, historical and current budgets",
        digest(frozen),
    )


publish()
from .imports import publish_analysis

publish_analysis()
with transaction.atomic():
    # The earlier role commissioned the original evidence. Strip its writer tools before HTTP.
    query("REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM valuation_web")
    query(
        "GRANT EXECUTE ON FUNCTION cb_lock(),cb_record(int,text,int,bytea,uuid,uuid,text) TO valuation_web"
    )
    assert not query("""SELECT proname FROM pg_proc WHERE pronamespace='public'::regnamespace
        AND prosecdef AND has_function_privilege('valuation_web',oid,'execute')
        AND proname NOT IN ('cb_lock','cb_record')""")
