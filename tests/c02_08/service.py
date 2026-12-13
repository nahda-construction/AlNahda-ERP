"""Lab domain boundary. One approved source version per synthetic case."""
import hashlib
import json
import uuid

from psycopg.types.json import Jsonb

from .valuation import calculate


class Conflict(Exception):
    pass


def snapshot(db, actor, code, request=None):
    """The caller owns one READ COMMITTED transaction, including on retries."""
    db.execute("SELECT inv_lock(%s,%s)", (actor, code))
    source, maker, version, closed = db.execute(
        "SELECT source::text,maker,revision,closed FROM inv_case WHERE code=%s", (code,)
    ).fetchone()
    source = json.loads(source)
    raw = json.dumps([code, source, maker, version, closed], sort_keys=True).encode()
    fingerprint = hashlib.sha256(raw).hexdigest()
    if source["revision"] != version:
        raise Conflict
    try:
        proposal = calculate(source)
    except ValueError as exc:
        raise Conflict from exc
    if request is not None:
        if request.get("fingerprint") != fingerprint:
            raise Conflict
        try:
            token = uuid.UUID(request.get("token", ""))
        except ValueError as exc:
            raise Conflict from exc
        db.execute("SELECT inv_save(%s,%s,%s,%s,%s)",
                   (actor, code, token, fingerprint, Jsonb(proposal)))
    row = db.execute("""
        SELECT receipt,state,actor,decided,fingerprint,result::text,applied FROM inv_result WHERE code=%s
    """, (code,)).fetchone()
    effective = proposal["before"]
    receipt = None
    if row:
        ident, state, signer, decided, stamp, stored, applied = row
        stored = json.loads(stored)
        if stamp != fingerprint or proposal != stored:
            raise Conflict
        receipt = dict(id=ident, state=state, actor=signer, decided=decided)
        if state == "EFFECTIVE":
            version, effective = applied, stored["after"]
    return dict(code=code, source=source, maker=maker, fingerprint=fingerprint,
                closed=closed, proposal=proposal, effective=effective,
                version=version, token=uuid.uuid4(), receipt=receipt)
