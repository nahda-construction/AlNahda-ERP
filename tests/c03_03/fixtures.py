"""The issuer of closed synthetic evidence. Independent of the technical writers."""
from psycopg.types.json import Jsonb

from .domain import digest


def packet(project, code, party="SUB"):
    scope = f"{project}/{party}/{code}"
    contract = scope+"/K1"
    order = contract+"/ORDER"
    small = code == "CENT"
    lines = {"A": ["محارة", "م²"], "B": ["وزرة", "م ط"]}
    if small:
        lines = {"U": ["وحدة", "قطعة"]}
    rates = []
    for line, version, start, end, price in (
        [("U","v1",1,31,"0.3333")] if small else [
            ("A","v1",1,14,"100"), ("A","v2",15,31,"120"), ("B","v2",15,31,"120")
        ]
    ):
        rates.append(dict(contract=contract, line=line, version=version, unit=lines[line][1],
                          start=start, end=end, price=price))
    prior = None if small else dict(line="A", unit="م²", quantity="20", exact="2000",
        frozen="2000.00", work=order+"/PREVIOUS", date=5, rate="100", version="v1",
        receipt=scope+"/S0", through=6)
    parts = []
    certificates = {}
    cuts = []
    for index, batch in enumerate(
        [[("U","1",day)] for day in (8,10,12)] if small
        else [[("A","5",12),("A","10",15),("B","15",16)]], 1
    ):
        ids = []
        for line, qty, day in batch:
            work = order+"/W"+str(len(parts)+1)
            ids.append(work)
            part = dict(work=work, line=line, order=order, unit=lines[line][1], qty=qty,
                        measure=work+"/M1", recorded=17+index, verified=18+index,
                        certified=day, approved=True)
            parts.append(part)
            certificates[work] = dict(ref=work+"/SITE", kind="execution", day=day,
                                      measure=part["measure"], fingerprint=digest(part))
        cuts.append(dict(number=index, through=(day if small else 17), decision=order+f"/R{index}",
                         engineer="engineer", approved=True, works=ids, reviewed=19+index))
    stage = None if small else dict(work=order+"/STAGE", contract=contract, amount="700",
        completion=order+"/DONE", day=16, approved=19, by="manager", stage="S1")
    terms = dict(contract=contract, version="NET-1", ref=contract+"/ANNEX",
                 retention=dict(ref=contract+"/H0", cap="500", used="200"),
                 advance=dict(ref=contract+"/ADV", balance="500"), components=[])
    for name, basis, value in [
        ("discount","fixed","100"), ("hold","gross-discount","5"),
        ("fine","fixed","50"), ("recover","advance","300"),
        ("other","fixed","0"), ("tax",None,None)
    ]:
        applies = not small and value is not None
        terms["components"].append(dict(name=name, ref=terms["ref"]+"/"+name,
            status="confirmed" if applies else "na", basis=basis if applies else None,
            value=value if applies else None))
    return dict(scope=scope, contract=contract, order=order, month="2026-12", lines=lines,
                rates=rates, previous=prior, parts=parts, certificates=certificates, cuts=cuts,
                stage=stage, terms=terms, invoiced=[])


def seed_register(db):
    for project in ("P","T","Q"):
        for party,actor,duty in (("SUB","valuer","value"),("SUB","viewer","read"),
                                 ("ELSE","other","value")):
            db.execute("INSERT INTO access_right(project,party,actor,duty) VALUES(%s,%s,%s,%s)",
                       (project,party,"outsider" if project=="Q" and actor=="valuer" else actor,duty))
        for code in ("MAIN","CENT","BASIS","DATE","STAGE","RACE","FAULT","REVOKE","CHANGE","CLOSE"):
            data = packet(project, code)
            if code=="BASIS":
                data["terms"]["components"][1]["basis"] = None
            if code=="DATE":
                data["certificates"].clear()
            if code=="STAGE":
                data["stage"]["by"] = None
            db.execute("INSERT INTO packet(project,code,party,seal,evidence) VALUES(%s,%s,'SUB',%s,%s)",
                       (project,code,digest(data),Jsonb(data)))
