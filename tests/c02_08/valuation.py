"""C02-08: one accepted homogeneous receipt, exact amounts, local replay only."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
import re


def _require(ok):
    if not ok:
        raise ValueError("الحالة خارج حدود التصحيح المحلي الموثق")


def _amount(value):
    _require(value == value.quantize(Decimal("0.01")))
    return format(value, ".2f")


def _units(value):
    return format(value, ".4f")


def _number(raw):
    _require(isinstance(raw, str) and re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,4})?", raw))
    return Decimal(raw)


def _sample(code, quantity, final=None, allocated=0, consumed=0):
    def movement(kind, day, units, recorded=None):
        return dict(id=f"{code}-{kind}-{day}", line=f"{code}-DOC-{day}/1", kind=kind,
                    date=f"2026-11-{day:02}", recorded=f"2026-11-{recorded or day:02}",
                    units=_units(units))

    origin = dict(movement("RECEIPT", 1, quantity), price="100.0000")
    events = [origin]
    project = f"P-{code}"
    destination = None
    if allocated:
        move = movement("TRANSFER", 3, allocated)
        events.append(move)
        destination = dict(pool=f"DEST-{code}", owner="NAHDA", project=project,
                           transfer=move["id"], received=_amount(allocated * Decimal(100)),
                           qty=_units(allocated - consumed), value=_amount((allocated - consumed) * Decimal(100)),
                           used=_amount(consumed * Decimal(100)), issue=movement("ISSUE", 6, consumed) if consumed else None)
    elif consumed:
        events.append(movement("ISSUE", 6, consumed))
    if final is not None:
        change = dict(kind="PRICE", target=origin["id"], price=_units(final),
                      date="2026-11-07", recorded="2026-11-08", line=f"{code}-BILL/1")
    elif code == "10R":
        events = []
        change = dict(movement("RECEIPT", 5, quantity, 8), price="100.0000")
    else:
        change = movement("ISSUE", 5, 10, 8)
    return dict(pool=f"SRC-{code}", evidence=f"ADJ-{code}", revision=1, period="2026-11",
                owner="NAHDA", project=None if allocated else project, material=f"MAT-{code}",
                method="MWA", unit="EA", currency="EGP", events=events, destination=destination,
                correction=change, reason="سعر نهائي موثق" if final else "تسجيل متأخر بسند الحركة")


def fixtures():
    return {
        "06": _sample("06", 100, 110, consumed=30),
        "07": _sample("07", 100, 110, 40, 30),
        "08": _sample("08", 10, 110, 10),
        "09": _sample("09", 100, 90, 40, 30),
        "10R": _sample("10R", 100),
        "10I": _sample("10I", 100, consumed=30),
        "11": _sample("11", 100, 110, consumed=30),
    }


def _dates(event, period):
    fields = {"id", "kind", "line", "date", "recorded", "units"}
    if event["kind"] == "RECEIPT":
        fields.add("price")
    if event["kind"] == "PRICE":
        fields = {"kind", "target", "price", "line", "date", "recorded"}
    _require(set(event) == fields)

    actual, recorded = date.fromisoformat(event["date"]), date.fromisoformat(event["recorded"])
    _require(event["date"] == actual.isoformat() and event["recorded"] == recorded.isoformat())
    _require(actual <= recorded and actual.strftime("%Y-%m") == recorded.strftime("%Y-%m") == period)
    _require(event["line"])


def _replay(events, period):
    # One receipt at most: local MWA remains exactly its unit price.
    qty = value = used = Decimal(0)
    rate = None
    history = []
    seen = set()
    for e in sorted(events, key=lambda row: row["date"]):
        _dates(e, period)
        _require(e["date"] not in seen and e["id"])
        seen.add(e["date"])
        units = _number(e["units"])
        _require(units > 0 and units == units.to_integral_value())
        if e["kind"] == "RECEIPT":
            _require(rate is None)
            rate = _number(e["price"])
            qty += units
            value += units * rate
        else:
            _require(e["kind"] in ("ISSUE", "TRANSFER") and rate is not None and units <= qty)
            qty -= units
            value -= units * rate
            if e["kind"] == "ISSUE":
                used += units * rate
        history.append(dict(e, qty=_units(qty), value=_amount(value), amount=_amount(units * rate)))
    _require(len({x["id"] for x in events}) == len({x["line"] for x in events}) == len(events))
    _require(qty > 0 or not events or (len(history) == 2 and history[-1]["kind"] == "TRANSFER"))
    return dict(qty=_units(qty), value=_amount(value), used=_amount(used),
                average=_units(rate) if qty else None, history=history)


def _calculate(source):
    _require((source["owner"], source["method"], source["currency"], source["unit"]) ==
             ("NAHDA", "MWA", "EGP", "EA"))
    _require(all(source[k] for k in ("pool", "material", "evidence", "reason")))
    _require(type(source["revision"]) is int and source["revision"] > 0)
    period = source["period"]
    events = source["events"]
    _require(isinstance(events, list))
    before = _replay(events, period)
    correction = source["correction"]
    _dates(correction, period)
    destination = source["destination"]
    transfer = None
    historical = variance = Decimal(0)
    if correction["kind"] == "PRICE":
        _require(events and before["history"][0]["id"] == correction["target"])
        receipt = before["history"][0]
        _require(correction["date"] > receipt["date"])
        _require(all(e["recorded"] <= correction["recorded"] and e["line"] != correction["line"]
                     for e in events))
        old, new = _number(receipt["price"]), _number(correction["price"])
        delta = _number(receipt["units"]) * (new - old)
        _require(delta != 0)
        revised = [dict(e, price=correction["price"]) if e["id"] == receipt["id"] else e for e in events]
        transfers = [e for e in events if e["kind"] == "TRANSFER"]
        if transfers:
            _require(len(transfers) == 1 and len(events) == 2 and source["project"] is None)
            move = transfers[0]
            transfer = move["id"]
            _require(set(destination) == {"pool", "owner", "project", "transfer",
                                          "received", "qty", "value", "used", "issue"})
            _require(destination["transfer"] == transfer and destination["owner"] == source["owner"]
                     and destination["pool"] != source["pool"] and destination["project"])
            outgoing = _number(move["units"])
            historical = outgoing * old
            issue = destination["issue"]
            spent = Decimal(0)
            if issue is not None:
                _dates(issue, period)
                spent = _number(issue["units"])
                _require(issue["id"] and issue["recorded"] <= correction["recorded"])
                _require(issue["kind"] == "ISSUE" and issue["date"] > move["date"]
                         and 0 < spent <= outgoing and spent == spent.to_integral_value())
            _require(destination["received"] == _amount(historical)
                     and destination["qty"] == _units(outgoing - spent)
                     and destination["value"] == _amount((outgoing - spent) * old)
                     and destination["used"] == _amount(spent * old))
            variance = outgoing * (new - old)
        else:
            _require(destination is None and source["project"])
    else:
        _require(destination is None and source["project"] and correction["date"] < correction["recorded"])
        _require(all(e["kind"] != "TRANSFER" and e["recorded"] <= correction["recorded"] for e in events))
        if correction["kind"] == "RECEIPT":
            _require(not events)
            delta = _number(correction["units"]) * _number(correction["price"])
        else:
            _require(correction["kind"] == "ISSUE" and events)
            delta = Decimal(0)
        revised = [*events, correction]
    after = _replay(revised, period)
    # Only the source-side carrying amount moves. Never relabel the original
    # transfer amount as a new acquisition cost of the destination.
    if transfer:
        for balance, expected in ((before, Decimal(0)), (after, variance)):
            event = next(row for row in balance["history"] if row["id"] == transfer)
            event["local_relief"] = event["amount"]
            event["variance"] = _amount(Decimal(event["amount"]) - historical)
            event["amount"] = _amount(historical)
            _require(event["variance"] == _amount(expected))
    stock_delta = Decimal(after["value"]) - Decimal(before["value"])
    used_delta = Decimal(after["used"]) - Decimal(before["used"])
    _require(stock_delta + used_delta + variance == delta)
    total = Decimal(after["value"]) + Decimal(after["used"]) + historical + variance
    return dict(before=before, after=after, delta=_amount(delta), stock_delta=_amount(stock_delta),
                used_delta=_amount(used_delta), variance=_amount(variance), transfer=transfer,
                total=_amount(total))


def calculate(source):
    """Compute a candidate only. The caller controls period status and persistence."""
    try:
        return _calculate(source)
    except (KeyError, TypeError, ArithmeticError) as exc:
        raise ValueError("بيانات المصدر غير مكتملة") from exc


def check_cases():
    for code, changes in (
        ("06", {"method": "SPECIFIC_ID"}),
        ("06", {"period": "2026-12"}),
        ("06", {"correction": dict(fixtures()["06"]["correction"], price="110.00001")}),
        ("06", {"correction": dict(fixtures()["06"]["correction"], target="other")}),
        ("07", {"events": [*fixtures()["07"]["events"], dict(fixtures()["07"]["events"][0],
                                                                date="2026-11-04", recorded="2026-11-04")]}),
        ("07", {"destination": dict(fixtures()["07"]["destination"], owner="OTHER")}),
        ("10I", {"correction": dict(fixtures()["10I"]["correction"], date="2026-11-06")}),
        ("10I", {"correction": dict(fixtures()["10I"]["correction"], units="101")}),
        ("10I", {"correction": dict(fixtures()["10I"]["correction"], kind="RETURN")}),
        ("10I", {"correction": dict(fixtures()["10I"]["correction"], kind="TRANSIT")}),
    ):
        try:
            calculate(dict(fixtures()[code], **changes))
        except ValueError:
            continue
        raise AssertionError(code)
    for code, source in fixtures().items():
        initial = deepcopy(source)
        result = calculate(source)
        assert source == initial and result == calculate(source)
        if source["destination"]:
            transfer = result["after"]["history"][-1]
            assert transfer["amount"] == source["destination"]["received"]
            assert transfer["variance"] == result["variance"]
            assert Decimal(transfer["local_relief"]) == Decimal(transfer["amount"]) + Decimal(transfer["variance"])
