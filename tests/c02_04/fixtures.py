"""Separate, sealed training dossiers. No operational stock tables or writes."""
from psycopg.types.json import Jsonb


def dossier(lot):
    def invoice(parts, price=12, approved=True, period='2026-12'):
        return dict(parts={lot + '-' + k: q for k, q in parts.items()}, price=price,
                    approved=approved, period=period, supplier='V1', currency='EGP',
                    day=period + '-13', unit='EA')

    owner = lot.startswith('S')
    documents = {
        'FULL': invoice({'A': 40, 'B': 50}),
        'FIRST': invoice({'A': 40}), 'LAST': invoice({'B': 50}),
        'OTHER': invoice({'B': 50}), 'PRICE': invoice({'A': 40, 'B': 50}, 13),
        'EXCESS': invoice({'A': 41}), 'WRONG': invoice({'X': 40}),
        'CLOSED': invoice({'A': 40}, period='2026-11'),
        'PENDING': invoice({'A': 40}, approved=False),
    }
    return dict(project='P', site='EAST', group=lot + '-G', company='N',
                supplier='V1', version=1, currency='EGP', unit='EA',
                owner='owner' if owner else 'N', controlled=not owner,
                obligor='owner' if lot in ('S2', 'S3') else 'N',
                agent=lot == 'S3', recovery=lot == 'S1', owner_payment=lot == 'S4',
                sources={lot + '-' + part: dict(accepted=q, pending=p, rejected=p,
                         received=q + 2*p, price=12, period='2026-12', day='2026-12-10')
                         for part, q, p in [('A', 40, 5), ('B', 50, 0)]},
                invoices=documents)


def seed_register(db):
    db.execute("""INSERT INTO gate(project,actor,duty) VALUES
        ('P','accountant','prepare'),('P','manager','post'),('P','manager2','post'),
        ('Q','outsider','post')""")
    db.execute("INSERT INTO window_grni(period,opened) VALUES ('2026-11',false),('2026-12',true)")
    for lot in ('L1', 'L2', 'S1', 'S2', 'S3', 'S4', 'S1U', 'RACE', 'WAIT', 'FAIL'):
        db.execute("INSERT INTO sample(lot,evidence) VALUES (%s,%s)", (lot, Jsonb(dossier(lot))))
