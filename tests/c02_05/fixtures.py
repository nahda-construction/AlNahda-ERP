"""Synthetic receipts in the isolated window, no opening or posting in ERP."""
def seed_register(db):
    for project in ("P", "Q", "T"):
        for month, start, end, closed in (
            ("DEC", "2026-12-01", "2026-12-31", False),
            ("NOV", "2026-11-01", "2026-11-30", True),
        ):
            db.execute("INSERT INTO period VALUES(%s,%s,%s,%s,%s)",
                       (project, month, start, end, closed))
        for owner in ("O1", "O2"):
            members = [("outsider","count")] if project=="Q" else [
                ("counter" if owner=="O1" else "second", "count"), ("manager","approve")]
            for actor,duty in members:
                db.execute("INSERT INTO permission VALUES(%s,%s,%s,%s)",
                           (project,owner,actor,duty))
        for lot in ("BULK","OTHER","SERIAL","EXTRA","UNKNOWN","CLOSED","EQUAL","STALE","RACE","WINDOW","COST"):
            owner = "O2" if lot=="OTHER" else "O1"
            month = "NOV" if lot=="CLOSED" else "DEC"
            day = "2026-11-12" if month=="NOV" else "2026-12-12"
            db.execute("""
                INSERT INTO book(project,lot,owner_id,location,material,unit,holder,method,
                                 cutoff,period_code,revision)
                VALUES(%s,%s,%s,'S1',%s,'EA','حائز المخزن',%s,%s,%s,1)
            """, (project, lot, owner, "M1" if lot in ("BULK","OTHER") else lot,
                  "ID" if lot=="SERIAL" else "MWA", day+" 16:00+02", month))
            lines = [(20,1700,None),(30,3300,None)]
            if lot=="SERIAL":
                lines = [(1,130,"SN-1"),(1,270,"SN-2")]
            elif lot=="UNKNOWN":
                lines = [(50,None,None)]
            for i,(qty,amount,piece) in enumerate(lines):
                db.execute("INSERT INTO origin VALUES(%s,%s,%s,%s,%s,%s,%s)",
                           (project,lot,f"{project}-{lot}-{i+1}",day+f" {10+i}:00+02",
                            qty,amount,piece))
