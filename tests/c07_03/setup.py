"""Independent issuers run only with the disposable cluster owner."""

from pathlib import Path
from psycopg.types.json import Jsonb
from tests.c07_02.setup import prepare, connect, VALUATION_SETUP
from tests.c07_02 import service as claims
from tests.c07_01.domain import digest
from tests.c06_03 import service as ct
from .service import A, B, source


def upstream():
    prepare()
    with connect(True) as db:
        for project, slot, inputs in [
            (A, "multi", dict(I1="4700.00", I2="600.00")),
            (B, "correction", dict(reason="تصحيح القياس المؤيد")),
        ]:
            for actor in ("maker", "checker", "manager", "manager"):
                with db.transaction():
                    form = next(
                        x
                        for x in claims.screen(db, project, actor)["commands"]
                        if x["slot"] == slot
                    )
                    form.pop("label")
                    claims.act(db, project, actor, form | inputs)
                    inputs = {}


def install(db):
    # Only the original settlement tables and trigger, not unrelated upstream grants.
    sql = Path(ct.__file__).with_name("schema.sql").read_text()
    db.execute(sql[sql.index("CREATE TABLE ct_input") : sql.index("DO $$")])
    db.execute(sql[sql.index("GRANT SELECT ON ct_gate") :])
    db.execute(Path(__file__).with_name("schema.sql").read_text())
    db.execute("INSERT INTO ct_period VALUES ('2026-12',true,'2026-12-31',1)")
    db.execute(
        "INSERT INTO window9 SELECT to_char(m,'YYYY-MM'),true,1 FROM generate_series('2026-03-01'::date,'2026-12-01','1 month') m"
    )
    for p in [A, B]:
        root, rows, docs = source(db, p)
        print("Original register/issue", p, root["pin"]["receipt"], root["issue"])
        db.execute("INSERT INTO scope9 VALUES (%s,'manager',true,1)", (p,))
        publish(db, p, root, rows, docs)
    for actor, duty in [
        ("maker", "prepare"),
        ("checker", "review"),
        ("handler", "execute"),
        ("inspector", "match"),
    ]:
        db.execute("INSERT INTO scope9 VALUES (%s,%s,false,1)", (B, actor))
        db.execute(
            "INSERT INTO ct_gate VALUES (%s,%s,'P',%s,ARRAY['bank'],0,'2026-12-31',1)",
            (actor, duty, [root["pin"]["binding"]["owner"]]),
        )
    db.execute("INSERT INTO scope9 VALUES (%s,'recorder',false,1)", (A,))


def publish(db, p, root, rows, docs):
    def sign(ref, title, origin, kind, day="03-31", parent="", **facts):
        line = rows[origin]
        if kind == "performance" and facts.get("control"):
            facts.setdefault("conditional", False)
            facts.update(
                attestation="PERF-" + ref,
                measured=docs[origin]["amount"],
                unit=docs[origin].get("unit"),
                performance_day="2026-" + day,
            )
        if kind == "release":
            facts.update(last_condition="cleared", certificate="REL-1")
        if kind == "advance":
            facts.update(last_condition="cleared")
        if kind in ("advance", "deposit"):
            schedule = dict(
                issuer="contract-office",
                version=1,
                day="2026-03-15",
                pin=root["pin"],
                source=digest(line),
                origin=origin,
                shares={
                    "due-1": ["advance", 0, 20000],
                    "cash-2": ["deposit", 20000, 23000],
                },
            )
            facts.update(schedule=schedule, stamp=digest(schedule))
        if kind == "earn":
            facts.update(performance="service-delivered-8")
        if "link" in facts:
            facts["linked_evidence"] = docs[facts["link"]]
        if kind == "hold" and ref == "correct":
            facts["correction_receipt"] = root["issue"]
        cert = dict(
            root=root,
            ref=ref,
            title=title,
            origin=origin,
            component=line["component"],
            revision=line["revision"],
            rule=line["rule"],
            source=digest([line, docs[origin]]),
            kind=kind,
            day="2026-" + day,
            parent=parent,
            facts=facts,
            version=1,
            signer="control-panel" if kind != "performance" else "performance-office",
        )
        db.execute(
            "INSERT INTO evidence VALUES(%s,%s,%s,%s)",
            (p, ref, Jsonb(cert), digest(cert)),
        )

    if p == A:
        sign(
            "S1",
            "أبو سلطان التجريبي • أداء إدارة على وعاء الشركة",
            "I1",
            "performance",
            service="continuous",
            control=True,
        )
        sign(
            "S2",
            "دفع المالك المباشر • أتعاب الإدارة فقط",
            "I2",
            "performance",
            service="continuous",
            control=True,
            payment="OWNER-PAID",
        )
        sign(
            "S3",
            "وكيل بسند تفويض • إحالة الاسترداد",
            "I3",
            "hold",
            mandate="MANDATE",
            payment=docs["MANDATE"],
        )
        sign(
            "agency",
            "أموال وكالة منفصلة عن المقدم والإيراد",
            "I3",
            "hold",
            trust=50000,
            purpose="agency-only",
            proof="custodian-A",
        )
        sign("no-service", "مطالبة دون شهادة أداء", "I1", "performance")
        return
    sign(
        "unit",
        "وحدة • قياس متحكم فيه ضمن عقد مختلط",
        "MIX-Q",
        "performance",
        service="measured",
        control=True,
        group="GROUP",
        conditional=True,
    )
    sign(
        "release",
        "زوال آخر شرط • بقي مرور الزمن",
        "MIX-Q",
        "release",
        "04-15",
        "unit",
        amount=50000,
        due="2026-05-15",
        forecast="2026-12-23",
    )
    sign(
        "invoice", "فاتورة داخلية مرتبطة بالذمة", "MIX-Q", "invoice", "04-16", "release"
    )
    sign(
        "revision",
        "تصحيح مؤيد لتوقع المتبقي فقط",
        "MIX-Q",
        "forecast",
        "12-22",
        "invoice",
        forecast="2026-12-29",
    )
    sign(
        "management",
        "الوعد الإداري المستقل",
        "PM-ACT",
        "performance",
        service="continuous",
        group="GROUP",
        control=True,
    )
    sign(
        "lump",
        "مقطوعية • مرحلة مقاسة تحت سيطرة المالك",
        "STAGE",
        "performance",
        service="stage",
        control=True,
    )
    sign("schedule", "جدول دفعات فقط", "STAGE", "performance", service="schedule")
    sign(
        "design",
        "تصميم • انتقال التحكم والقبول الجوهري",
        "DESIGN",
        "performance",
        service="delivery",
        control=True,
        accepted=True,
    )
    sign(
        "supervision",
        "إشراف دوري",
        "TIME",
        "performance",
        service="period",
        control=True,
    )
    sign(
        "no-accept",
        "تصميم قبل القبول الجوهري",
        "DESIGN",
        "performance",
        service="delivery",
        control=True,
        accepted=False,
    )
    sign(
        "other",
        "إدارة مستمرة بالعقد الآخر",
        "OTHER-BILL",
        "performance",
        service="continuous",
        control=True,
    )
    sign(
        "S4",
        "دفع المالك عن الشركة • لا إبراء مفترض",
        "OTHER-BILL",
        "hold",
        owner_paid=10000,
        debtor="company",
        discharge="unknown",
        proof="owner-B",
    )
    sign(
        "advance",
        "شريحة مقدم واجب مستقلة",
        "ADV",
        "advance",
        "04-01",
        amount=20000,
        tranche="due-1",
        due="2026-04-15",
        forecast="2026-12-20",
    )
    sign("advance_bill", "فاتورة المقدم الداخلية", "ADV", "invoice", "04-02", "advance")
    sign(
        "earn",
        "خدمة من المقدم بعد القبض",
        "ADV",
        "earn",
        "12-24",
        "advance",
        amount=8000,
        accepted=True,
    )
    sign(
        "deposit",
        "مقدم مستقل بلا ذمة سابقة",
        "ADV",
        "deposit",
        "12-20",
        amount=3000,
        tranche="cash-2",
        proof="signed-receipt-3",
    )
    sign(
        "conditional",
        "جزء مشروط من قياس مستقل",
        "Q2",
        "performance",
        service="measured",
        control=True,
        conditional=True,
        portion=5000,
    )
    sign(
        "direct",
        "حق مستقل غير مشروط",
        "Q0",
        "performance",
        service="measured",
        control=True,
        portion=5000,
    )
    sign("amend", "ملحق موقع • أثر مالي يحتاج معالجة", "OLD", "hold", link="RETRO")
    sign(
        "correct",
        "تصحيح مطالبة منشورة • لا عكس تلقائي",
        "MEASURE",
        "hold",
        link="CORRECT",
    )
    sign("extra", "زيادة تحصيل بلا تخصيص", "ADV", "hold")
    sign("unknown", "شرط غير معلوم", "NEW", "performance")


if __name__ == "__main__" and VALUATION_SETUP and __debug__:
    upstream()
    with connect() as db, db.transaction():
        install(db)
