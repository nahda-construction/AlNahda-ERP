"""Evidence checks and pure calculations, with no live period or ledger."""
from copy import deepcopy
from datetime import date

from tests.c03_03.domain import digest, evaluate, money, number, require


def allocated(source, voucher):
    require(voucher and voucher.get("issuer")=="payment-register"
            and voucher.get("approved")=="voucher-controller" and voucher["version"]==1
            and voucher["id"]==source["scope"]+"/PV1" and voucher["status"]=="executed"
            and voucher["currency"]==source["currency"]=="EGP"
            and source["event_day"] < voucher["day"] <= source["through"],
            "سند غير مؤيد أو خارج القطع")
    require(voucher["allocations"]==[dict(decision=source["decision"],scope=source["scope"],
            order=source["order"],amount=voucher["amount"])],"تخصيص غير مطابق")
    paid = number(voucher["amount"],2)
    require(paid>0)
    return paid


def corrected(source, doc, original, previous, paid):
    """Apply only the two attested changes to a private calculation copy."""
    ref = doc["id"]
    measure = doc.get("measurement")
    require(doc["decision"]==source["decision"] and doc["reason"] and doc["tax"]=="na"
            and date.fromisoformat(doc["day"])>date.fromisoformat(source["through"])
            and doc["day"]>=previous["day"] and measure and measure["ref"]==ref+"/SITE"
            and measure["by"]=="engineer" and measure["work"]==source["order"]+"/W1"
            and measure["old"]==previous["qty"], "غياب شهادة التصحيح أو أساسه")
    qty = number(measure["qty"])
    require(qty>0)
    if original:
        copy = deepcopy(original)
        annex = doc.get("annex")
        terms = copy["terms"]
        require(annex and annex["id"]==ref+"/ADV-2" and annex["contract"]==copy["contract"]
                and annex["replaces"]==terms["version"] and annex["ref"]==terms["advance"]["ref"]
                and annex["approved_by"]=="terms-issuer","غياب ملحق استرداد السلفة")
        part = copy["parts"][0]
        require(part["work"]==measure["work"] and part["qty"]==measure["old"])
        require(measure.get("original")==original["certificates"][part["work"]]["ref"])
        part["qty"] = measure["qty"]
        # Calculation projection only. The two signed-off inputs remain separate in details.
        copy["certificates"][part["work"]]["fingerprint"] = digest(part)
        terms["components"][3]["value"] = annex["recover"]
        result = evaluate(copy,1,None)
        require("net" in result, result.get("blocked"))
        net = result["net"]
        gross = result["gross"]
        due = money(net["due"])
        components = dict(net, recover=annex["recover"], discount=terms["components"][0]["value"],
                          fine=terms["components"][2]["value"])
    else:
        require(source["basis"]=="N07-v1" and source["deductions"]=="na" and "annex" not in doc)
        due = money(qty*number(source["price"]))
        gross,components = str(due),{}
    before = money(previous["due"])
    return dict(qty=measure["qty"],day=doc["day"],gross=gross,due=str(due),components=components,
                delta=str(due-before),paid=str(paid),balance=str(max(due-paid,money(0))),
                excess=str(max(paid-due,money(0))),prior_balance=str(before-paid))


def blockers(doc, open_day):
    errors = []
    if not open_day:
        errors.append("فترة مقفلة")
    allowed = dict(payment="retain", invoices="clear", demand="none", publication="none",
                   rights="cleared", coverage="preserve")
    if doc.get("impact_ref")!=doc["id"]+"/IMPACT" or doc.get("effects")!=allowed:
        errors.append("أثر مترابط غير محسوم")
    return errors
