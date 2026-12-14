"""Restricted-role C05-02 preparation, approval and immutable export."""

import os
from pathlib import Path
from uuid import uuid4
import django

if __name__ != "__main__" or os.environ.get("VALUATION_SETUP") != "0" or not __debug__:
    raise SystemExit("Use the disposable progress runner")
django.setup()
from django.contrib.auth.models import User
from django.db import transaction
from tests.c05_02.service import digest, events, load, report, save, serial

prior = ""
for actor, phase in (("operator", "prepare"), ("manager", "approve")):
    user = User.objects.get(username=actor)
    with transaction.atomic():
        packet, stamp = load(user, 1)
        amounts = report(packet)
        data = dict(
            owner=packet["owner"],
            project=packet["project"],
            stamp=stamp,
            prior=prior,
            phase=phase,
            rev="1",
            key=str(uuid4()),
            reason="توقع العينة التراكمي",
            eac=str(amounts["eac"]),
        )
    receipt = save(user, data)
    assert save(user, data) == receipt
    prior = digest(serial(events(1)[phase]))

with transaction.atomic():
    packet, stamp = load(user, 1, historical=True)
    history = events(1)
    assert history["approve"]["receipt"] == receipt and history["approve"][
        "report"
    ] == report(packet)
    raw = serial(dict(packet=packet, stamp=stamp, events=history))
    path = Path(os.environ["CPM_DIR"], "cost")
    path.write_bytes(raw)
    path.with_suffix(".sha").write_text(digest(raw))
    print("C05-02 approved export", digest(raw))
