"""Commands for the original measurement and its independent technical check."""
from decimal import Decimal
import json
import re
from uuid import uuid4

from django.core import signing


def bind_lines(lines, command, salt):
    for line in lines:
        action = command["action"]
        if action == "record" and line["measurement"]:
            continue
        if action == "check" and (not line["measurement"] or line["verification"]):
            continue
        # The signed source digest binds this row to the ordered snapshot, including
        # the measurement reviewed by the checker. No posted unit or work item.
        line[action] = signing.dumps(
            command | {"line": line["id"], "key": str(uuid4())}, salt=salt,
        )


def source_note(post, ticket, keys):
    note = {"line": ticket["line"]}
    if ticket["action"] == "record":
        keys.update(("reference", "quantity"))
        ref = post["reference"].strip()
        qty = post["quantity"].strip()
        if not ref or len(ref) > 80 or any(ord(ch) < 32 for ch in ref):
            raise ValueError
        if not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,4})?", qty) or Decimal(qty) <= 0:
            raise ValueError
        note.update(reference=ref, quantity=qty)
    return json.dumps(note)
