"""Scoped, synthetic CREATE_TEST_DRAFT overlay. No grants in Django auth."""
import hashlib
import json
import re
import uuid
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from apps.test_transactions import services as drafts
from apps.test_transactions.models import AuditEvent, IdempotencyRecord


def _rows(sql, *params):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        if cursor.description:
            names = [d.name for d in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]
        return []


def _check(valid):
    if not valid:
        raise PermissionDenied


def _valid(valid):
    if not valid:
        raise ValidationError("راجع بيانات الطلب وحالته الحالية.")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _now():
    return _rows("SELECT clock_timestamp() AS t")[0]["t"]


def _pin(project, task=None):
    _rows("SELECT c10.pin(%s,%s)", project, task)


def _actor(actor):
    _check(actor.is_authenticated and actor.pk and _rows("""
        SELECT 1 FROM auth_user u JOIN auth_user_groups ug ON ug.user_id=u.id
        JOIN auth_group g ON g.id=ug.group_id
        WHERE u.id=%s AND u.is_active AND g.name='ERP_EMPLOYEE'""", actor.pk))
    return actor.pk


def _versions(state, issuer, recipient):
    return _digest([state["admins"].get(issuer), state["users"].get(issuer),
                    state["users"].get(recipient)])


def _state(project):
    users = _rows("""
        SELECT u.id, u.username, u.xmin::text AS account_version, ug.id AS employee_version,
               op.xmin::text AS op_version, op.id AS membership, m.id AS manager,
               m.xmin::text AS manager_version
        FROM auth_user u JOIN auth_user_groups ug ON ug.user_id=u.id
        JOIN auth_group g ON g.id=ug.group_id AND g.name='ERP_EMPLOYEE'
        JOIN access_control_projectaccess op ON op.user_id=u.id AND op.active AND op.role='OPERATOR'
        LEFT JOIN access_control_projectaccess m ON m.user_id=u.id AND m.active
          AND m.role='MANAGER' AND m.project_id=op.project_id
        WHERE u.is_active AND op.project_id=%s ORDER BY u.id""", project)
    return dict(
        users={u["id"]: u for u in users},
        admins={m["actor"]: m for m in _rows("""
            SELECT *,xmin::text AS version FROM c10.mandate WHERE project_id=%s""", project)},
        grants=_rows("SELECT * FROM c10.grant_source WHERE NOT revoked AND project_id=%s ORDER BY id", project),
        members=_rows("""SELECT m.* FROM c10.membership m JOIN c10.team t ON t.code=m.team
            JOIN c10.site s ON s.code=t.site WHERE NOT m.revoked AND s.project_id=%s ORDER BY m.id""", project),
        delegates=_rows("""SELECT d.* FROM c10.delegation d JOIN c10.site s ON s.code=d.site
            WHERE NOT d.revoked AND s.project_id=%s ORDER BY d.id""", project),
    )


def _sources(state, person, site, now):
    if person not in state["users"]:
        return []
    members = {m["team"]: m["id"] for m in state["members"] if m["recipient"] == person}
    sources = []
    for g in state["grants"]:
        if g["site"] not in (None, site):
            continue
        if g["recipient"] == person:
            sources.append(f"مباشر {g['site'] or 'المشروع'} #{g['id']}")
        elif g["team"] in members:
            sources.append(f"مجموعة {g['team']} #{g['id']}/{members[g['team']]}")
    for d in state["delegates"]:
        if (d["site"] == site and d["recipient"] == person and d["starts"] <= now < d["ends"]
                and d["versions"] == _versions(state, d["issuer"], person)
                and any(g["id"] == d["backing"] and g["recipient"] == d["issuer"]
                        and g["site"] in (site, None) for g in state["grants"])):
            issuer = state["users"][d["issuer"]]["username"]
            sources.append(f"تفويض #{d['id']} من {issuer} بسند #{d['backing']} "
                           f"{d['starts'].isoformat()} – {d['ends'].isoformat()}")
    return sources


def _mandate(uid):
    rows = _rows("""
        SELECT m.*,p.code AS project FROM c10.mandate m
        JOIN projects_project p ON p.id=m.project_id AND p.status='ACTIVE'
        JOIN access_control_projectaccess a ON a.user_id=m.actor AND a.project_id=p.id AND a.active
          AND a.role=CASE WHEN m.kind='manager' THEN 'MANAGER' ELSE 'OPERATOR' END
        WHERE m.actor=%s""", uid)
    if not rows:
        return None
    m = rows[0]
    m["sites"] = [r["code"] for r in _rows("""
        SELECT code FROM c10.site WHERE active AND project_id=%s AND (%s::text IS NULL OR code=%s)
        ORDER BY code""", m["project_id"], m["site"], m["site"])]
    m["teams"] = {t["code"]: t["site"] for t in _rows(
        "SELECT * FROM c10.team WHERE site=ANY(%s) ORDER BY code", m["sites"])}
    return m


def _audit(actor, site, op, reason, before, after):
    _rows("""INSERT INTO c10.audit(actor,site,op,reason,prior,subsequent)
             VALUES (%s,%s,%s,%s,%s::jsonb,%s::jsonb)""", actor, site, op, reason,
          json.dumps(before, default=str), json.dumps(after, default=str))


def _globals(person):
    return [r["code"] for r in _rows("""
        SELECT DISTINCT p.codename AS code FROM auth_permission p
        JOIN django_content_type c ON c.id=p.content_type_id
        WHERE c.app_label='access_control' AND c.model='projectaccess'
          AND p.codename IN ('acc_view','acc_prepare','acc_review','acc_post','acc_company','perm_matrix_manage')
          AND (EXISTS (SELECT FROM auth_user_user_permissions u WHERE u.permission_id=p.id AND u.user_id=%s)
            OR EXISTS (SELECT FROM auth_group_permissions gp JOIN auth_user_groups u ON u.group_id=gp.group_id
                       WHERE gp.permission_id=p.id AND u.user_id=%s)) ORDER BY code""", person, person)]


@transaction.atomic
def dashboard(actor):
    uid = _actor(actor)
    projects = _rows("""SELECT DISTINCT s.project_id FROM c10.site s
        JOIN access_control_projectaccess a ON a.project_id=s.project_id
        WHERE a.user_id=%s AND a.active ORDER BY s.project_id""", uid)
    for project in projects:
        _pin(project["project_id"])
    _actor(actor)
    m = _mandate(uid)
    manager = bool(m and m["kind"] == "manager")
    tasks = _rows("""
        SELECT t.code,t.site,p.code AS project,p.id,r.actor,r.request,r.qty
        FROM c10.task t JOIN c10.site s ON s.code=t.site AND s.active
        JOIN projects_project p ON s.project_id=p.id AND p.status='ACTIVE'
        JOIN projects_worknode n ON t.node_id=n.id AND n.project_id=p.id AND n.status='ACTIVE'
        LEFT JOIN c10.result r ON r.task=t.code ORDER BY t.code""")
    states = {p["project_id"]: _state(p["project_id"]) for p in projects}
    page = dict(admin=bool(m), manager=manager, people=[], sites=[], projects=[], teams=[],
                team_sites={}, rows=[], tasks=[], history=[])
    now = _now()
    for t in tasks:
        if (t["id"] in states and t["actor"] in (None, uid)
                and _sources(states[t["id"]], uid, t["site"], now)):
            page["tasks"].append(dict(code=t["code"], site=t["site"], project=t["project"],
                                      done=t["actor"] is not None, key=t["request"], qty=t["qty"]))
    if not m or not m["sites"] or m["project_id"] not in states:
        return page
    state = states[m["project_id"]]
    page.update(sites=m["sites"], projects=[m["project"]], teams=list(m["teams"]), team_sites=m["teams"])
    for person, user in state["users"].items():
        if person != uid:
            page["people"].append(user["username"])
        for site in m["sites"]:
            sources = _sources(state, person, site, now)
            groups = [a["team"] for a in state["members"] if a["recipient"] == person
                      and m["teams"].get(a["team"]) == site]
            page["rows"].append(dict(
                person=user["username"], project=m["project"], site=site, team=groups,
                action="إعداد مسودة", sources=[_visible(source, manager) for source in sources], effective=bool(sources),
                global_rights=_globals(person) if manager else [],
                tasks=[t["code"] + (" · محفوظة" if t["actor"] else " · مفتوحة")
                       for t in tasks if t["site"] == site]))
    if m:
        for event in _rows("""SELECT a.at,u.username,a.op,a.reason,a.subsequent->>'summary' AS summary
            FROM c10.audit a JOIN auth_user u ON u.id=a.actor
            WHERE a.subsequent->>'project'=%s AND (%s OR (a.actor=%s AND a.site=%s))
            ORDER BY a.id DESC""", m["project"], manager, uid, m["site"]):
            page["history"].append(f"{event['at']} · {event['username']} · {event['summary']} · {event['reason']}")
    return page


def _visible(text, manager):
    # Keep version IDs in audit and stale checks only for a limited administrator.
    return text if manager else re.sub(r" ?#(?:[0-9]+|[+])(?:/[0-9+]+)?", "", text)


def _impact(state, sites, now):
    return {f"{u['username']} · {site}": _sources(state, who, site, now)
            for who, u in state["users"].items() for site in sites}


def _plan(actor, data, save=False, expected=None):
    uid = _actor(actor)
    m = _mandate(uid)
    _check(m)
    project = m["project_id"]
    _pin(project)
    _check(_actor(actor) == uid and _mandate(uid) == m)
    state = _state(project)
    now = _now()
    op = data.get("op")
    reason = data.get("reason", "").strip()
    _valid(0 < len(reason) <= 500)
    _check(op in ("grant", "revoke", "join", "leave", "enable", "disable", "delegate", "cancel"))
    _check(m["kind"] == "manager" or op in ("grant", "revoke"))
    group_op = op in ("join", "leave", "enable", "disable")
    team = data.get("team") if group_op else None
    site = data.get("scope")
    if group_op:
        _check(team in m["teams"] and site in ("", None, m["teams"][team]))
        site = m["teams"][team]
    if site == m["project"]:
        _check(m["kind"] == "manager" and op in ("grant", "revoke"))
        site = None
    else:
        _check(site in m["sites"])
    sites = [site] if site else m["sites"]
    _check(sites)
    person = None
    if op not in ("enable", "disable"):
        person = next((k for k, u in state["users"].items() if u["username"] == data.get("person")), None)
        _check(person and person != uid)
    before = _impact(state, sites, now)
    # Bind even inactive dependencies. Changes that leave the effective bit
    # unchanged still invalidate the confirmation.
    digest = _digest([m, state, before, _rows(
        "SELECT id FROM c10.audit WHERE subsequent->>'project'=%s ORDER BY id", m["project"])])
    if save:
        _valid(expected == digest)
    future = deepcopy(state)
    detail = ""
    if op in ("join", "leave"):
        table, key = "membership", "members"
        attrs = dict(team=team, recipient=person)
    elif op in ("grant", "revoke", "enable", "disable"):
        table, key = "grant_source", "grants"
        attrs = dict(recipient=person, team=team, project_id=project, site=site)
        if team:
            members = {r["recipient"] for r in state["members"] if r["team"] == team}
            _check(uid not in members and members <= state["users"].keys())
    else:
        table, key = "delegation", "delegates"
        attrs = dict(site=site, recipient=person)
    matched = [r for r in future[key] if all(r[k] == v for k, v in attrs.items())]
    adding = op in ("grant", "enable", "join", "delegate")
    if adding:
        if op == "delegate":
            matched = [r for r in matched if r["ends"] > now]
            backing = next((g for g in state["grants"] if g["recipient"] == uid
                            and g["site"] in (site, None)), None)
            _check(uid in state["users"] and state["users"][uid]["manager"] and backing)
            minutes = data.get("minutes", "")
            _valid(minutes.isascii() and minutes.isdigit() and len(minutes) <= 4 and int(minutes) > 0)
            attrs.update(issuer=uid, backing=backing["id"], versions=_versions(state, uid, person),
                         starts=now, ends=now + timedelta(minutes=int(minutes)))
            detail = f" · سند #{backing['id']} · من الحفظ لمدة {minutes} دقيقة"
        elif key == "grants":
            attrs["issuer"] = uid
        _valid(not matched)
        new = dict(id="+", **attrs)
        future[key].append(new)
    else:
        if op == "cancel":
            matched = [r for r in matched if r["ends"] > now]
        _valid(len(matched) == 1)
        new = matched[0]
        future[key].remove(new)
    after = _impact(future, sites, now)
    # Even an indirect change to the administrator's own delegated access is forbidden.
    if uid in state["users"]:
        for s in sites:
            _check(_sources(state, uid, s, now) == _sources(future, uid, s, now))
    changes = []
    for label in before:
        if before[label] != after[label]:
            changes.append(label + " · " + ("، ".join(before[label]) or "بلا حق")
                           + " ← " + ("، ".join(after[label]) or "بلا حق"))
    label = {"grant": "منح مباشر", "revoke": "سحب مباشر", "join": "ضم إلى المجموعة",
             "leave": "إزالة من المجموعة", "enable": "منح المجموعة", "disable": "سحب المجموعة",
             "delegate": "تفويض", "cancel": "إلغاء تفويض"}[op]
    summary = " · ".join(filter(None, [label, state["users"][person]["username"] if person else None,
                                        team, site or m["project"]])) + detail
    if save:
        # SQL identifiers below are fixed by the operation branches, never submitted fields.
        if adding:
            fields = ",".join(attrs)
            placeholders = ",".join(["%s"] * len(attrs))
            stored = _rows(f"INSERT INTO c10.{table} ({fields}) VALUES ({placeholders}) RETURNING *",
                           *attrs.values())[0]
            new.update(stored)
        else:
            changed = _rows(f"UPDATE c10.{table} SET revoked=true WHERE id=%s AND NOT revoked RETURNING *",
                            new["id"])
            _valid(len(changed) == 1)
            stored = changed[0]
        final = _impact(future, sites, now)
        _audit(uid, site, op, reason, {"rights": before, "digest": digest, "record": None if adding else new},
               {"rights": final, "project": m["project"], "summary": summary, "record": stored,
                "action": "CREATE_TEST_DRAFT", "mandate": state["admins"][uid]})
        _valid(_impact(future, sites, _now()) == final and _impact(state, sites, _now()) == before)
        return summary
    return dict(summary=summary, changes=[_visible(c, m["kind"] == "manager") for c in changes] or ["لا يتغير الحق الفعلي حاليًا"],
                warning="" if site else "يشمل المنح على مستوى المشروع جميع المواقع الحالية والمستقبلية",
                token=signing.dumps([uid, data, digest], salt="c10.plan"))


@transaction.atomic
def preview(actor, data):
    return _plan(actor, data)


@transaction.atomic
def apply(actor, token):
    try:
        uid, data, digest = signing.loads(token, salt="c10.plan", max_age=900)
    except signing.BadSignature as exc:
        raise ValidationError("أعد المعاينة") from exc
    _check(uid == _actor(actor))
    return _plan(actor, data, True, digest)


def _current(project, uid, site):
    state = _state(project)
    sources = _sources(state, uid, site, _now())
    _check(sources)
    return sources


@transaction.atomic
def execute(actor, task, key, qty):
    uid = _actor(actor)
    tasks = _rows("""SELECT t.node_id,s.code AS site,s.project_id,p.code AS project
        FROM c10.task t JOIN c10.site s ON s.code=t.site JOIN projects_project p ON p.id=s.project_id
        WHERE t.code=%s""", task)
    _check(tasks)
    item = tasks[0]
    site, project = item["site"], item["project_id"]
    _pin(project, task)
    _check(_rows("""SELECT 1 FROM c10.task t JOIN c10.site s ON s.code=t.site
        JOIN projects_project p ON p.id=s.project_id JOIN projects_worknode n ON n.id=t.node_id
        WHERE t.code=%s AND s.code=%s AND s.active AND s.project_id=%s AND t.node_id=%s
        AND n.project_id=p.id AND n.status='ACTIVE' AND p.status='ACTIVE'""",
                 task, site, project, item["node_id"]))
    _current(project, uid, site)
    try:
        _valid(len(str(qty)) <= 32)
        key = uuid.UUID(str(key))
        amount = Decimal(qty)
        _valid(amount.is_finite() and 0 < amount < 10**10 and amount.as_tuple().exponent >= -4)
    except (ValueError, InvalidOperation, TypeError) as exc:
        raise ValidationError("مدخل غير صالح") from exc
    existing = _rows("SELECT * FROM c10.result WHERE task=%s OR (actor=%s AND request=%s)", task, uid, key)
    if existing:
        _check(all(r["actor"] == uid for r in existing))
        _valid(len(existing) == 1 and existing[0]["task"] == task and existing[0]["request"] == key
               and existing[0]["qty"] == amount)
    else:
        _valid(not IdempotencyRecord.objects.filter(actor_id=uid, project_id=project, key=key).exists())
    try:
        record = drafts.create_json_draft_once(
            actor=actor, project_id=project, key=key, title=f"مسودة {task} · {site}",
            lines=[dict(work_node=item["node_id"], description="كمية اختبارية", qty=str(amount), unit_price="0")])
    except drafts.IdempotencyConflict as exc:
        raise ValidationError("تعارض إعادة") from exc
    draft = record.test_transaction
    if existing:
        _valid(existing[0]["draft"] == draft.pk)
    else:
        _rows("INSERT INTO c10.result(task,draft,actor,request,qty) VALUES (%s,%s,%s,%s,%s)",
              task, draft.pk, uid, key, amount)
        event = AuditEvent.objects.get(test_transaction=draft, actor_id=uid, event_type="CREATED")
        sources = _current(project, uid, site)
        _audit(uid, site, "create", "إعداد مسودة اختبارية", {"task": task, "status": "open"},
               {**item, "task": task, "status": "draft", "summary": f"إعداد {task} · {site}",
                "sources": sources, "draft": draft.pk, "event": event.pk, "receipt": record.pk})
    _current(project, uid, site)
    return dict(reference=draft.document_no, site=site, task=task, qty=str(amount), price="0", replay=bool(existing))
