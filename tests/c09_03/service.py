"""One-shot, dated handover example. Caller owns one READ COMMITTED transaction."""
from uuid import uuid4
from psycopg.types.json import Jsonb

from tests.c03_03.service import Denied, decode
from .evidence import (Conflict, check_cut, check_scope, digest, in_warranty,
                       package, read_file, require)

# Closed sample, not universal workflow or warranty periods.
ACTIONS = {
    "stop": ("manager", "إيقاف مؤقت", 14),
    "resume": ("manager", "استئناف", 15),
    "cancel": ("manager", "إلغاء مع حفظ الحقوق", 15),
    "acceptA": ("manager", "محضر استلام أ", 16),
    "note": ("engineer", "تسجيل ملاحظة التشطيب", 17),
    "acceptB": ("manager", "محضر استلام ب", 19),
    "repair": ("repair", "إثبات إصلاح الملاحظة", 20),
    "verify": ("verify", "تحقق مستقل وإغلاق الملاحظة", 21),
    "file": ("engineer", "تجميع الملف النهائي", 22),
    "technical": ("manager", "إغلاق فني", 23),
    "ticket": ("engineer", "بلاغ عيب ضمان أ", 24),
    "job": ("repair", "إصلاح الضمان", 25),
    "clear": ("finance", "تحقق من محضر التسوية", 29),
    "financial": ("manager", "إغلاق مالي", 30),
    "reopen": ("manager", "إعادة فتح المشروع", 31),
}
REASON = {"stop","resume","cancel","reopen"}
DEPENDENCIES = {
    "resume":["stop"], "cancel":["stop"], "acceptA":["resume"], "note":["acceptA"],
    "acceptB":["note"], "repair":["acceptB"], "verify":["repair"],
    "file":["acceptA","acceptB","verify"], "technical":["file"],
    "ticket":["technical"], "job":["ticket"], "clear":["technical","job"],
    "financial":["technical","clear"], "reopen":["technical","financial"],
}


def lock(db,project,actor):
    access = db.execute("""
        SELECT d.role,p.id FROM duty d JOIN auth_user u ON d.actor=u.username
        JOIN projects_project p ON p.id=d.project
        WHERE d.actor=%s AND u.is_active AND p.code=%s FOR SHARE OF d,u
    """,(actor,project)).fetchone()
    if not access or access[0] not in {role for role,_,_ in ACTIONS.values()}:
        raise Denied
    role,pid = access
    row = db.execute("""
        SELECT annex,seal,b_ready,latest FROM dossier WHERE project=%s FOR UPDATE
    """,(pid,)).fetchone()
    if not row:
        raise Denied
    raw,seal,ready,latest = row
    # Fresh READ COMMITTED statement after waiting, with source locks held to commit.
    db.execute("SELECT lock_handover_sources()")
    annex = decode(raw)
    require(digest(annex)==seal,"تغير الملحق")
    binding = annex["binding"]
    require(str(pid)==binding["project"] and db.execute("""
        SELECT 1 FROM projects_project p JOIN projects_party o ON p.owner_party_id=o.id
        JOIN contracts_ownercontract c ON c.project_id=p.id
        JOIN contracts_contractrevision r ON r.contract_id=c.id
        WHERE p.id=%s AND o.id=%s AND c.id=%s AND r.id=%s AND r.revision_no=%s
          AND p.status='ACTIVE' AND o.active AND c.status='ACTIVE' AND r.status='APPROVED'
          AND r.valid_from<='2026-12-14' AND r.approved_by_id IS NOT NULL
    """,(pid,binding["owner"],binding["contract"],binding["revision"],binding["version"])).fetchone(),
            "عقد غير نافذ")
    for scope in annex["scopes"].values():
        require(db.execute("""
            SELECT 1 FROM projects_worknode s JOIN projects_worknode i ON i.parent_id=s.id
            WHERE s.id=%s AND i.id=%s AND s.project_id=%s AND i.project_id=s.project_id
              AND s.node_type='SCOPE' AND i.node_type='ITEM' AND s.status='ACTIVE' AND i.status='ACTIVE'
        """,(scope["scope"],scope["item"],pid)).fetchone(),"نطاق أو بند مختلف")
    return role,annex,ready,latest


def snapshot(db,project,actor):
    role,annex,ready,latest = lock(db,project,actor)
    pid = annex["binding"]["project"]
    events = {}
    for action,who,rid,raw in db.execute("""
        SELECT action,actor,receipt,details FROM milestone WHERE project=%s ORDER BY seq
    """,(pid,)).fetchall():
        events[action] = dict(actor=who,receipt=rid,data=decode(raw),title=ACTIONS[action][1])
    reports = []
    for seq,raw,seal in db.execute("""
        SELECT seq,report,seal FROM certified_cut WHERE seq<=%s ORDER BY seq
    """,(latest,)).fetchall():
        report = decode(raw)
        require(digest(report)==seal and seq==report["seq"]==len(reports)+1)
        check_cut(annex["binding"],report,reports[0] if reports else None)
        reports.append(report)
    require(len(reports)==latest,"قطع غير متاح")
    stamp = digest([actor,role,annex,ready,reports,list(events)])
    return dict(role=role,actor=actor,annex=annex,ready=ready,events=events,latest=latest,
                report=reports[-1],token=stamp,request_key=uuid4().hex)


def transition(db,state,action,reason):
    events,annex = state["events"],state["annex"]
    day = f"2026-12-{ACTIONS[action][2]}"
    require(state["report"]["date"]<=day, "قطع لاحق للقرار")
    require(action not in events and "cancel" not in events and "reopen" not in events,"قرار سابق")
    require((action in REASON)==bool(reason) and len(reason)<=250,"سبب القرار مطلوب")
    if "stop" in events and "resume" not in events:
        require(action in {"resume","cancel"},"المشروع متوقف")
    if action=="cancel":
        require("resume" not in events,"تجاوز مرحلة الإلغاء في العينة")
    if action in {"financial","clear"}:
        require(state["latest"]==2,"رصيد مفتوح 4000.00")
    required = DEPENDENCIES.get(action,[])
    require(all(a in events for a in required),"محاضر أو تحقق أو ملف غير مكتمل")
    links = {a:events[a]["receipt"] for a in required}
    data = dict(day=day,reason=reason,links=links,annex=digest(annex))
    if action in REASON:
        data.update(cut=digest(state["report"]), costs=annex["costs"],rights=annex["rights"],
                    status=state["report"]["categories"])
    if action in ("acceptA","acceptB"):
        label = action[-1]
        require(label=="A" or state["ready"],"دليل ب غير صادر")
        scope = check_scope(annex,label)
        require(scope["start"]==day)
        for kind in ("acceptance","asbuilt","test","warranty"):
            read_file(db,annex,label+"-"+kind)
        if label=="A":
            read_file(db,annex,"quality")
        data.update(minutes="HO-"+label+"/02",scope=scope,accepted=True)
    if action in ("note","repair","verify","ticket","job"):
        origin = events["acceptA"]["data"]["scope"]
        require(origin==check_scope(annex,"A"), "تغير ملحق النطاق")
        scope = origin
        data.update(item=scope["item"],scope=scope["scope"])
        if action=="note":
            read_file(db,annex,"punch")
            data.update(issue="فاصل تشطيب",assignee="crew",due="2026-12-20",photo=annex["files"]["punch"])
        if action=="repair":
            require(state["actor"]==events["note"]["data"]["assignee"])
            read_file(db,annex,"repair")
            data.update(proof=annex["files"]["repair"],repair="ضبط الفاصل")
        if action=="verify":
            require(events["repair"]["actor"]!=state["actor"],"يلزم متحقق مستقل")
            data.update(result="أُغلق بعد فحص الإصلاح")
        if action in ("ticket","job"):
            in_warranty(scope,day)
            data.update(ticket="WR-01",defect="عيب عازل",liable="SUPPLIER-B",minutes=events["acceptA"]["receipt"])
        if action=="job":
            read_file(db,annex,"warranty-job")
            data.update(proof=annex["files"]["warranty-job"],repair="استبدال العازل",
                        cost="1200.00",currency="EGP",recovery="احتمال للمراجعة فقط")
    if action=="file":
        require(state["ready"],"دليل ب غير صادر")
        data["manifest"] = package(db,annex)
    if action in ("technical","financial"):
        require(state["ready"],"سُحب دليل النطاق الثاني")
        for label in ("A","B"):
            require(events["accept"+label]["data"]["scope"]==check_scope(annex,label))
        read_file(db,annex,"quality")
        require(events["file"]["data"]["manifest"]==package(db,annex))
    if action in ("clear","financial"):
        data["cut"] = digest(state["report"])
        if action=="financial":
            require(data["cut"]==events["clear"]["data"]["cut"],"تغير محضر التسوية")
    return data


def act(db,project,actor,form):
    state = snapshot(db,project,actor)
    require(set(form)=={"action","token","request","reason"} and form["request"].strip()
            and form["token"].strip(),"طلب غير مكتمل")
    action = form["action"]
    if action not in ACTIONS or ACTIONS[action][0]!=state["role"]:
        raise Denied
    reason = form["reason"].strip()
    payload = digest([project,actor,action,reason,form["token"]])
    key = actor,form["request"]
    old = db.execute("SELECT payload,receipt FROM dispatch WHERE actor=%s AND request=%s",key).fetchone()
    if old:
        require(old[0]==payload,"تعارض المفتاح")
        return old[1]
    row = db.execute("SELECT receipt FROM milestone WHERE payload=%s",(payload,)).fetchone()
    if row:
        receipt = row[0]
    else:
        require(state["token"]==form["token"],"تغير الدليل أو الحالة")
        data = transition(db,state,action,reason)
        receipt = digest([payload,data])
        db.execute("""
            INSERT INTO milestone(project,seq,action,actor,receipt,payload,details)
            VALUES(%s,%s,%s,%s,%s,%s,%s)
        """,(state["annex"]["binding"]["project"],len(state["events"])+1,action,actor,receipt,payload,Jsonb(data)))
    db.execute("INSERT INTO dispatch VALUES(%s,%s,%s,%s)",(*key,payload,receipt))
    return receipt
