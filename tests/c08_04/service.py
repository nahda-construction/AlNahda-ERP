"""One synthetic work inspection and correction per lot. No posting or product access."""
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from tests.c08_03 import files as drawings
from .assets import validate


class Denied(Exception):
    pass


class Conflict(Exception):
    pass


# The order is part of this single-work fixture. No implicit quality decisions.
STEPS = {
    "plan": ("planner", "تثبيت خطة الفحص ITP", [
        ("stage", "مرحلة العمل", "text"), ("site", "الموقع", "text"),
        ("point", "نقطة الفحص ومعيارها", "text"), ("stop", "نقطة التوقف الإلزامية", "text")]),
    "evidence": ("foreman", "توثيق الاستلام والمرفقات", [
        ("sample", "صورة العينة", "file"), ("lab", "تقرير المختبر PDF", "file"),
        ("safety", "تقرير السلامة", "file")]),
    "request": ("foreman", "طلب فحص العمل", [("quantity", "الكمية المنفذة م²", "number")]),
    "inspect": ("inspector", "إثبات الفحص", [
        ("accepted", "المقبول م²", "number"), ("rejected", "المرفوض م²", "number"),
        ("note", "محضر الفحص وسبب الرفض", "text")]),
    "nonconform": ("inspector", "فتح عدم مطابقة NCR", [
        ("reason", "وصف المخالفة", "text"), ("remedy", "الإجراء المطلوب", "text"),
        ("due", "أجل التصحيح", "date"), ("estimate", "تقدير التصحيح بالجنيه", "text")]),
    "repair": ("repairer", "توثيق تنفيذ الإصلاح", [("note", "دليل الإصلاح", "text")]),
    "retry": ("foreman", "طلب إعادة الفحص", [("quantity", "المساحة المصححة م²", "number")]),
    "reinspect": ("inspector", "إعادة الفحص", [
        ("accepted", "المقبول من التصحيح م²", "number"), ("note", "محضر إعادة الفحص", "text")]),
    "verify": ("inspector", "التحقق وإغلاق المخالفة", [("note", "دليل التحقق", "text")]),
    "release": ("inspector", "الإفراج عن نقطة التوقف", []),
    "asbuilt": ("planner", "إثبات رسم كما نُفذ", [
        ("revision", "مراجعة الرسم D01", "text"), ("note", "شاهد المطابقة الميدانية الاصطناعي", "text")]),
    "dossier": ("planner", "تجميع ملف التسليم", [("certificate", "الشهادة PDF", "file")]),
    "approve": ("consultant", "تسجيل موافقة الاستشاري المحاكية", [("proof", "مرجع الموافقة المحاكية", "text")]),
    "close": ("manager", "إغلاق التسليم الفني", []),
}


def load(db, lot, actor):
    if db.info.transaction_status.name != "INTRANS":
        raise RuntimeError("A transaction is required")
    row = db.execute("""SELECT external_required,external_due FROM quality_lot
                        WHERE lot=%s FOR UPDATE""", (lot,)).fetchone()
    if not row:
        raise Denied
    accounts = dict(db.execute("""SELECT username,is_active FROM auth_user WHERE username IN
        (SELECT actor FROM quality_access WHERE lot=%s) ORDER BY username FOR SHARE""", (lot,)))
    rights = db.execute("""SELECT actor,enabled FROM quality_access WHERE lot=%s
                           ORDER BY actor FOR SHARE""", (lot,))
    active = {name for name, granted in rights if granted and accounts.get(name)}
    if actor not in active:
        raise Denied
    history = {}
    for v, a, u, receipt, timestamp, data in db.execute("""
        SELECT version,action,actor,receipt,at,data::text FROM quality_event
        WHERE lot=%s ORDER BY version""", (lot,)):
        history[a] = dict(version=v, action=a, label=STEPS[a][1], actor=u, receipt=str(receipt),
                          at=timestamp, data=json.loads(data))
    return *row, active, history


def drawing_pair(db):
    pair = {}
    for kind, raw in db.execute("SELECT kind,content FROM quality_drawing ORDER BY kind"):
        data = bytes(raw)
        pair[kind] = (drawings.filename("B", kind), data, drawings.validate("B", kind, data))
    if set(pair) != {"dwg", "pdf"}:
        raise Conflict
    return pair


def documents(db, lot, events):
    stored = {}
    for kind, name, raw, digest in db.execute("""
        SELECT kind,name,content,sha FROM quality_file WHERE lot=%s ORDER BY kind""", (lot,)):
        data = bytes(raw)
        if validate(lot, kind, name, data) != digest:
            raise Conflict
        stored[kind] = (name, data, digest)
    expected = {"sample", "lab", "safety"} if "evidence" in events else set()
    if "dossier" in events:
        expected.add("certificate")
    if stored.keys() != expected:
        raise Conflict
    if "asbuilt" in events:
        stored.update(drawing_pair(db))
    return stored


def snapshot(db, lot, actor):
    required, due, active, events = load(db, lot, actor)
    route = [a for a in STEPS if required or a != "approve"]
    if list(events) != route[:len(events)]:
        raise Conflict
    following = route[len(events)] if len(events) < len(route) else None
    forms = []
    for action, (role, label, fields) in STEPS.items():
        if role == actor and action not in events and action in (following, "release", "close"):
            forms.append(dict(action=action, label=label, fields=fields, token=str(uuid4())))
    totals = (events.get("reinspect") or events.get("inspect") or events.get("request") or {}).get("data", {})
    files = [dict(kind=k, name=name, sha=h, url=f"/P/{lot}/file/{k}/")
             for k, (name, _, h) in documents(db, lot, events).items()]
    return dict(lot=lot, project="P", actor=actor, version=len(events), active=active,
                forms=forms, following=following, history=list(events.values()), files=files,
                executed=totals.get("منفذة", 0), accepted=totals.get("مقبولة", 0),
                rejected=totals.get("مرفوضة", 0), closed="close" in events,
                hold="مفرج" if "release" in events else "موقوف",
                ncr="مغلقة" if "verify" in events else "مفتوحة" if "nonconform" in events else "—",
                due=due, required=required,
                external=("غير مطلوبة" if not required else
                          "موافقة محاكية" if "approve" in events else "بانتظار الموافقة"))


def record(db, state, form, digests):
    lot, action = state["lot"], form["action"]
    events = {e["action"]: e for e in state["history"]}

    def ref(name):
        return events[name]["receipt"]

    data = {"النطاق": f"P/W2/{lot}", **digests}
    if events:
        data["السابق"] = state["history"][-1]["receipt"]
        data["الخطة"] = ref("plan")
    if action == "plan":
        if "inspector" not in state["active"]:
            raise Denied
        data.update({"المرحلة": form["stage"], "الموقع": form["site"], "الفحص": form["point"],
                     "التوقف": form["stop"], "طالب الفحص": "foreman", "مسؤول الفحص والإفراج": "inspector"})
    elif action == "evidence":
        data.update({"موافقة شراء سابقة": f"PO-{lot}", "محضر استلام سابق": f"GR-{lot}"})
    elif action == "request":
        if form["quantity"] != "100":
            raise ValueError
        data.update({"منفذة": 100, "الموقع": events["plan"]["data"]["الموقع"],
                     "المرحلة": events["plan"]["data"]["المرحلة"]})
    elif action == "inspect":
        if (form["accepted"], form["rejected"]) != ("80", "20"):
            raise ValueError
        data.update({"منفذة": state["executed"], "مقبولة": 80, "مرفوضة": 20, "المحضر": form["note"]})
    elif action == "nonconform":
        if "repairer" not in state["active"]:
            raise Denied
        if (date.fromisoformat(form["due"]) < datetime.now(timezone.utc).date()
                or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", form["estimate"])):
            raise ValueError
        data.update({"رقم المخالفة": f"NCR-{lot}", "السبب": form["reason"], "التصحيح": form["remedy"],
                     "المسؤول": "repairer", "الموعد": form["due"], "المساحة": state["rejected"],
                     "التقدير": format(Decimal(form["estimate"]), ".2f"), "الفحص": ref("inspect")})
    elif action in ("repair", "verify"):
        data.update({"المخالفة": ref("nonconform"), "الدليل": form["note"]})
    elif action == "retry":
        if form["quantity"] != str(state["rejected"]):
            raise ValueError
        data.update({"لإعادة الفحص فقط": state["rejected"], "المخالفة": ref("nonconform")})
    elif action == "reinspect":
        if form["accepted"] != str(state["rejected"]):
            raise ValueError
        data.update({"الفحص": ref("inspect"), "المخالفة": ref("nonconform"), "المحضر": form["note"],
                     "منفذة": state["executed"], "مقبولة": state["accepted"] + state["rejected"],
                     "مرفوضة": 0, "أعيد فحصها": state["rejected"]})
    elif action == "release":
        if state["rejected"] or state["accepted"] != state["executed"] or state["ncr"] != "مغلقة":
            raise Conflict
        data["تحقق الإصلاح"] = ref("verify")
    elif action == "asbuilt":
        if form["revision"] != "B":
            raise ValueError
        data.update({"النسخة": f"AB-{lot}/01", "مرجع الرسم": "P/D01/B", "شاهد مستقل": form["note"],
                     "الفحص": ref("inspect"), "إعادة الفحص": ref("reinspect"),
                     **{k: entry[2] for k, entry in drawing_pair(db).items()}})
    elif action == "dossier":
        data.update({"ملف التسليم": f"DO-{lot}/01", "الفحص": ref("inspect"), "إعادة الفحص": ref("reinspect"),
                     "كما نُفذ": ref("asbuilt"), "الإفراج": ref("release"), "المرفقات": ref("evidence"),
                     **{f["kind"]: f["sha"] for f in state["files"]}, "الموافقة": state["external"]})
        if state["required"]:
            data.update({"الجهة": "الاستشاري المحاكى", "الموعد": str(state["due"])})
    elif action == "approve":
        data.update({"ملف التسليم": ref("dossier"), "الجهة": "الاستشاري المحاكى",
                     "القرار": "موافقة محاكية", "الإثبات": form["proof"], "الموعد": str(state["due"])})
    elif action == "close":
        data.update({"ملف التسليم": ref("dossier"), "الموافقة": ref("approve") if state["required"] else "غير مطلوبة"})
    return data


def act(db, lot, actor, form, files):
    state = snapshot(db, lot, actor)
    action = form["action"]
    if form["lot"] != lot or action not in STEPS or STEPS[action][0] != actor:
        raise Denied
    fields = STEPS[action][2]
    keys = {k for k, _, t in fields if t != "file"}
    if (set(form) != keys | {"lot", "version", "token", "action"}
            or set(files) != {k for k, _, t in fields if t == "file"}
            or any(not v.strip() or len(v) > 500 or "\x00" in v for v in form.values())):
        raise ValueError
    token = UUID(form["token"])
    hashes = {k: validate(lot, k, name, data) for k, (name, data) in files.items()}
    fingerprint = sha256(json.dumps([form, hashes], sort_keys=True).encode()).hexdigest()
    previous = db.execute("""SELECT fingerprint,receipt FROM quality_event
        WHERE lot=%s AND actor=%s AND token=%s""", (lot, actor, token)).fetchone()
    if previous:
        if previous[0] != fingerprint:
            raise Conflict
        return str(previous[1])
    if form["version"] != str(state["version"]) or action != state["following"]:
        raise Conflict
    data = record(db, state, form, hashes)
    receipt = uuid4()
    version = state["version"] + 1
    db.execute("""INSERT INTO quality_event(lot,version,actor,action,receipt,token,fingerprint,data)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
               (lot, version, actor, action, receipt, token, fingerprint, Jsonb(data)))
    for kind, digest in hashes.items():
        name, content = files[kind]
        db.execute("""INSERT INTO quality_file(lot,version,kind,name,content,sha)
                      VALUES (%s,%s,%s,%s,%s,%s)""", (lot, version, kind, name, content, digest))
    return str(receipt)
