"""Closed cases, non-overlapping inventories, fixed contract and acceptance evidence."""
from psycopg.types.json import Jsonb

CASES = ('COST', 'FIXED', 'FREE', 'UNKNOWN', 'SERIAL', 'DELTA', 'NO_DEED',
         'NO_RIGHT', 'NO_TERM', 'NO_APPROVAL', 'NO_FREE', 'RACE', 'FAIL', 'WAIT')


def dossier(lot):
    serial = lot == 'SERIAL'
    free = lot in ('FREE', 'NO_FREE')
    price = 1000 if lot == 'DELTA' else 100
    basis = {'COST': 'cost', 'SERIAL': 'cost', 'FREE': 'certificate',
             'UNKNOWN': None}.get(lot, 'agreed')
    return dict(
        ref='TRANSFER-'+lot, version=1, material='ITEM-'+lot, custodian='النهضة',
        origin='PURCHASE-'+lot, company_approval=None if lot == 'NO_APPROVAL' else 'AHMED-'+lot,
        deed=None if lot == 'NO_DEED' else 'TITLE-'+lot,
        contract='CONTRACT-'+lot, conditions=lot != 'NO_TERM',
        free_allowed=lot == 'FREE', basis=basis, certificate='VALUE-'+lot if basis else None,
        certified_cost=95 if lot == 'FREE' else None,
        agreed=0 if free else (1250 if lot == 'DELTA' else 125),
        source=dict(owner='A', project='PA', site='EAST', title=True),
        target=dict(owner='B', project='PB', site='WEST', title=lot != 'NO_RIGHT'),
        method='specific' if serial else 'average',
        pool=[] if serial else [[5, price-10], [5, price+10]],
        opening=[] if serial else [120,120],
        units={f'{lot}-{i:02}': cost for i, cost in
               enumerate([80,120,90,110,75,125,60,140,85,115], 1)} if serial else {},
        correction=500 if lot == 'DELTA' else None,
    )


def seed_register(db):
    db.execute("""INSERT INTO mandate(actor,scope,duty) VALUES
        ('sender','PA','sender'), ('receiver','PB','receiver'), ('receiver2','PB','receiver'),
        ('controller','PA+PB','review'), ('outsider','PC','receiver')""")
    for lot in CASES:
        db.execute("INSERT INTO transfer(lot,dossier) VALUES (%s,%s)", (lot, Jsonb(dossier(lot))))
