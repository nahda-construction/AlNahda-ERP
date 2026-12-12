"""B1 presentation and command binding. Only the locked SQL writer decides eligibility."""
from decimal import Decimal, localcontext
import re
from uuid import uuid4

from django.conf import settings
from django.core import signing
from django.http import Http404

from .runtime import call, upload
from .source import validate_facts

SALT = "c01.durable.invoice.version"
NUMBER = re.compile(r"[0-9]{1,16}(?:[.][0-9]{1,4})?")


def amounts(rows, items, editing=False, *, key="line"):
    """Compare submitted values to the full available source. No monetary rounding."""
    result = []
    by_key = {item[key]: item for item in items}
    if items and (len(by_key) != len(items) or not by_key.keys() <= {row[key] for row in rows}):
        raise Http404
    original_total = entered_total = Decimal(0)
    with localcontext() as ctx:
        # Products of two NUMERIC(20,4) values and room for carries in the sum.
        ctx.prec = 40 + len(str(len(rows)))
        for row in rows:
            item = by_key.get(row[key])
            exhausted = Decimal(row["available"]) == 0
            selected = item is not None or (not items and not exhausted)
            if not selected and not editing:
                continue
            qty = item["quantity"] if item else row["available"]
            price = item["price"] if item else row["price"]
            original = Decimal(row["available"]) * Decimal(row["price"])
            entered = Decimal(qty) * Decimal(price)
            if selected:
                original_total += original
                entered_total += entered
            difference = entered - original
            unit = item["unit"] if item and key == "row" else row.get("unit")
            result.append({
                "choice": row[key], "unit": unit,
                "over": Decimal(qty) > Decimal(row["available"]),
                "price_diff": Decimal(price) != Decimal(row["price"]),
                "quantity_diff": format(Decimal(qty) - Decimal(row["available"]), "+f"),
                "source": row, "selected": selected, "exhausted": exhausted, "qty": qty, "price": price,
                "original": format(original, "f"), "entered": format(entered, "f"),
                "difference": format(difference, "+f") if difference else "0",
                "blocked": item is not None and not item["valid"],
            })
    return {"rows": result, "original_total": format(original_total, "f"),
            "entered_total": format(entered_total, "f")}


def presentation(task, actor, state):
    latest = state["history"][-1] if state["history"] else None
    live = state["facts"]
    snapshot = latest["facts"] if latest else live
    # Submitted numbers and files belong to the submission. A fresh preparation
    # must use the current source, never silently advance a submitted version.
    edit = next((a for a in ("create", "prepare") if a in state["actions"]), None)
    facts = validate_facts(live if edit else snapshot)
    by_row = "receipt_rows" in facts
    rows = facts["receipt_rows"] if by_row else facts["rows"]
    if by_row and (not rows or len({r["row"] for r in rows}) != len(rows)):
        raise Http404
    flow = state.get("workflow") if getattr(settings, "ERP_ADAPTIVE_INVOICE", False) else None
    ticket = signing.dumps({
        "workflow": flow,
        "key": str(uuid4()), "invoice": state["invoice"], "actor": actor, "task": str(task), "expected": state["version"],
        "fingerprint": state["fingerprint"], "lines": [r["line"] for r in rows],
        "receipts": [r["row"] for r in rows] if by_row else None,
    }, salt=SALT)
    return {
        "state": state, "edit": edit, "facts": facts, "ticket": ticket,
        "proof": facts if "original" in state["actions"] else None,
        "event": state["version"] or task,
        "by_row": by_row, "workflow": flow,
        "combine": bool(flow and "prepare_send" in state["actions"]),
        **amounts(rows, latest["items"] if latest else [], bool(edit), key="row" if by_row else "line"),
    }


def submit(request, task, invoice):
    post = request.POST
    try:
        ticket = signing.loads(post["ticket"], salt=SALT, max_age=1800)
    except signing.BadSignature:
        raise ValueError from None
    if ticket["actor"] != request.user.pk or ticket["task"] != str(task):
        raise Http404
    if ticket["invoice"] != (str(invoice) if invoice else None):
        raise Http404
    action = post["action"]
    allowed = {"action", "ticket", "csrfmiddlewaretoken"}
    items = ref = body = reason = None
    if action == "prepare_send" and not (
        invoice and ticket.get("workflow") and getattr(settings, "ERP_ADAPTIVE_INVOICE", False)
    ):
        raise Http404
    if action in ("create", "prepare", "prepare_send"):
        if action == "create":
            allowed.add("reference")
            ref = post["reference"]  # same reference cleanup as entry, in SQL only
        items = []
        receipts = ticket.get("receipts")
        for i, line in enumerate(ticket["lines"], 1):
            allowed.update(key for key in (f"q{i}", f"p{i}") if key in post)
            if receipts and f"u{i}" in post:
                allowed.add(f"u{i}")
            if f"choose{i}" not in post:
                continue
            allowed.add(f"choose{i}")
            if post[f"choose{i}"] != (receipts[i-1] if receipts else line):
                raise ValueError
            qty, price = post[f"q{i}"], post[f"p{i}"]
            if not NUMBER.fullmatch(qty) or not NUMBER.fullmatch(price) or Decimal(qty) <= 0:
                raise ValueError
            item = {"quantity": qty, "price": price, "line": line}
            if receipts:
                item.update(row=receipts[i-1], unit=post[f"u{i}"])
            items.append(item)
        if not items:
            raise ValueError
    elif action == "return":
        allowed.add("reason")
        reason = post["reason"].strip()
        if not reason or len(reason) > 240:
            raise ValueError
    elif action not in ("send", "review"):
        raise ValueError
    if set(post) != allowed or any(len(post.getlist(k)) != 1 for k in post):
        raise ValueError
    if action == "create":
        body = upload(request)
    elif request.FILES or getattr(request, "unexpected_file_upload", False):
        raise ValueError
    saved = call("act", task, request.user.pk, invoice, action, ticket["key"], ticket["expected"],
         ticket["fingerprint"], ref, items, reason, body)
    return action, saved
