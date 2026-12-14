"""Signed integer piastres. No external control is a posting."""
import hashlib
import json
from collections import Counter
from datetime import date

from django.db import connection

from apps.accounting import models as m


class Hold(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Hold(reason)


def seal(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def rows(sql, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def interval(month):
    return (date(2026, 1 if month == 13 else month, 1),
            date(2026, month+1, 1) if month < 12 else date(2027, 1, 1))


def match(expected, actual, label):
    # Each control key includes scope and reference, never only its total.
    if expected != actual:
        for key in sorted(expected.keys() | actual.keys()):
            if expected.get(key) != actual.get(key):
                raise Hold(f"{label} {key} {expected.get(key)} ≠ {actual.get(key)}")


def calendar(months):
    require(months == [interval(i) for i in range(1,13)] + [(date(2027,1,1),date(2027,2,1))],
            "فجوة أو تداخل في الشهور")


def source():
    calendar(rows("SELECT starts_on,ends_on FROM cl_calendar ORDER BY starts_on"))
    [(data, digest)] = rows("SELECT evidence::text,digest FROM cl_source")
    data = json.loads(data)
    require(seal(data) == digest, "بصمة المصدر")
    return data


def activity(company, end):
    result = []
    control = {}
    lines = m.LedgerLine.objects.filter(
        posting__journal__company_id=company, posting__entry_date__lt=end
    ).select_related("posting__receipt", "posting__revision", "source_line__project",
                     "source_line__vendor", "account").order_by("pk")
    for line in lines:
        p, s = line.posting, line.source_line
        amount = int(line.amount * 100) * (1 if line.side == "DEBIT" else -1)
        require(line.currency == "EGP" and line.account.code in ("T-510", "T-210")
                and s.project.code == "DEMO-A" and s.account_code == line.account.code, "نطاق المصدر")
        result.append(dict(key=str(line.pk), ref=str(p.pk), account=s.account_code,
                           amount=amount, project=s.project.code, center=s.center_code,
                           receipt=str(p.receipt.pk), fingerprint=p.receipt.fingerprint,
                           revision=str(p.revision_id), reverse=str(p.reversal_of_id or ""),
                           document=str(p.revision.document_date), day=str(p.entry_date)))
        if s.account_code == "T-210":
            control[str(line.pk)] = [str(s.vendor_id), str(s.project_id), s.payable_reference,
                                     str(line.account_id), line.currency, -amount]
    aux = {}
    for v in m.SupplierMovement.objects.filter(company_id=company, ledger_line__posting__entry_date__lt=end):
        aux[str(v.ledger_line_id)] = [str(v.supplier_id), str(v.project_id), v.payable_reference,
                                      str(v.account_id), v.currency, int(v.signed_amount * 100)]
    match(control, aux, "المورد")
    return result, aux


def trial(lines, start):
    columns = {k: [0]*6 for k in ("cash", "bank", "capital", "admin", "T-510", "T-210")}
    seen, vouchers = set(), Counter()
    for item in lines:
        require(item["key"] not in seen, "أصل مكرر")
        seen.add(item["key"])
        amount = item["amount"]
        vouchers[item["ref"]] += amount
        values = columns[item["account"]]
        values[(0 if item["day"] < str(start) else 2) + (amount < 0)] += abs(amount)
    require(not any(vouchers.values()), "قيد غير متوازن")
    for v in columns.values():
        opening = v[0]-v[1]
        v[:2] = [max(opening, 0), max(-opening, 0)]
        closing = opening+v[2]-v[3]
        v[4:] = [max(closing, 0), max(-closing, 0)]
    totals = list(map(sum, zip(*columns.values())))
    require(totals[::2] == totals[1::2], "ميزان غير متوازن")
    return columns, totals


TYPES = ["input", "output", "withheld", "recoverable"]
CLASSES = {"customer", "contractor", "staff", "custody", "inventory", "cheque", "revenue", "shared"}


def report(month, data):
    start, end = interval(month)
    require(data["currency"] == "EGP" and data["approval"] and data["opening_batch"]
            and set(data["references"]) == {"prepared", "settlement"}
            and all(len(v) == 64 for v in data["references"].values()), "دليل ناقص")
    require(set(data["inactive"]) == CLASSES and all(
        v["ref"] and v["amount"] == 0 and v["basis"] in ("zero", "na")
        for v in data["inactive"].values()), "أثر غير محسوم")
    for name, item in data["classification"].items():
        require(item["document"] and item["version"] and item["reviewer"] != item["author"]
                and item["reviewer"] and item["author"] and item["classified"] <= item["reviewed"]
                and ((item["state"] == "known" and type(item["value"]) is int and item["value"] >= 0)
                     or (item["state"] == "na" and item["value"] is None)), "تصنيف غير مؤيد "+name)
    require(all(item["reviewed"] < str(end) for item in data["classification"].values()), "تصنيف لاحق")
    require(set(data["classification"]) == set(TYPES), "فئة مفقودة")
    empty = [
        dict(company=data["company"],kind=k,party="none",project=q,owner="N",pool="stock-1",
             ref=k+"-"+q,id=k+q,proof=v["ref"],amount=v["amount"],cut=str(end))
        for k,v in data["inactive"].items() for q in ("DEMO-A","DEMO-B")]
    cleared = controls(empty,"ledger",end)
    match(cleared,controls(data["controls"][str(min(month,12))],"aux",end),"مصدر مساعد")
    gl, aux = activity(data["company"], end)
    independent = [x for x in data["journal"] if x["day"] < str(end)]
    opening=data["opening"]
    prior=[x for x in independent if x["day"] < "2026-01-01"]
    require(opening["reference"] == data["opening_batch"] and opening["approved"]
            and opening["cut"]=="2026-01-01" and len(prior)==len(opening["balances"])
            and all(x["flow"]=="opening" and x["ref"]==opening["reference"]
                    and x["version"]==opening["version"] for x in prior), "اعتماد الافتتاح")
    match(opening["balances"],{x["account"]:x["amount"] for x in prior},"الافتتاح")
    require(len({(x["ref"],x["account"]) for x in independent})==len(independent),"تكرار سند")
    lines = independent + gl
    tb, totals = trial(lines, start)
    balance = {k: v[4]-v[5] for k, v in tb.items()}
    assets = balance["cash"] + balance["bank"]
    liability = -balance["T-210"]
    result = -balance["admin"]-balance["T-510"]
    equity = -balance["capital"]+result
    require(assets == liability+equity, "المركز المالي")
    movement = {k: v[2]-v[3] for k, v in tb.items()}
    cash_open = sum(tb[k][0]-tb[k][1] for k in ("cash","bank"))
    flows = [x for x in independent if x["day"] >= str(start) and x["account"] in ("bank","cash")]
    require(sum(x["amount"] for x in flows if x["flow"]=="internal")==0, "تحويل غير متوازن")
    operating = sum(x["amount"] for x in flows if x["flow"]=="operating")
    require(cash_open + operating == assets, "التدفق النقدي")
    key = str(min(month,12))
    match(dict(cash=balance["cash"], bank=balance["bank"], stock=0,
               service=balance["T-510"], admin=balance["admin"], supplier=liability),
          data["confirmations"][key], "مطابقة")
    centers={f"{project}/{center}":0 for project,center in data["centers"].items()}
    for item in gl:
        if item["account"]=="T-510":
            k=item["project"]+"/"+item["center"]
            require(k in centers,"مركز خاطئ")
            if item["day"]>=str(start):
                centers[k]+=item["amount"]
    require(sum(centers.values())==movement["T-510"],"توزيع المشروع")
    centers.update(admin=movement["admin"],shared=data["inactive"]["shared"]["amount"])
    return dict(references=data["references"],company=data["company"],inactive=cleared,confirmed=data["confirmations"][key],start=str(start), end=str(end), source=seal(data), lines=lines, supplier=aux,
                trial=tb, totals=totals, assets=assets, liabilities=liability, equity=equity,
                income=-movement["admin"]-movement["T-510"], flow=operating, cash_open=cash_open,
                centers=centers, manual=data["classification"])


def controls(lines, side, end):
    """Pre-aggregate independently. Even zero activity needs a witnessed key."""
    result = Counter()
    seen = set()
    for row in lines:
        k = tuple(row[name] for name in ("company","kind","party","project","owner","pool","ref","cut"))
        require(all(k) and row["cut"]==str(end) and row["id"] not in seen
                and row["proof"] and type(row["amount"]) is int, side+" هوية أو قطع")
        seen.add(row["id"])
        result[json.dumps(k)] += row["amount"]
    return dict(result)
