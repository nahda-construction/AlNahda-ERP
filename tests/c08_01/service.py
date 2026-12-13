"""One journal per project. A signed-in action refers to the exact displayed state."""
import hashlib
import json
from datetime import date

from psycopg.types.json import Jsonb

from .domain import Conflict, schedule


class Denied(Exception):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


KINDS = ("خطر", "مشكلة", "قرار", "تأخير")
FIELDS = {"kind", "node", "owner", "priority", "due", "status", "remedy",
          "reason", "duration", "impact", "parties"}


def load(db, project, actor):
    row = db.execute("""
        SELECT duty FROM access_right r JOIN auth_user u ON u.username=r.actor
        WHERE project=%s AND actor=%s AND u.is_active FOR SHARE OF r,u
    """, (project, actor)).fetchone()
    if not row:
        raise Denied
    edition, src = db.execute(
        "SELECT edition,data FROM source WHERE project=%s FOR UPDATE", (project,)
    ).fetchone()
    # Django configures psycopg to return JSONB as text; the observer decodes it.
    if isinstance(src, str):
        src = json.loads(src)
    if src["project"] != project:
        raise Conflict("مصدر مشروع مختلف")
    log = db.execute("""
        SELECT seq,actor,action,receipt,payload,created FROM journal
        WHERE project=%s ORDER BY seq
    """, (project,)).fetchall()
    history = [dict(seq=n, actor=a, action=k, receipt=r, payload=json.loads(p) if isinstance(p, str) else p,
                    created=t.isoformat()) for n,a,k,r,p,t in log]
    source_id = digest([edition,src])
    return dict(project=project, duty=row[0], source=src, edition=edition,
                source_id=source_id, history=history, kinds=KINDS,
                token=digest([source_id, len(log), actor, row[0]]))


def plans(state):
    submitted = {}
    approved = []
    pending = None
    for event in state["history"]:
        if event["action"] == "submit":
            pending = event
            submitted[event["seq"]] = event
        elif event["action"] == "approve":
            approved.append(submitted[event["payload"]["proposal"]])
            pending = None
    return approved, pending


def snapshot(db, project, actor):
    state = load(db, project, actor)
    approved, pending = plans(state)
    comparison = []
    if approved:
        initial = approved[0]["payload"]["plan"]["rows"]
        current = approved[-1]["payload"]["plan"]["rows"]
        for node in initial:
            actual = state["source"]["actual"].get(node)
            if actual and (actual["project"] != project or actual["item"] != initial[node]["item"]
                           or not actual["approved"] or not actual["origin"] or not actual["version"]):
                raise Conflict("دليل فعلي غير مطابق")
            comparison.append((node, initial[node], current[node], actual))
    state.update(approved=approved, pending=pending, comparison=comparison,
                 last=state["history"][-1]["action"] if state["history"] else "")
    return state


def register(form, plan):
    if set(form) != FIELDS or not all(v.strip() for v in form.values()):
        raise Conflict("بيانات السجل ناقصة")
    if (form["kind"] not in KINDS or form["node"] not in plan["rows"]
            or form["priority"] not in ("عالية", "عادية")
            or form["status"] not in ("مفتوح", "قيد المعالجة", "موثق")
            or int(form["duration"]) < (1 if form["kind"] == "تأخير" else 0)):
        raise Conflict("بيانات السجل غير صالحة")
    date.fromisoformat(form["due"])
    return form


def transition(state, actor, action, form):
    approved, pending = plans(state)
    latest = state["history"][-1] if state["history"] else None
    if action in ("review", "approve"):
        prior = "submit" if action == "review" else "review"
        if not pending or latest["action"] != prior or form:
            raise Conflict("مرحلة غير صالحة")
        if actor in (pending["actor"], latest["actor"]):
            raise Denied
        if pending["payload"]["source_id"] != state["source_id"]:
            raise Conflict("تغير إصدار المصدر")
        return dict(proposal=pending["seq"], version=digest(pending["payload"]))
    if pending:
        raise Conflict("النسخة قيد المراجعة")
    if action == "record":
        if approved and approved[-1]["payload"]["source_id"] != state["source_id"]:
            raise Conflict("تغير مصدر الخطة")
        if not approved:
            raise Conflict("يلزم خط أساس معتمد")
        return dict(proposal=approved[-1]["seq"],
                    record=register(form, approved[-1]["payload"]["plan"]))
    if set(form) != {"hours", "reason", "mode"} or form["mode"] not in ("normal", "cycle"):
        raise ValueError
    src = state["source"]
    edges = list(src["edges"])
    if form["mode"] == "cycle":
        edges.append(["D","A","FS",0])
    hours = int(form["hours"])
    plan = schedule(src, hours, edges)
    reason = form["reason"].strip()
    if not reason:
        raise Conflict("يلزم سبب")
    cause = None
    if approved:
        delays = [e for e in state["history"] if e["action"] == "record"
                  and e["payload"]["proposal"] == approved[-1]["seq"]
                  and e["payload"]["record"]["kind"] == "تأخير"
                  and e["payload"]["record"]["node"] == "B"]
        if not delays:
            raise Conflict("يلزم دليل تأخير ب")
        cause = delays[-1]["seq"]
    return dict(plan=plan, reason=reason, cause=cause, edition=state["edition"],
                source_id=state["source_id"], calendar=src["calendar"])


def act(db, project, actor, data):
    form = data.copy()
    action, token = form.pop("action"), form.pop("token")
    state = load(db, project, actor)
    required = dict(submit="planner", record="planner", review="reviewer", approve="manager")
    if state["duty"] != required.get(action):
        raise Denied
    receipt = digest([project, actor, data])
    if any(e["receipt"] == receipt for e in state["history"]):
        return receipt
    if token != state["token"]:
        raise Conflict("تغيرت النسخة أو المصدر، أعد القراءة")
    payload = transition(state, actor, action, form)
    db.execute("""
        INSERT INTO journal(project,seq,actor,action,receipt,payload)
        VALUES (%s,%s,%s,%s,%s,%s)
    """, (project, len(state["history"])+1, actor, action, receipt, Jsonb(payload)))
    return receipt
