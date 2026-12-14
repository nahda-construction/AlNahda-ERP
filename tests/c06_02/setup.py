"""Synthetic publisher. No certificates are supplied by the HTTP client."""
import hashlib
import os
from pathlib import Path

import django
from psycopg import sql
from psycopg.types.json import Jsonb

from .settings import VALUATION_SETUP
from tests.c03_03.setup import connect
from .service import seal


def publish(db):
    db.execute("INSERT INTO ce_window VALUES ('2026-11',true,1)")
    funds = {}
    for code, kind, party, amount in [
        ("F1", "custody", "employee1", "5000.00"),
        ("F2", "employee", "employee1", "150.00"),
        ("F3", "supplier", "vendor1", "3000.00"),
        ("F4", "contractor", "builder1", "5000.00"),
        ("F5", "supplier", "vendor2", "500.00"),
    ]:
        cert = dict(company="LAB", currency="EGP", kind=kind, party=party, id=code,
                    decision="MGR-"+code, approved="2026-11-01", delivered="2026-11-02",
                    delivery="HANDOVER-"+code, witness="custodian-office", amount=amount,
                    scope="P1", revision=1)
        funds[code] = cert
        db.execute("INSERT INTO ce_fund VALUES (%s,%s,%s)", (code, Jsonb(cert), seal(cert)))

    def line(origin, title, amount, **shares):
        return dict(origin=origin, part="01", title=title, amount=amount, shares=shares)

    def packet(code, kind, lines, fund=None, *, party=None, tax="NA", prior=None):
        f = funds.get(fund, {})
        party = party or f.get("party", "company")
        for i, row in enumerate(lines, 1):
            row.update(line=str(i), proof=f"{kind}-{code}-{i}", party=party,
                       authorized="evidence-office", day="2026-11-12", version=1)
        data = dict(company="LAB", currency="EGP", policy="CE-LAB-1", day="2026-11-15",
                    cut="2026-11-30", id=code, version=1, kind=kind, party=party,
                    fund=fund, funding=seal(f) if f else None, prior=prior,
                    ownership="company", tax=tax, lines=lines, authorized="controller")
        # Independently bound to the canonical part, never to the transport key.
        for row in lines:
            covered = row["origin"] in ("SERVICE1", "BILL1")
            witness = dict(company="LAB", origin=row["origin"], part=row["part"],
                           amount=row["amount"], currency="EGP", party=party, version=1,
                           fund=fund, approved="2026-11-13", authority="independent-reviewer",
                           shares=row["shares"], nature=kind if fund else "performance",
                           occupied_by=row["origin"] if covered else None)
            db.execute("INSERT INTO ce_origin VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                       (row["origin"],row["part"],Jsonb(witness),seal(witness)))
            row["origin_seal"] = db.execute("SELECT seal FROM ce_origin WHERE origin=%s AND part=%s",
                                            (row["origin"],row["part"])).fetchone()[0]
        attachments = []
        for row in lines:
            body = ("محضر مختبري اصطناعي — ليس فاتورة ضريبية\n" +
                    " | ".join(str(v) for v in (row["proof"], row["origin"], row["part"],
                        row["title"], row["day"], party, row["amount"], "EGP", row["shares"],
                        fund, row["authorized"], row["version"]))).encode()
            row["digest"] = hashlib.sha256(body).hexdigest()
            attachments.append((code,row["line"],body))
        db.execute("INSERT INTO ce_source(id,packet,seal,fund) VALUES (%s,%s,%s,%s)",
                   (code,Jsonb(data),seal(data),fund))
        with db.cursor() as cursor:
            cursor.executemany("INSERT INTO ce_file VALUES (%s,%s,%s)",attachments)

    packet("ADMIN", "admin", [line("ST-1","قرطاسية","650.00",ADMIN="650.00"),
                              line("TEL-2","اتصالات","350.00",ADMIN="350.00")])
    packet("DIRECT", "direct", [line("LIFT","رفع","900.00",P1_W1="900.00"),
                                line("CLEAN","تنظيف","300.00",P1_W2="300.00")])
    packet("SPLIT", "shared", [line("LOG","نقل مشترك","1000.00",P1_W1="600.00",P2_W1="400.00")])
    packet("POOL", "shared", [line("UTIL","خدمات مشتركة","800.00",P1_W2="500.00",POOL="300.00")])
    packet("SPEND", "custody", [line("SITE1","خدمات الموقع","2200.00",P1_W1="2200.00"),
                                line("SITE2","نقل مستقل","1250.75",P1_W2="1250.75")],"F1")
    packet("BACK", "return", [line("RT1","محضر رد العهدة","1549.25")],"F1",prior="SPEND")
    packet("STAFF", "payroll", [line("PAY1","كشف موظف معتمد","100.00")],"F2")
    packet("REST", "return", [line("RT2","محضر رد السلفة","50.00")],"F2",prior="STAFF")
    packet("VENDOR", "invoice", [line("BILL1","فاتورة مورد معتمدة","1200.00")],"F3")
    packet("BUILDER", "statement", [line("SUB1","مستخلص معتمد","2000.00")],"F4")
    # Independent control cases. Different documents can refer to the same part.
    packet("RACE1","invoice",[line("BILL2","تخصيص أول","350.00")],"F5")
    packet("RACE2","invoice",[line("BILL3","تخصيص آخر","300.00")],"F5")
    packet("ALIAS","shared",[line("LIFT","إعادة تصنيف","900.00",P1_W1="900.00")])
    packet("TAX","admin",[line("X","غير محسوم","10.00",ADMIN="10.00")],tax="UNKNOWN")
    packet("WRONG","direct",[line("X1","بند غير تابع","10.00",P2_W1="10.00")])
    packet("OTHER","invoice",[line("X2","طرف مختلف","10.00")],"F3",party="vendor2")
    packet("TYPE","statement",[line("X3","مستند مختلف","10.00")],"F3")
    packet("REUSE","direct",[line("BILL1","فاتورة استُخدمت","1200.00",P1_W2="1200.00")])
    packet("SERVICE","direct",[line("SERVICE1","خدمة مثبتة سابقًا","35.00",P1_W1="35.00")])
    packet("CHECK","direct",[line("R1","فحص الضوابط","45.00",P1_W1="45.00")])


def seed():
    if not VALUATION_SETUP or not __debug__:
        raise RuntimeError("Temporary publisher only")
    django.setup()
    from django.contrib.auth.models import User
    for name in ("maker","checker","manager","second","limited","outsider"):
        User.objects.create_user(name,password=os.environ["VALUATION_PASSWORD"])
    with connect() as db, db.transaction():
        db.execute(sql.SQL("CREATE ROLE valuation_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["VALUATION_WEB_PASSWORD"])))
        db.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db.info.dbname)))
        db.execute(Path(__file__).with_name("schema.sql").read_text())
        for name, duty in [("maker","prepare"),("checker","review"),("manager","approve"),
                           ("second","approve"),("limited","read"),("outsider","read")]:
            scopes = {"limited":["P1"],"outsider":[]}.get(name,["ADMIN","P1","P2","POOL"])
            parties = ["company"] if name=="limited" else ["company","employee1","vendor1","builder1","vendor2"]
            db.execute("INSERT INTO ce_access VALUES (%s,%s,%s,%s,1)",(name,duty,scopes,parties))
        publish(db)


if __name__ == "__main__":
    seed()
