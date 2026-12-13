"""One locked register per synthetic project. Append-only records are the source of truth."""
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from .files import validate


class Denied(Exception):
    pass


class Conflict(Exception):
    pass


LABEL = dict(upload="إيداع الرسم", review="مراجعة هندسية", approve="اعتماد فني",
             issue="إصدار", distribute="توزيع على الموقع", shop="إعداد الرسم الورشي",
             method="إعداد طريقة التنفيذ", ask="إرسال الاستفسار", answer="الرد", close="الإغلاق")
DOCUMENT = dict(drawing="D01", shop="SD01", method="MS01", rfi="RFI01")
WORKFLOW = (("review", "reviewer"), ("approve", "approver"), ("issue", "issuer"))
REQUIRED = {"W1": ("shop", "method"), "W2": ()}
METADATA = {"stage", "start", "due", "progress"}


def register(db, project, actor):
    if db.info.transaction_status.name != "INTRANS":
        raise RuntimeError("Register requires a transaction")
    if not db.execute("SELECT code FROM draw_project WHERE code=%s FOR UPDATE",
                      (project,)).fetchone():
        raise Denied
    # Lock all participants in stable order, including recipients and the current actor.
    accounts = db.execute("""
        SELECT username,is_active FROM auth_user
        WHERE username IN (SELECT actor FROM draw_access WHERE project=%s)
        ORDER BY username FOR SHARE""", (project,)).fetchall()
    members = db.execute("""SELECT actor,enabled FROM draw_access
                            WHERE project=%s ORDER BY actor FOR SHARE""", (project,)).fetchall()
    active = {a for a, enabled in members if enabled and dict(accounts).get(a)}
    if actor not in active:
        raise Denied
    rows = db.execute("""SELECT version,rev,doc,action,actor,at,receipt,data::text
                         FROM draw_event WHERE project=%s ORDER BY version""", (project,))
    events = [dict(version=v, rev=r, doc=d, action=a, actor=u, at=t, receipt=str(i),
                   data=json.loads(j)) for v, r, d, a, u, t, i, j in rows]
    return active, events


def snapshot(db, project, actor):
    active, history = register(db, project, actor)
    seen = {(e["rev"], e["doc"], e["action"]) for e in history}
    current = next((r for r in ("B", "A") if (r, "drawing", "issue") in seen), "")
    field = actor == "field"
    delivered = (current, "drawing", "distribute") in seen
    files, forms = [], []
    for rev in ("A", "B"):
        if (rev, "drawing", "upload") not in seen or field and (rev != current or not delivered):
            continue
        status = "ساري" if rev == current else (
            "سابق مسحوب" if (rev, "drawing", "issue") in seen else "غير صادر")
        blobs = db.execute("""SELECT fmt,sha,content FROM draw_file
                              WHERE project=%s AND rev=%s ORDER BY fmt""", (project, rev)).fetchall()
        if len(blobs) != 2:
            raise Conflict
        for fmt, digest, content in blobs:
            if validate(rev, fmt, bytes(content)) != digest:
                raise Conflict
            files.append(dict(rev=rev, fmt=fmt, sha=digest, status=status,
                              url=f"/{project}/file/{rev}/{fmt}/"))

    def offer(role, action, rev, doc):
        if actor == role:
            suffix = "-" + doc if action in ("review", "approve", "issue") else ""
            forms.append(dict(id=action + suffix, action=action, rev=rev, doc=doc,
                              token=str(uuid4()), label=f"{LABEL[action]} {DOCUMENT[doc]} / {rev}"))

    def flow(rev, doc):
        for step, role in WORKFLOW:
            if (rev, doc, step) not in seen:
                offer(role, step, rev, doc)
                break

    if current != "B":
        pending = "B" if current else "A"
        if (pending, "drawing", "upload") not in seen:
            offer("maker", "upload", pending, "drawing")
        else:
            flow(pending, "drawing")
    if current:
        if not delivered and "field" in active:
            offer("issuer", "distribute", current, "drawing")
        for kind in REQUIRED["W1"]:
            if (current, kind, kind) in seen:
                flow(current, kind)
            else:
                offer("maker", kind, current, kind)
        inquiry = next((e["rev"] for e in history if e["action"] == "ask"), None)
        if not inquiry and "reviewer" in active:
            offer("maker", "ask", current, "rfi")
        elif inquiry and (inquiry, "rfi", "answer") not in seen:
            if "maker" in active:
                offer("reviewer", "answer", inquiry, "rfi")
        elif inquiry and (inquiry, "rfi", "close") not in seen:
            offer("maker", "close", inquiry, "rfi")
    gates = {item: all((current, k, "issue") in seen for k in required)
             for item, required in REQUIRED.items()}
    return dict(active=active, project=project, actor=actor, version=len(history), current=current, field=field,
                ready=gates["W1"], optional=not REQUIRED["W2"], history=[] if field else history, forms=forms, files=files)


def detail(form, hashes):
    action, rev = form["action"], form["rev"]
    data = {"المستند": DOCUMENT[form["doc"]], "التخصص": "معماري ARC" if form["doc"] in ("drawing", "rfi") else "تنفيذ ENG",
            "الرسم": "D01/" + rev, "البند": "W1"}
    if action in ("upload", "shop", "method"):
        start, due = (date.fromisoformat(form[k]) for k in ("start", "due"))
        progress = int(form["progress"])
        if start > due or not 0 <= progress <= 100:
            raise ValueError
        data.update({"المرحلة": form["stage"], "المسؤول": "maker", "البداية": str(start),
                     "الموعد": str(due), "الإنجاز": progress})
        if action == "upload":
            data.update(hashes)
        else:
            data["المحتوى"] = form["body"]
    elif action == "ask":
        if date.fromisoformat(form["due"]) < datetime.now(timezone.utc).date():
            raise ValueError
        data.update({"السؤال": form["question"], "المستقبل": "reviewer", "المرسل": "maker",
                     "الموعد": form["due"], "المرفق": rev + ".pdf"})
    elif action == "answer":
        data.update({"الإجابة": form["answer"], "المرفق": rev + ".dwg"})
    elif action == "distribute":
        data["المستلم"] = "field"
    elif action == "issue" and form["doc"] == "drawing" and rev == "B":
        data["سحب التداول"] = "D01/A"
    if form["doc"] == "rfi":
        data["الحالة"] = {"ask": "مرسل", "answer": "تم الرد", "close": "مغلق"}[action]
    return data


def act(db, project, actor, form, files):
    state = snapshot(db, project, actor)
    action, doc, rev = (form[k] for k in ("action", "doc", "rev"))
    extras = {"upload": METADATA, "shop": METADATA | {"body"}, "method": METADATA | {"body"},
              "ask": {"question", "due"}, "answer": {"answer"}}
    if (set(form) != {"action", "doc", "rev", "version", "token"} | extras.get(action, set())
            or any(not v.strip() or len(v) > 1000 or "\x00" in v for v in form.values())
            or set(files) != ({"dwg", "pdf"} if action == "upload" else set())):
        raise ValueError
    token = UUID(form["token"])
    hashes = {fmt: validate(rev, fmt, content, name) for fmt, (name, content) in files.items()}
    fingerprint = sha256(json.dumps([form, hashes], sort_keys=True).encode()).hexdigest()
    previous = db.execute("""SELECT fingerprint,receipt FROM draw_event
                             WHERE project=%s AND actor=%s AND token=%s""",
                          (project, actor, token)).fetchone()
    if previous:
        if previous[0] != fingerprint:
            raise Conflict
        # A receipt is history, not a transferable distribution right. The
        # project, accounts and memberships are still locked by snapshot().
        recipient = {"distribute": "field", "ask": "reviewer", "answer": "maker"}.get(action)
        if recipient and recipient not in state["active"]:
            raise Denied
        if action == "distribute" and rev != state["current"]:
            raise Denied
        return str(previous[1])
    if form["version"] != str(state["version"]):
        raise Conflict
    if not any((action, doc, rev) == (f["action"], f["doc"], f["rev"]) for f in state["forms"]):
        raise Denied
    receipt = uuid4()
    db.execute("""INSERT INTO draw_event
        (project,version,actor,doc,rev,action,token,fingerprint,receipt,data)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
               (project, state["version"] + 1, actor, doc, rev, action, token, fingerprint,
                receipt, Jsonb(detail(form, hashes))))
    for fmt, digest in hashes.items():
        db.execute("INSERT INTO draw_file(project,rev,fmt,sha,content) VALUES (%s,%s,%s,%s,%s)",
                   (project, rev, fmt, digest, files[fmt][1]))
    return str(receipt)
