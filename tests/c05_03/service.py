"""Private lab command boundary. No cost writer other than #29."""
import json
from uuid import UUID, uuid4

from django.db import transaction
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from apps.access_control.policies import Action
from apps.costing import models as m, services as cost
from .source import (allowed, check, current, digest, environment, expenses, history,
                     packet, query, seal, serial)


def archive(src):
    [(body,stamp)]=query("SELECT report,stamp FROM cr_archive WHERE code=%s",[src["code"]])
    check(digest(bytes(body))==stamp and json.loads(bytes(body))["source"]==src)
    return bytes(body)


def content(src,base):
    code=src["code"]
    if code=="COMPANY":
        return "ANALYSIS",src["target"]
    if code=="BILL":
        return "INVOICE",src["invoice"]
    if code=="VALUE":
        return "CORRECT",dict(part_id=src["proof"],quantity=src["quantity"],
                              correction_evidence_reference=src["document"])
    return "ALLOCATE",dict(part_id=src["proof"],distribution_reference=src["document"],
        amount=cost._unit_decimal(base["amount"],2),
        weights={src["destinations"][k]:str(w) for k,w in zip(("CR-A","CR-B"),src["weights"],strict=True)})


def preview(src,base):
    kind,body=content(src,base)
    old=base["balance"]
    new=old.copy()
    if kind=="ANALYSIS":
        new=body
    elif kind=="ALLOCATE":
        parts=cost.calculations.allocate_cents(base["amount"],{k:int(w) for k,w in body["weights"].items()})
        new={k:parts[v] for k,v in src["destinations"].items()}|{"pool":0}
    elif kind=="CORRECT":
        proof=m.CostEffect.objects.get(pk=src["proof"])
        units=cost.calculations.quantity_to_units
        cents=cost.calculations.correction_value_cents(base["amount"],units(body["quantity"]),units(str(proof.quantity)))
        deltas=cost.calculations.correction_vector_cents(old,cents)
        new={k:v-deltas[k] for k,v in old.items()}
    else:
        new["pool"]=cost.calculations.amount_to_cents(body["net"])
    delta={k:new.get(k,0)-old.get(k,0) for k in sorted(old.keys()|new.keys())}
    if kind in ("ALLOCATE","ANALYSIS"):
        check(sum(delta.values())==0)
    return dict(before=old,after=new,changes=delta,value=sum(delta.values()),net=sum(new.values()))


def context(src):
    code=src["code"]
    prior=history(code)
    original=json.loads(archive(src))["snapshot"]
    if "approve" in prior:
        return dict(phase="done",report=prior["approve"],prior=prior,original=original)
    if code=="VALUE" and "approve" not in history("MOVE"):
        return dict(phase="waiting",original=original)
    base=current(src)
    if code=="VALUE":
        expected=history("MOVE")["approve"]["effect"]
    elif code=="COMPANY":
        expected=src["receipt"]
    else:
        expected=src["basis"]
    check(base["basis"]==expected)
    phase="prepare" if not prior else "permit" if code=="CLOSED" and "permit" not in prior else "approve"
    report=preview(src,base)
    state=dict(origin=src,base=base,windows=environment(src),report=report)
    if prior:
        check(prior["prepare"]["state"]==state)
    return dict(phase=phase,report=report,prior=prior,state=state,original=original,
                token=seal([state,prior,phase]))


def action(src,phase):
    return {"prepare":Action.COST_PREPARE,"permit":Action.COST_PERIOD,
            "approve":Action(src["permission"])}[phase]


@transaction.atomic
def act(actor,form):
    query("SELECT cr_lock()")
    code,phase=form["code"],form["phase"]
    src=packet(actor,code)
    if not allowed(actor,src["projects"],action(src,phase)):
        raise PermissionDenied
    check(form["party"]==src["party"] and 0<len(form["reason"].strip())<=160)
    key=UUID(form["key"])
    signature=seal([actor.pk,form])
    seen=query("SELECT signature,receipt FROM cr_history WHERE request_key=%s",[key])
    if seen:
        check(seen[0][0]==signature)
        return str(seen[0][1])
    scope=None
    if code!="COMPANY":
        scope=m.CostEffect.objects.get(pk=src["proof"]).scope
        cost._lock_scope(actor,scope,action(src,phase))
    query("SELECT cr_windows(%s::uuid,%s::uuid[])",[scope.pk if scope else None,sorted(src["projects"])])
    ctx=context(src)
    check(ctx["phase"]==phase and ctx["token"]==form["token"])
    state=ctx["state"]
    windows=[w for w in state["windows"] if w[2]<"2026-12-01" and w[3]>"2026-11-01"]
    check(sorted(w[0] for w in windows)==sorted(src["projects"])
          and all(w[2:4]==["2026-11-01","2026-12-01"] and not w[4] and not w[5] for w in windows),
          "النافذة مغلقة")
    prior=ctx["prior"]
    record=ctx["report"]|dict(origin=src,state=state,phase=phase,actor=actor.pk,
        reason=form["reason"],at=timezone.now().isoformat(),receipt=str(uuid4()),
        previous=[x["receipt"] for x in prior.values()])
    if code!="COMPANY":
        project=scope.project_id
        if phase=="prepare":
            kind,body=content(src,state["base"])
            draft=cost.save_draft(actor,project,scope.pk,kind=kind,content=body)
            draft=cost.submit(actor,project,draft.pk,expected_revision=draft.revision)
        else:
            review=prior["prepare"]
            draft=cost.get_request(actor,project,review["draft"])
            check(draft.revision==review["version"] and draft.status=="SUBMITTED"
                  and draft.payload==review["payload"] and draft.payload["basis_effect"]==state["base"]["basis"])
            if phase=="permit":
                cost.authorize_alternate_period(actor,project,draft.pk,expected_revision=draft.revision,
                                               period_id=src["window"],reason=form["reason"])
            else:
                cost.decide(actor,project,draft.pk,expected_revision=draft.revision,
                            request_key=key,reason=form["reason"])
                effect=m.CostEffect.objects.filter(request=draft).first()
                check(effect and str(effect.window_id)==src["window"] and
                      effect.performance_date.isoformat()==src["date"],"تعليق الأثر")
                after=current(src)
                check(after["balance"]==record["after"] and int(effect.amount*100)==record["value"])
                receipt=m.CostReceipt.objects.get(actor=actor,key=key,request=draft)
                record.update(effect=str(effect.pk),receipt=str(receipt.pk),approved=effect.approved_at.isoformat())
        record.update(draft=str(draft.pk),version=draft.revision,payload=draft.payload)
    query("SELECT cr_record(%s,%s,%s,%s,%s,%s,%s)",
          [code,phase,actor.pk,record["receipt"],key,signature,serial(record)])
    return record["receipt"]


@transaction.atomic
def screen(actor):
    query("SELECT cr_lock()")
    items=[]
    shared=None
    for (code,) in query("SELECT code FROM cr_source ORDER BY code"):
        try:
            src=packet(actor,code)
        except PermissionDenied:
            continue
        ctx=context(src)
        phase=ctx["phase"]
        if code=="COMPANY":
            shared=expenses()
        if phase not in ("done","waiting") and allowed(actor,src["projects"],action(src,phase)):
            ctx["key"]=uuid4().hex
        items.append(ctx|dict(src=src))
    if not items:
        raise PermissionDenied
    return dict(items=items,shared=shared,actor=actor.username)
