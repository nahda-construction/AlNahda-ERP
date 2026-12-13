from psycopg.types.json import Jsonb


def scenario(project):
    hours = [8, 9, 10, 11, 13, 14, 15, 16] if project == "P" else list(range(8, 13))
    calendar = dict(first="2026-12-13", last="2026-12-24", days=[6, 0, 1, 2, 3],
                    hours=hours, holidays=["2026-12-14"] if project == "P" else [],
                    stops=["2026-12-13 10"] if project == "P" else [])
    items = dict(A="W1", B="W1", C="W2", D="W2")
    links = [
        dict(project=project, item=items[node], activity=node, origin=project+"-"+code,
             kind=kind, version=2, approved=True, available="2026-12-"+available)
        for code, kind, node, available in [
            ("PO7", "أمر شراء", "B", "13 14:00"),
            ("DEL7", "تسليم التوريد", "B", "15 08:00"),
            ("SUB3", "إسناد مقاول", "C", "13 09:00"),
            ("EQ5", "احتياج رافعة واحدة", "D", "15 10:00"),
        ]
    ]
    return dict(project=project, calendar=calendar, items=items,
                required={link["origin"]: link["activity"] for link in links},
                durations=dict(A=4, B=3, C=2, D=2),
                edges=[["A","B","FS",1], ["A","C","SS",2],
                       ["B","D","FS",0], ["C","D","FS",0]], links=links,
                actual=dict(A=dict(project=project, item="W1", origin=project+"-LOG-4",
                                   version=1, approved=True, start="2026-12-13 08:00",
                                   finish="2026-12-13 15:00")))


def seed_register(db):
    for project in ("P", "Q", "T"):
        db.execute("INSERT INTO source(project,edition,data) VALUES(%s,1,%s)",
                   (project, Jsonb(scenario(project))))
        for duty in ("planner", "reviewer", "manager"):
            actor = "outsider" if project == "Q" and duty == "planner" else duty
            db.execute("INSERT INTO access_right(project,actor,duty) VALUES(%s,%s,%s)",
                       (project, actor, duty))
