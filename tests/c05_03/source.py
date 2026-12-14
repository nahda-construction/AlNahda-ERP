"""All monetary vectors are signed piastres, built from the original effects."""
import hashlib
import json

from django.core.exceptions import PermissionDenied
from django.db import connection
from apps.access_control.policies import Action, projects_for
from apps.costing import models as m, services as cost
from tests.c06_02.service import seal


class Hold(ValueError):
    pass


def check(condition, message="تغير المصدر أو الإصدار"):
    if not condition:
        raise Hold(message)


def query(sql, values=()):
    with connection.cursor() as cur:
        cur.execute(sql,values)
        return cur.fetchall() if cur.description else []


def serial(body):
    return json.dumps(body,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def allowed(actor,projects,action=Action.COST_VIEW):
    return all(projects_for(actor,action).filter(pk=p,status="ACTIVE").exists() for p in projects)


def packet(actor,code,*,historical=False):
    result=query("SELECT packet::text,seal,active FROM cr_source WHERE code=%s",[code])
    if not result:
        raise PermissionDenied
    raw,expected,active=result[0]
    data=json.loads(raw)
    if not allowed(actor,data["projects"]):
        raise PermissionDenied
    check((active or historical) and seal(data)==expected and data["code"]==code)
    return data


def environment(src):
    windows=[]
    for project in src["projects"]:
        periods=list(m.AnalysisWindow.objects.filter(project_id=project).order_by("starts_on"))
        for w in periods:
            cut=m.ReportSnapshot.objects.filter(window=w).first()
            windows.append([str(project),str(w.pk),str(w.starts_on),str(w.ends_on),w.closed,
                            str(cut.pk) if cut else ""])
    return windows


def current(src):
    if src["code"]=="COMPANY":
        return dict(balance=src["before"],basis=src["receipt"],amount=sum(src["before"].values()))
    if src["code"]=="FEE":
        right=src.get("right")
        check(right and seal(right)==src.get("right_seal") and right["origin"]==src["proof"]
              and right["owner"]==src["owner"] and right["project"]==src["projects"][0]
              and right["receipt"]==src["receipt"] and right["review"]=="no-contract-change"
              and right["reimbursable"]+right["fee"]==right["entitlement"], "مراجعة الحق مطلوبة")
    proof=m.CostEffect.objects.select_related("scope","request").get(pk=src["proof"])
    check(str(proof.scope.project_id)==src["projects"][0] and proof.request.kind=="PROOF"
          and proof.scope.agreement_evidence==src["agreement"] and str(proof.performance_date)==src["date"])
    effects=list(m.CostEffect.objects.filter(scope=proof.scope).order_by("sequence"))
    check(all(e.pk==proof.pk or e.proof_id==proof.pk for e in effects))
    if "cut" in src:
        snap=m.ReportSnapshot.objects.get(pk=src["cut"],window=proof.window)
        check(sorted(str(x.effect_id) for x in snap.memberships.all())==src["members"]
              and str(proof.pk) in src["members"] and src["basis"] in src["members"])
    balances=cost._balances(effects)
    labels={str(x.pk):[x.code,x.name] for x in cost.eligible_work_nodes(proof.scope.project_id)
            if str(x.pk) in src["destinations"].values()}
    check(len(labels)==2 and all(labels.get(v,[None])[0]==k for k,v in src["destinations"].items()))
    vector={("pool" if k==cost.UNALLOCATED else labels[k][0]):v for k,v in balances.items()}
    amount=sum(int(e.amount*100) for e in effects)
    check(sum(vector.values())==amount and min(vector.values())>=0)
    return dict(balance=vector,basis=str(effects[-1].pk),amount=amount,labels=labels,
                sequence=effects[-1].sequence,members=[str(e.pk) for e in effects],
                document=proof.request.payload,scope=str(proof.scope_id))


def history(code):
    items={}
    for phase,body,stamp in query("SELECT step,report,digest FROM cr_history WHERE code=%s",[code]):
        check(digest(bytes(body))==stamp)
        items[phase]=json.loads(bytes(body))
    return items


def expenses():
    records=query("""SELECT e.source,e.origin,e.amount,s.destination,s.amount,a.receipt,
            p.packet::text,p.seal FROM ce_effect e JOIN ce_share s USING(source,line)
            JOIN ce_event a ON a.source=e.source AND a.phase='approve'
            JOIN ce_source p ON p.id=e.source AND p.eligible
            WHERE e.source IN ('SPLIT','POOL') ORDER BY e.source,s.destination""")
    results={}
    for code,origin,amount,dest,value,receipt,raw,stamp in records:
        data=json.loads(raw)
        check(seal(data)==stamp and data["party"]=="company" and data["lines"][0]["origin"]==origin)
        row=results.setdefault(code,dict(origin=origin,receipt=receipt,amount=int(amount*100),shares={}))
        row["shares"][dest]=int(value*100)
    check(set(results)=={"SPLIT","POOL"} and all(sum(x["shares"].values())==x["amount"] for x in results.values()))
    return results
