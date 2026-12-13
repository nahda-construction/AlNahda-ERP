"""Comparison and evidence only. Sources have no web write privileges."""

from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import PurePath
import re

from django.db import connection, transaction
from psycopg.types.json import Jsonb

from tests.c11_formats import load

from .fixtures import HEADERS, INSTRUMENTS, MOVEMENTS, OWNER, PROJECT, WINDOW, artifacts, commissioned_files


class Denied(Exception):
    pass


class Conflict(Exception):
    pass


def seed(conn):
    conn.execute("INSERT INTO c604_access(actor) VALUES ('reviewer'), ('reviewer2')")
    for code, kind in (("SYN-BANK", "BANK"), ("SYN-CASH", "CASH")):
        conn.execute("""INSERT INTO c604_account VALUES
                     (%s,%s,%s,%s,'EGP','2026-11-01','2026-12-01')""",
                     [code, kind, OWNER, PROJECT])
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO c604_movement VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", MOVEMENTS)
        cur.executemany("""INSERT INTO c604_instrument
                          VALUES (%s,%s,'SYN-BANK',%s,%s,%s,%s,%s)""", INSTRUMENTS)
        samples = artifacts()
        cur.executemany("INSERT INTO c604_manifest VALUES (%s,%s,%s,%s,%s)", (
            (sha256(samples[name]).hexdigest(), batch, version, fmt,
             "SYN-CASH" if batch in ("cash", "probe") else "SYN-BANK")
            for name, (batch, version, fmt, _) in commissioned_files().items()
        ))


def _authorize(cur, actor):
    # All evidence shares one commissioned scope. Check permission after waiting
    # and hold serialization through commit, including source retrieval.
    cur.execute("SELECT pg_advisory_xact_lock(60404)")
    cur.execute("SELECT enabled FROM c604_access WHERE actor=%s", [actor])
    if cur.fetchone() != (True,):
        raise Denied


def _read_file(fmt, data, account):
    code, owner, project, currency, first, end = account
    try:
        rows = load(fmt, HEADERS, data)
        loc = {}
        for number, row in enumerate(rows, start=2):
            key = row["row"]
            day = date.fromisoformat(row["day"])
            if (key in loc or not re.fullmatch(r"[A-Z0-9-]{1,40}", key)
                    or (row["account"], row["owner"], row["project"], row["currency"])
                    != (code, owner, project, currency)
                    or row["window"] != first.strftime("%Y-%m")
                    or row["day"] != day.isoformat() or not first <= day < end
                    or row["direction"] not in ("IN", "OUT")
                    or not re.fullmatch(r"(?:0|[1-9][0-9]{0,11})\.[0-9]{2}", row["amount"])
                    or Decimal(row["amount"]) <= 0 or not row["description"] or not row["move"]):
                raise ValueError
            loc[key] = f"C11-02!{number}" if fmt == "xlsx" else str(number)
        if not rows:
            raise ValueError
    except ValueError as exc:
        raise Conflict("ملف أو نطاق غير صالح") from exc
    rows.sort(key=lambda row: row["row"])
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return rows, loc, sha256(payload.encode()).hexdigest()


def _outcome(cur, row, reserved):
    result = dict(row, movement=None, booked=None, variance=None, status="UNMATCHED")
    cur.execute("""SELECT id,account,period_code,day,direction,amount FROM c604_movement
                   WHERE reference=%s ORDER BY id""", [row["move"]])
    records = cur.fetchall()
    if len(records) != 1:
        result["reason"] = "مرجع غير فريد" if records else "لا حركة مسجلة بهذا المرجع"
        return result
    movement, account, window, day, direction, booked = records[0]
    if (account, window, day.isoformat(), direction) != (
        row["account"], row["window"], row["day"], row["direction"]
    ):
        result["reason"] = "الحساب أو النافذة أو التاريخ أو الاتجاه مختلف"
        return result
    result.update(movement=movement, booked=str(booked),
                  variance=str(Decimal(row["amount"]) - booked))
    if Decimal(result["variance"]):
        result.update(status="DIFFERENCE", reason="فرق مبلغ موثق؛ تسوية مؤجلة")
        return result
    cur.execute("SELECT FROM c604_match WHERE movement=%s", [movement])
    if cur.fetchone() is not None or movement in reserved:
        result.update(status="ALREADY_MATCHED", reason="الحركة مرتبطة بدليل آخر")
    else:
        result.update(status="MATCHED", reason="تطابق المرجع والحساب والتاريخ والمبلغ")
    return result


@transaction.atomic
def ingest(actor, name, data, reason):
    with connection.cursor() as cur:
        _authorize(cur, actor)
        digest = sha256(data).hexdigest()
        cur.execute("""SELECT m.batch,m.version,m.format,a.code,a.owner,a.project,a.currency,
                              a.first_day,a.end_day
                       FROM c604_manifest m JOIN c604_account a ON a.code=m.account
                       WHERE m.digest=%s""", [digest])
        commissioned = cur.fetchone()
        if commissioned is None:
            raise Conflict("الأصل غير مصرح به في المختبر")
        batch, version, fmt, *account = commissioned
        rows, locations, fingerprint = _read_file(fmt, data, account)
        cur.execute("SELECT fingerprint FROM c604_revision WHERE batch=%s AND version=%s",
                    [batch, version])
        existing = cur.fetchone()
        if existing:
            if existing != (fingerprint,):
                raise Conflict("نفس الإصدار بمحتوى مختلف")
        else:
            cur.execute("SELECT max(version) FROM c604_revision WHERE batch=%s", [batch])
            previous = cur.fetchone()[0]
            if (previous or 0) + 1 != version:
                raise Conflict("يلزم الإصدار السابق")
            if previous:
                if not reason.strip():
                    raise Conflict("سبب التصحيح مطلوب")
                cur.execute("DELETE FROM c604_match WHERE batch=%s", [batch])
            results = []
            links = {}
            for row in rows:
                result = _outcome(cur, row, links)
                results.append(result)
                if result["status"] == "MATCHED":
                    links[result["movement"]] = row["row"]
            cur.execute("""INSERT INTO c604_revision(batch,version,fingerprint,reason,actor,results)
                           VALUES (%s,%s,%s,%s,%s,%s)""",
                        [batch, version, fingerprint, reason.strip() if previous else "", actor, Jsonb(results)])
            for movement, row in links.items():
                cur.execute("INSERT INTO c604_match VALUES (%s,%s,%s,%s)", [movement, batch, version, row])
            # A correction cannot invalidate a recorded bank-backed check outcome.
            cur.execute("""SELECT FROM c604_event e
                           WHERE e.movement IS NOT NULL AND NOT EXISTS
                           (SELECT FROM c604_match m WHERE m.movement=e.movement)""")
            if cur.fetchone() is not None:
                raise Conflict("التصحيح يزيل دليل شيك مثبّت")
        safe_name = re.sub(r"[^\w. -]", "_", PurePath(name).name)[:120].strip(". ")
        cur.execute("""INSERT INTO c604_archive VALUES (%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (digest) DO NOTHING""",
                    [digest, batch, version, safe_name or f"{batch}.{fmt}", data, Jsonb(locations)])


def _steps(instrument):
    code, direction, account, amount, first, due, outcome, outcome_day = instrument
    return (
        ("ISSUED" if direction == "OUT" else "RECEIVED", first, f"SYN-INSTRUMENT-{code}"),
        ("DUE", due, f"SYN-INSTRUMENT-{code}"),
        (outcome, outcome_day, f"SYN-BANK-NOTICE-{code}"),
    )


def _clearing_match(cur, instrument):
    code, direction, account, amount, _, _, _, day = instrument
    cur.execute("""SELECT r.id,m.batch,m.version,m.row_id,v.fingerprint
                   FROM c604_movement r JOIN c604_match m ON m.movement=r.id
                   JOIN c604_revision v USING(batch,version)
                   WHERE r.instrument=%s AND r.direction=%s AND r.account=%s
                     AND r.amount=%s AND r.day=%s AND r.period_code=%s AND m.batch='bank'""",
                [code, direction, account, amount, day, WINDOW])
    records = cur.fetchall()
    if len(records) != 1:
        return None
    movement, batch, version, row, fingerprint = records[0]
    token = sha256(json.dumps(records[0], separators=(",", ":")).encode()).hexdigest()
    return dict(movement=movement, batch=batch, version=version, row=row, fingerprint=fingerprint, token=token)


@transaction.atomic
def check_step(actor, code, expected_state, expected_proof):
    with connection.cursor() as cur:
        _authorize(cur, actor)
        cur.execute("SELECT * FROM c604_instrument WHERE code=%s", [code])
        instrument = cur.fetchone()
        if instrument is None:
            raise Conflict("معرّف الشيك غير معتمد في المختبر")
        cur.execute("SELECT position,state FROM c604_event WHERE code=%s ORDER BY position DESC LIMIT 1", [code])
        position, current = cur.fetchone() or (0, "NEW")
        if current != expected_state or position == 3:
            raise Conflict("تغيرت حالة الشيك")
        state, day, source = _steps(instrument)[position]
        movement = batch = evidence_version = evidence_row = None
        if state == "CLEARED":
            proof = _clearing_match(cur, instrument)
            if proof is None:
                raise Conflict("يلزم كشف بنك مطابق لحركة مستقلة")
            if expected_proof != proof["token"]:
                raise Conflict("تغير إصدار الدليل البنكي؛ أعد عرض الشيك")
            movement, batch = proof["movement"], proof["batch"]
            evidence_version, evidence_row = proof["version"], proof["row"]
        cur.execute("""INSERT INTO c604_event(code,position,state,day,source,movement,batch,evidence_version,evidence_row,actor)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    [code, position + 1, state, day, source, movement, batch, evidence_version, evidence_row, actor])


@transaction.atomic
def overview(actor):
    with connection.cursor() as cur:
        _authorize(cur, actor)
        cur.execute("""SELECT batch,version,reason,fingerprint,created,actor,results,
                            version=max(version) OVER (PARTITION BY batch)
                     FROM c604_revision ORDER BY batch,version DESC""")
        revisions = []
        for batch, version, reason, fingerprint, created, recorder, results, active in cur.fetchall():
            cur.execute("""SELECT name,digest,locations FROM c604_archive WHERE batch=%s AND version=%s
                           ORDER BY name""", [batch, version])
            revisions.append(dict(batch=batch, version=version, reason=reason, fingerprint=fingerprint,
                                  created=created, actor=recorder, results=json.loads(results), active=active,
                                  archives=[dict(name=name, digest=digest, locations=json.loads(locations).items())
                                            for name, digest, locations in cur.fetchall()]))
        cur.execute("SELECT * FROM c604_instrument ORDER BY code")
        checks = []
        for instrument in cur.fetchall():
            code, direction, account, amount, _, due, *_ = instrument
            cur.execute("""SELECT state,day,source,movement,actor,batch,evidence_version,evidence_row
                           FROM c604_event
                         WHERE code=%s ORDER BY position""", [code])
            events = [dict(zip(("state", "day", "source", "movement", "actor", "batch",
                                "evidence_version", "evidence_row"), row, strict=True))
                      for row in cur.fetchall()]
            next_state = _steps(instrument)[len(events)][0] if len(events) < 3 else None
            checks.append(dict(code=code, direction=direction, account=account, amount=str(amount),
                               due=due, state=events[-1]["state"] if events else "NEW", events=events,
                               next=next_state, proof=_clearing_match(cur, instrument) if next_state == "CLEARED" else None))
        return dict(revisions=revisions, checks=checks)


@transaction.atomic
def archive(actor, digest):
    with connection.cursor() as cur:
        _authorize(cur, actor)
        cur.execute("SELECT name,data FROM c604_archive WHERE digest=%s", [digest])
        original = cur.fetchone()
        if original is None:
            raise Conflict("الأصل غير متاح")
        return original
