"""Closed set of synthetic signed-off origin records. Never reads production tables."""
from psycopg.types.json import Jsonb


def envelope(project, lot, owner, site):
    prefix = f"{project}-{lot}"
    day = "2026-11-12" if lot == "CLOSED" else "2026-12-12"
    scope = dict(project=project, owner=owner, site=site, material=lot, unit="EA")
    if lot in ("WORK", "OTHER"):
        scope["material"] = "M1"

    def evidence(key, hour, **fields):
        return dict(ref=prefix+"-"+key, scope=scope.copy(), eligible=True, revision=1,
                    at=f"{day}T{hour:02d}:00:00+02:00", **fields)

    def entry(key, hour, qty, value, piece=None):
        return evidence(key, hour, qty=qty, value=value, piece=piece)

    docs = {}

    def add(key, kind, qty, source, *, incident=None, piece=None, credit=None, hour=14):
        docs[key] = evidence(key, hour, kind=kind, qty=qty, source=source["ref"],
                             source_version=source["revision"], incident=prefix+"-"+(incident or key),
                             credit=credit, piece=piece)

    origin = dict(scope=scope, holder="أمين المخزن", docs=docs)
    if lot == "SERIAL":
        origin["stock"] = [entry("OPEN1",8,1,12000,"U1"), entry("OPEN2",8,1,15000,"U2"),
                           entry("ISSUE",9,-1,-15000,"U2")]
        issue = origin["stock"][-1]
        issue["item"] = "W2"
        add("BACK", "restore", 1, issue, piece="U2")
        add("WRONG", "restore", 1, issue, piece="U1")
    elif lot in ("VENDOR", "LATE", "NEG", "EVEN", "FULL"):
        received = entry("RECEIPT",9,10,1300)
        received["supplier"] = "V1"
        origin["stock"] = [entry("OPEN",8,10,900), received]
        invoice = origin["invoice"] = evidence("INV",10, supplier="V1", receipt=received["ref"],
                                               qty=10, value=1300, currency="EGP")
        qty = 10 if lot == "FULL" else 2
        add("SHIP","ship",qty,invoice,hour=12)
        add("OVER","ship",9,invoice)
        add("REST","ship",8,invoice)
        if lot != "LATE":
            value = {"NEG":200, "EVEN":220, "FULL":1300}.get(lot,260)
            add("NOTE","note",qty,docs["SHIP"],credit=value,hour=15)
            docs["NOTE"].update(supplier="V1", invoice=invoice["ref"], currency="EGP")
        if lot=="VENDOR":
            add("NOTE2","note",8,docs["REST"],credit=1040,hour=15)
            docs["NOTE2"].update(supplier="V1", invoice=invoice["ref"], currency="EGP")
    elif lot in ("DAMAGE", "LOSS", "COUNT", "FIRST", "LAST"):
        origin["stock"] = [entry("OPEN",8,20,2200)]
        kind = "damage" if lot=="DAMAGE" else "loss"
        add("REPORT",kind,2,origin["stock"][0],incident="INCIDENT")
        add("COUNT","count",2,origin["stock"][0],incident="INCIDENT")
        docs["COUNT"].update(book=20, observed=18)
        if kind=="damage":
            origin["disposal"] = evidence("DISPOSE",15, incident=docs["REPORT"]["incident"], qty=2)
    else:
        issue = entry("ISSUE",9,-4,-400)
        issue["item"] = "W1"
        origin["stock"] = [entry("OPEN",8,14,1400),issue,entry("SUPPLY",10,10,1200)]
        add("BACK","restore",2,issue)
        add("REST","restore",2,issue)
        add("OVER","restore",3,issue)
        if lot=="AFTER":
            origin["stock"].append(entry("LATER",17,1,110))
        if lot=="INVALID":
            issue["eligible"] = False
    return day, origin


def late_credit(project):
    """Separately issued after the first departure, on the same shipment."""
    _, origin = envelope(project, "LATE", "O1", "S1")
    ship = origin["docs"]["SHIP"]
    return dict(ship, ref=project+"-LATE-NOTE", incident=project+"-LATE-NOTE",
                at="2026-12-12T15:30:00+02:00", kind="note", source=ship["ref"],
                source_version=ship["revision"], credit=260, supplier="V1",
                invoice=origin["invoice"]["ref"], currency="EGP")



def seed_register(db):
    for project in ("P","Q","T"):
        for code, month, end in (("OPEN",12,31),("CLOSED",11,30)):
            db.execute("INSERT INTO period VALUES(%s,%s,%s,%s,%s)",
                       (project,code,f"2026-{month}-01",f"2026-{month}-{end}",month==11))
        for actor,owner,site in (("keeper","O1","S1"),("second","O2","S1"),("remote","O1","S2")):
            if project=="Q":
                actor = "outsider"
            for user,duty in ((actor,"prepare"),("manager","approve")):
                if project=="Q" and user=="manager":
                    continue
                db.execute("INSERT INTO entitlement VALUES(%s,%s,%s,%s,%s)",
                           (project,owner,site,user,duty))
        for lot in ("WORK","SERIAL","VENDOR","LATE","NEG","EVEN","FULL","DAMAGE","LOSS",
                    "OTHER","REMOTE","COUNT","FIRST","LAST","CLOSED","AFTER","INVALID",
                    "STALE","RACE","MISSING","WINDOW","COST","REVOKE","DOUBLE"):
            owner = "O2" if lot=="OTHER" else "O1"
            site = "S2" if lot=="REMOTE" else "S1"
            day, data = envelope(project,lot,owner,site)
            db.execute("INSERT INTO book VALUES(%s,%s,%s,%s,%s,%s,%s,1,%s)",
                       (project,lot,owner,site,data["scope"]["material"],
                        "CLOSED" if lot=="CLOSED" else "OPEN",day+" 16:00+02",Jsonb(data)))
