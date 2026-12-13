"""Discrete working hours in the fixed winter window of the synthetic contract."""
from datetime import date, datetime, time, timedelta
from graphlib import CycleError, TopologicalSorter
from zoneinfo import ZoneInfo


class Conflict(Exception):
    pass


def network(durations, edges):
    if not durations or any(type(d) is not int or d <= 0 for d in durations.values()):
        raise Conflict("مدة غير صالحة")
    graph = TopologicalSorter()
    incoming = {n: [] for n in durations}
    outgoing = {n: [] for n in durations}
    for node in durations:
        graph.add(node)
    for i, j, kind, lag in edges:
        if (i not in durations or j not in durations or type(lag) is not int
                or kind not in ("FS", "SS", "FF", "SF")):
            raise Conflict("مرجع أو علاقة غير صالحة")
        offset = lag + (durations[i] if kind[0] == "F" else 0)
        if kind[1] == "F":
            offset -= durations[j]
        incoming[j].append((i, offset))
        outgoing[i].append((j, offset))
        graph.add(j, i)
    try:
        order = list(graph.static_order())
    except CycleError as error:
        raise Conflict("دورة تبعية " + " → ".join(error.args[1])) from error
    early, late = {}, {}
    for j in order:
        early[j] = max([0] + [early[i] + w for i, w in incoming[j]])
    end = max(early[i] + durations[i] for i in order)
    for i in reversed(order):
        late[i] = min([end - durations[i]] + [late[j] - w for j, w in outgoing[i]])
    critical = [(i, j) for i in order for j, w in outgoing[i]
                if early[i] == late[i] and early[j] == late[j] == early[i] + w]
    return end, early, late, critical


def slots(calendar):
    day = date.fromisoformat(calendar["first"])
    hours = calendar["hours"]
    if sorted(set(hours)) != hours or not hours or any(
            type(h) is not int or h not in range(24) for h in hours):
        raise Conflict("ساعات غير صالحة")
    while day <= date.fromisoformat(calendar["last"]):
        if day.weekday() in calendar["days"] and str(day) not in calendar["holidays"]:
            for hour in hours:
                moment = datetime.combine(day, time(hour), ZoneInfo("Africa/Cairo"))
                if moment.strftime("%Y-%m-%d %H") not in calendar["stops"]:
                    yield moment
        day += timedelta(days=1)


def stamp(moment):
    return moment.strftime("%Y-%m-%d %H:%M")


def schedule(source, duration, edges):
    durations = dict(source["durations"], B=duration)
    end, early, late, critical = network(durations, edges)
    window = list(slots(source["calendar"]))
    if end > len(window):
        raise Conflict(f"نافذة غير كافية • المطلوب {end} والمتاح {len(window)} ساعة")
    rows = {}
    for n, length in durations.items():
        start = early[n]
        rows[n] = dict(item=source["items"][n], hours=length, start=stamp(window[start]),
                       finish=stamp(window[start+length-1] + timedelta(hours=1)),
                       es=start, ls=late[n], slack=late[n]-start)
    links = []
    if not source.get("links") or len(source["links"]) != len(source["required"]):
        raise Conflict("نقص أدلة الاحتياج")
    seen = set()
    for link in source["links"]:
        origin = link.get("origin")
        try:
            available = datetime.strptime(link["available"], "%Y-%m-%d %H:%M")
        except (KeyError, TypeError, ValueError) as error:
            raise Conflict("توقيت غير صالح") from error
        n = link["activity"]
        if (n not in rows or link["item"] != rows[n]["item"]
                or link["project"] != source["project"] or type(link.get("version")) is not int
                or link["version"] < 1 or source["required"].get(origin) != n
                or origin in seen
                or link.get("approved") is not True or not origin):
            raise Conflict("مصدر غير مؤهل للنشاط")
        seen.add(origin)
        links.append(dict(link, risk=stamp(available) > rows[n]["start"]))
    return dict(total=end, rows=rows, links=links, edges=edges,
                critical=[" → ".join(pair) for pair in critical])
