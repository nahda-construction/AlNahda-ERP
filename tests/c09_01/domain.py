"""One commissioned, chronological specimen. Amounts are whole EGP."""

import json
from hashlib import sha256

from tests.c09_02.issue import digest, raw

STEPS = {
    "lead": (
        "SALES",
        "فتح فرصة",
        "2024-12-10",
        {"contact": "قناة التواصل", "need": "متطلبات العميل"},
    ),
    "visit": (
        "SALES",
        "تسجيل المعاينة",
        "2024-12-12",
        {
            "area": "المساحة م²",
            "survey": "المعاينة بالجنيه",
            "drawing": "محضر المقاسات النصي",
        },
    ),
    "services": (
        "SALES",
        "عرض خدمات بديل",
        "2024-12-14",
        {
            "design": "تصميم",
            "supervision": "إشراف",
            "management": "إدارة",
            "terms": "الشروط",
        },
    ),
    "first": (
        "SALES",
        "عرض مختلط • الإصدار الأول",
        "2024-12-15",
        {
            "price": "سعر المتر",
            "stage": "مبلغ الدهان المقطوع",
            "payment": "شروط السداد",
        },
    ),
    "review1": (
        "CHECKER",
        "مراجعة النسخة الأولى",
        "2024-12-16",
        {"note": "ملاحظة المراجع"},
    ),
    "follow": (
        "SALES",
        "تسجيل المتابعة والتفاوض",
        "2024-12-20",
        {
            "note": "نتيجة التفاوض",
            "pricing": "تكلفة التسعير",
            "sketch": "تكلفة التصميم الأولي",
        },
    ),
    "second": (
        "SALES",
        "مراجعة السعر • الإصدار الثاني",
        "2024-12-25",
        {"price": "سعر المتر المعدّل", "payment": "شروط السداد المعدّلة"},
    ),
    "review2": (
        "CHECKER",
        "مراجعة النسخة الثانية",
        "2024-12-30",
        {"note": "سند المراجعة"},
    ),
    "approved": (
        "SALES-MANAGER",
        "اعتماد المدير",
        "2025-01-01",
        {"note": "مرجع القرار"},
    ),
    "sent": (
        "SALES",
        "تسجيل إرسال محاكى",
        "2025-01-02",
        {"note": "مرجع التسليم التجريبي"},
    ),
    "accepted": (
        "CLIENT-REP-A",
        "إثبات قبول الممثل",
        "2025-01-03",
        {"note": "محضر قبول النسخة المعروضة"},
    ),
}
ORDER = list(STEPS)
MONEY = {
    "area",
    "survey",
    "price",
    "stage",
    "design",
    "supervision",
    "management",
    "pricing",
    "sketch",
}


def check(ok):
    if not ok:
        raise ValueError("تحقق من المرحلة والإصدار والسند")


def attachment(ref, content):
    return dict(id=ref, content=content, sha=sha256(content.encode()).hexdigest())


def build(profile, events, action, actor, fields, version):
    check(len(events) < len(ORDER) and ORDER[len(events)] == action)
    role, _, day, names = STEPS[action]
    check(actor == role and set(fields) == set(names))
    for k, v in fields.items():
        check(type(v) is str and v.strip() and len(v) <= 160)
        if k in MONEY:
            check(v.isascii() and v.isdecimal() and len(v) <= 7 and int(v) > 0)
    latest = current(events)
    check(version == latest)
    values = {k: int(v) if k in MONEY else v for k, v in fields.items()}
    by = {e["action"]: e["result"] for e in events}
    owner = profile["owner"]
    res = values.copy()
    if action == "lead":
        res.update(client="CLIENT-A", opportunity="LEAD-A", owner=owner)
    elif action == "visit":
        res.update(document=attachment("VISIT-A", values["drawing"]), unit="م²")
    elif action == "services":
        res.update(
            id="ALT-A/1",
            version=1,
            client="CLIENT-A",
            owner=owner,
            opportunity="LEAD-A",
            currency="EGP",
            total=sum(values[k] for k in ("design", "supervision", "management")),
        )
    elif action in ("first", "second"):
        v = 1 if action == "first" else 2
        ref = f"CLIENT-A/{v}"
        visit = by["visit"]
        check(visit["area"] == 100)
        stage = values["stage"] if v == 1 else by["first"]["quote"]["lines"][1]["price"]
        q = dict(
            id=ref,
            version=v,
            dated=day,
            opportunity=by["lead"]["opportunity"],
            client=by["lead"]["client"],
            owner=owner,
            title="تشطيبات أ",
            scope=by["lead"]["need"],
            excluded="الأعمال الخارجية",
            days=90,
            method="مختلط",
            management_rate=0,
            fee="الإدارة مشمولة بلا أتعاب إضافية",
            payment=values["payment"],
            currency="EGP",
            template=profile["template"],
            attachment=attachment("DOC-" + ref, visit["document"]["content"]),
            lines=[
                dict(
                    id="E1",
                    method="UNIT_PRICE",
                    unit=visit["unit"],
                    quantity=visit["area"],
                    price=values["price"],
                    node="W1",
                ),
                dict(
                    id="E2",
                    method="LUMP_SUM",
                    unit="%",
                    quantity=100,
                    price=stage,
                    node="W2",
                ),
            ],
            total=visit["area"] * values["price"] + stage,
        )
        res = dict(quote=q, seal=digest(q))
    elif action in ("approved", "sent", "accepted"):
        if action == "approved":
            grant = profile["authority"]
            check(grant["manager"] == actor and grant["start"] <= day <= grant["end"])
        if action == "accepted":
            m = profile["mandate"]
            check(
                m["rep"] == actor
                and m["owner"] == owner
                and m["client"] == by["lead"]["client"]
            )
        res = dict(
            event=action,
            by=actor,
            at=day,
            seal=latest,
            evidence=attachment(action + "-" + latest, values["note"]),
        )
    return dict(
        action=action,
        actor=actor,
        day=day,
        fields=fields,
        version=version,
        previous=digest(events[-1]) if events else digest(profile),
        result=res,
    )


def current(events):
    return next(
        (
            e["result"]["seal"]
            for e in reversed(events)
            if e["action"] in ("first", "second")
        ),
        "",
    )


def replay(profile, rows):
    events = []
    for seq, action, actor_id, data, stamp in rows:
        e = json.loads(bytes(data))
        check(
            seq == len(events)
            and action == e["action"]
            and profile["actors"].get(e["actor"]) == actor_id
        )
        check(digest(e) == stamp and raw(e) == bytes(data))
        check(
            e
            == build(
                profile, events, e["action"], e["actor"], e["fields"], e["version"]
            )
        )
        events.append(e)
    return events
