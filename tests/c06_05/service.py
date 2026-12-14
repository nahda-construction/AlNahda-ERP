from datetime import date
import json
from uuid import uuid4

from django.db import transaction
from apps.accounting import models as m, services

from apps.accounting.reporting import report_at_cutoff
from .report import activity, report, require, rows, seal, source, TYPES, interval


def guard(actor):
    return rows("SELECT cl_guard(%s)",[actor.pk])[0][0]


def fiscal(data):
    events = rows("""SELECT period,receipt,report::text FROM cl_event
                     WHERE period<=12 AND step='close' ORDER BY period""")
    require(len(events)==12,"سنة ناقصة")
    members = []
    for i, receipt, raw in events:
        month = json.loads(raw)
        require(month == report(i,data),"تغير شهر مغلق")
        members += [x for x in month["lines"] if month["start"]<=x["day"]<month["end"]]
    year = report(13,data)
    require(sorted(members,key=seal)==sorted(
        (x for x in year["lines"] if x["day"]>=year["start"]),key=seal),"عضوية السنة")
    return year


def snapshot(i, data):
    return fiscal(data) if i==13 else report(i,data)


def decide(actor, i, duty, body, reason):
    return str(rows("SELECT cl_decide(%s,%s,%s,%s::jsonb,%s)",
                    [actor.pk,i,duty,json.dumps(body),reason])[0][0])


def correction_state():
    return m.ReversalIntent.objects.select_related("journal", "original").first()


@transaction.atomic
def act(actor, form):
    duty = guard(actor)
    op, reason = form["op"], form["reason"].strip()
    require(reason and len(reason)<=180 and duty!="limited","صلاحية أو سبب")
    data = source()
    if op in ("prepare","reverse"):
        require(rows("SELECT 1 FROM cl_event WHERE period=13 AND step='close'"),"السنة مفتوحة")
        original = m.LedgerPosting.objects.get(reversal_of=None)
        require(form["token"]==str(original.pk),"أصل مختلف")
        intent = correction_state()
        if op=="prepare":
            require(duty=="review" and not intent,"سبق الإعداد")
            draft = services.prepare_reversal(actor, original.pk, entry_date=date(2027,1,2),
                reason=reason, voucher_reference="CL-REV-01")
            return str(services.submit(actor,draft.pk,expected_revision=draft.revision).pk)
        require(duty=="close" and intent and intent.original_id==original.pk
                and form["intent"]==str(intent.journal_id) and intent.reason==reason,
                "سند العكس")
        return str(services.approve_and_post(actor,intent.journal_id,
                   expected_revision=intent.journal.revision,request_key=uuid4()).pk)
    require(op==duty,"دور مستقل")
    i = int(form["period"])
    require(i in range(1,14),"الفترة")
    body = snapshot(i,data)
    require(form["token"]==seal(body),"تغير التقرير")
    if duty=="review":
        for key in TYPES:
            item=body["manual"][key]
            require(form[key]==str(item["value"] if item["state"]=="known" else "NA")
                    and form[key+"_ref"]==item["document"]
                    and form[key+"_at"]==item["classified"]
                    and form[key+"_version"]==item["version"],"تصنيف غير مطابق")
    receipt = decide(actor,i,duty,body,reason)
    if duty == "close" and i <= 12:
        [(cut,)] = rows("SELECT cutoff FROM cl_event WHERE receipt=%s",[receipt])
        witness = report_at_cutoff(actor,cut)
        require(witness.matches and witness.posting_count == len(body["supplier"])
                and witness.total_credit*100 == witness.total_debit*100 == body["trial"]["T-510"][2],
                "قطع الأستاذ والمساعد")
    return receipt


@transaction.atomic
def screen(actor, month):
    duty=guard(actor)
    if duty=="limited":
        start,end=interval(month)
        gl,_=activity(source()["company"],end)
        return dict(actor=actor.username,limited=True,project=[
            x for x in gl if x["day"]>=str(start) and x["project"]=="DEMO-A" and x["account"]=="T-510"])
    events=rows("""SELECT period,step,receipt,occurred,cutoff,actor,reason,report::text
                  FROM cl_event ORDER BY occurred""")
    closed={p:json.loads(raw) for p,s,*_,raw in events if s=="close"}
    result=dict(actor=actor.username,duty=duty,events=[e[:-1] for e in events],
                months=range(1,14),period=month)
    if month in closed:
        body=closed[month]
        result["closed"]=True
    else:
        body=snapshot(month,source())
    result.update(body=body,token=seal(body),refs=body["references"])
    if 13 in closed and month in (12,13):
        original=m.LedgerPosting.objects.get(reversal_of=None)
        intent=correction_state()
        jan,aux=activity(body["company"],date(2027,2,1))
        result.update(original=str(original.pk),intent=intent,
                      correction=[x for x in jan if x["reverse"]],balance=sum(x[-1] for x in aux.values()))
    return result
