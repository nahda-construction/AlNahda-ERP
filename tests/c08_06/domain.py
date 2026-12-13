"""Exact sample calculations. No rates, working hours or accounting defaults outside this lab."""
from datetime import datetime
from decimal import Decimal


class Conflict(Exception):
    pass


def require(valid):
    if not valid:
        raise Conflict


def hours(row):
    elapsed = datetime.fromisoformat(row['end']) - datetime.fromisoformat(row['start'])
    require(elapsed.days == 0 and elapsed.seconds > 0 and elapsed.seconds % 3600 == 0)
    return elapsed.seconds // 3600


def overlap(a,b):
    return a['asset']==b['asset'] and a['start']<b['end'] and b['start']<a['end']


def capacity(d):
    plan = d['plan']
    require(plan['signed'] and plan['version'] and plan['id'] and plan['issued'])
    results = []
    for row in plan['needs']:
        require(row['activity'] and row['project'] and row['item'] and plan['issued'] <= row['start'][:10])
        require(row['asset'] in d['machines'] and hours(row)>0 and row['count']>0)
        needed = sum(r['count'] for r in plan['needs'] if overlap(r,row))
        conflicts = [k for k,r in d['logs'].items() if overlap(r,row)]
        machine = d['machines'][row['asset']]
        available = int(not conflicts and machine['start']<=row['start'] and machine['end']>=row['end'])
        results.append(dict(row,needed=needed,available=available,shortage=max(needed-available,0),
                            conflicts=conflicts,competing=needed>row['count']))
    return results


def price(machine, run):
    require(run['attested'] and run['version'] and run['project'] and run['item'])
    require(machine['approved'] and machine['version'] and machine['rate']>0)
    require(machine['start']<=run['start']<run['end']<=machine['end'])
    method = machine['method']
    require(method in ('internal','hour','day','month','fixed'))
    if method=='month':
        require((machine['start'],machine['end'])==('2026-12-01T00:00','2027-01-01T00:00'))
    units = hours(run) if method in ('internal','hour') else 1
    return Decimal(machine['rate'])*units


def reconcile(d):
    """One rent window per rental. Compare source cost, never add it to an inclusive charge."""
    seen = set()
    result = {}
    for key,machine in d['machines'].items():
        uses = {code:r for code,r in d['logs'].items() if r['asset']==key and r['kind']=='run'}
        for r in d['logs'].values():
            if r['asset']==key:
                require(r['attested'] and r['version'] and machine['start']<=r['start']<r['end']<=machine['end'])
        require(uses and (machine['method']=='internal' or len(uses)==1))
        shares = {code:price(machine,row) for code,row in uses.items()}
        base = sum(shares.values())
        extras = actual = depreciation = Decimal(0)
        components = [c for c in d['components'] if c['asset']==key]
        kinds = set()
        for c in components:
            require(c['source'] and c['source'] not in seen and c['kind'] not in kinds)
            seen.add(c['source'])
            kinds.add(c['kind'])
            require(c['amount']>=0 and isinstance(c['included'],bool))
            if c['kind'] in ('repair','maintenance'):
                entry = d['logs'].get(c['source'])
                require(entry and entry['asset']==key and entry['kind']==c['kind'])
            if not c['included']:
                require(len(uses)==1)
                extras += c['amount']
                shares[next(iter(uses))] += c['amount']
            if c['kind']=='depreciation':
                depreciation += c['amount']
            elif machine['method']=='internal' or not c['included']:
                actual += c['amount']
        required_services = {code for code,r in d['logs'].items()
                             if r['asset']==key and r['kind'] in ('maintenance','repair')}
        require(required_services <= {c['source'] for c in components})
        require({'operator','fuel','transport','mobilization'} <= kinds)
        if machine['method']=='internal':
            require({'depreciation','maintenance','repair'} <= kinds)
        else:
            actual += base
        total = sum(shares.values())
        result[key] = dict(base=base,extras=extras,total=total,actual=actual,
                           depreciation=depreciation,variance=total-actual-depreciation,
                           components=components,shares=shares)
    require(len(seen)==len(d['components']))
    return result


def metrics(d,charges):
    plan,survey = d['plan'],d['survey']
    require(plan['signed'] and survey['signed'] and survey['id'] and survey['version']
            and survey['plan_version']==plan['version'] and plan['version'] and plan['id'])
    require(set(plan['items'])==set(survey['items'])=={'A','B'})
    seen = set()
    rows = []
    for code,estimate in plan['items'].items():
        run = d['logs'][code]
        measured = survey['items'][code]
        require(measured['ref'] and measured['ref'] not in seen and measured['accepted'])
        seen.add(measured['ref'])
        require(run['attested'] and run['kind']=='run' and run['version'])
        require(plan['issued'] and survey['issued'])
        require(plan['issued']<=run['start'][:10] and survey['issued']>=run['end'][:10])
        for field in ('project','item','start','end','asset','activity','unit','code'):
            require(measured[field]==estimate[field]==run[field])
        require(code==run['code'] and estimate['hours']==hours(estimate))
        for label,source,qty,time,cost in [('تقديري',plan['id'],estimate['quantity'],estimate['hours'],estimate['budget']),
                                    ('فعلي',measured['ref'],measured['quantity'],hours(run),charges[code])]:
            require(qty>0 and time>0 and cost>0)
            rows.append(dict(code=code,label=label,source=source,quantity=qty,hours=time,cost=str(cost),
                             unit=run['unit'],activity=run['activity'],measure=measured['ref'],
                             productivity=str(Decimal(qty)/time),unit_cost=str(Decimal(cost)/qty)))
    return rows
