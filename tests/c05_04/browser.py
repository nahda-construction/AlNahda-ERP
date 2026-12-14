"""Independent, disposable verifier. Exercise real HTTP, files, rows and database waits."""

import os, subprocess
from html import unescape
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from playwright.sync_api import sync_playwright
from tests.c07_01.check import waiters, refused
from .setup import fin, register
from .issuer import projects, revised
from .analysis import FIELDS, portfolio, profit, validate
from tests.c08_02.domain import seal
from .service import read


def sign_in(browser, name):
    page = browser.new_context(
        base_url=os.environ["VALUATION_URL"], locale="ar-EG"
    ).new_page()
    page.set_default_timeout(12000)
    page.goto("/login/")
    page.fill("[name=username]", name)
    page.fill("[name=password]", os.environ["VALUATION_PASSWORD"])
    page.click("button")
    page.wait_for_url(os.environ["VALUATION_URL"] + "/")
    return page


def values(page):
    return page.locator("tbody tr").evaluate_all(
        "rows=>rows.map(r=>Array.from(r.cells,c=>c.innerText))"
    )


def verify(page, p, expected):
    screen = {r[1]: r[2] for r in values(page) if r[0] == p}
    for label, value in expected.items():
        assert screen.get(label) == str(value), (p, label, value, screen.get(label))


def search(page, **args):
    assert page.goto("/").status == 200
    for k, v in args.items():
        if k in ("project", "template", "age"):
            page.select_option(f"[name={k}]", v)
        else:
            page.fill(f"[name={k}]", v)
    page.click("#filter")


def freeze(page):
    page.click("#save button")
    page.wait_for_url("**/report/*/")
    return page.url


def spreadsheet(raw):
    with ZipFile(BytesIO(raw)) as book:
        strings = [
            t.text
            for t in ET.fromstring(book.read("xl/sharedStrings.xml")).iterfind(
                ".//{*}t"
            )
        ]
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
        assert sheet.find(".//{*}sheetView").get("rightToLeft") == "1"
        return [
            [strings[int(c.find("{*}v").text)] for c in r]
            for r in sheet.iterfind(".//{*}row")
        ]


def print_contention(page, db, url):
    from urllib.request import Request, urlopen

    cookie = "; ".join(c["name"] + "=" + c["value"] for c in page.context.cookies())
    target = url + "pdf/"

    def first_request():
        with urlopen(Request(target, headers={"Cookie": cookie}), timeout=25) as r:
            assert r.status == 200 and r.read().startswith(b"%PDF-")

    with ThreadPoolExecutor(1) as pool:
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(603,1)")
            first = pool.submit(first_request)
            waiters(db, 1)
            busy = page.request.get(target, timeout=5000)
            assert busy.status == 429 and busy.headers["retry-after"] == "5"
        first.result()
    print("PASS PDF admission before grants: 429 / 5, first request successful")


def files(page):
    url = page.url
    key = url.split("/")[-2]
    visible = values(page)
    links = page.locator("tbody a").evaluate_all("nodes=>nodes.map(n=>n.href)")
    rows = [
        v[:3] + [link.split("/")[-2]] for v, link in zip(visible, links, strict=True)
    ]
    for link in set(links):
        response = page.request.get(link)
        assert response.status == 200 and "<pre" in response.text()
    book = page.request.get(url + "xlsx/")
    assert book.status == 200 and book.headers["x-snapshot"] == key
    table = spreadsheet(book.body())
    assert table[0][-1] == key and table[2:] == rows
    pdf = page.request.get(url + "pdf/")
    assert pdf.status == 200 and pdf.headers["x-snapshot"] == key
    text = subprocess.run(
        ["pdftotext", "-layout", "-", "-"],
        input=pdf.body(),
        stdout=subprocess.PIPE,
        check=True,
    ).stdout.decode()
    assert key in text and any("\u0600" <= c <= "\u06ff" for c in text)
    for _, _, value, stamp in rows:
        assert stamp in text, (stamp, text[:300])
        if value.isdigit():
            assert value in text
    print("RTL XLSX, Arabic PDF, origins", len(rows), key)
    return table


def cuts(page):
    for day, ar, age in [
        ("03-31", 0, None),
        ("04-15", 50000, 0),
        ("05-14", 50000, 0),
        ("05-15", 50000, 0),
        ("05-16", 50000, 1),
        ("12-19", 50000, 218),
        ("12-20", 10000, 219),
        ("12-21", 10000, 220),
        ("12-22", 10000, 221),
        ("12-31", 10000, 230),
    ]:
        search(page, project="DEMO-B", cut="2026-" + day)
        screen = {r[1]: r[2] for r in values(page)}
        assert D(screen["N11 ذمة"]) == ar and D(screen["N11 إيراد"]) == 60000
        assert D(screen["N11 أصل عقد"]) == (60000 if age is None else 10000)
        assert D(screen["N11 تحصيل"]) == (40000 if day >= "12-20" else 0)
        if age is None:
            assert "N11 أيام التأخر" not in screen
        else:
            assert (
                screen["N11 الأجل"] == "2026-05-15"
                and int(screen["N11 أيام التأخر"]) == age
            )
            assert screen["N11 تاريخ التوقع"] == (
                "2026-12-23" if day < "12-22" else "2026-12-29"
            )
            assert D(screen["N11 توقع فات" if day == "12-31" else "N11 متوقع"]) == ar
        if day >= "12-19":
            assert D(screen["رصيد بنك الشاهدين"]) == (
                60000 if day >= "12-21" else 40000 if day == "12-20" else 0
            )
        print("N11", day, ar, age)
    assert D(screen["N12 التزام عقد"]) == 12000 and D(screen["N12 إيراد"]) == 8000


def audit(browser, db):
    page = sign_in(browser, "manager")
    verify(
        page,
        "R",
        {
            "الهامش قبل العام": 50000,
            "نصيب العام": 4000,
            "الهامش بعد العام": 46000,
            "العام بعد القطع حتى الإتمام": 2000,
            "تكلفة الشركة المتبقية شاملة الالتزام": 16000,
            "صافي الإتمام المتوقع": 50000,
            "التكلفة الاقتصادية": 34000,
            "دفع المالك المباشر": 5000,
            "أهلية المطالبة": 3500,
            "سعر الشراء": 100,
            "فرق السعر عن العرض المقارن": -10,
            "قيمة الرصيد بالمتوسط": 5000,
            "طلبات غير مستلمة": 20,
            "أيام ركود القطعة": 77,
            "مستحق المورد": 4000,
            "تنبيه سيولة عند القطع": 12000,
            "الرصيد عند القطع": 12000,
            "أسبوع 2027-W01 متوقع ختامي": 14000,
            "شهر 2027-01 متوقع ختامي": 14000,
            "تنبيه تجاوز التكلفة": 1000,
            "تنبيه تأخير": "تأخر التوريد",
            "المورد في الموعد من المستلم V1": "83.33%",
            "المقاول المقبول من المقدم K1": "90.00%",
        },
    )
    verify(
        page,
        "S",
        {"نصيب العام": 5000, "تكلفة الشركة": 14000, "صافي الإتمام المتوقع": 11000},
    )
    verify(page, "LAB", {"إجمالي العام الموزع": 9000, "الشركة • مستحق المورد": 8000})
    verify(
        page,
        "EP",
        dict(
            BAC=90000,
            CURRENT=100000,
            AC=48000,
            ETC=36000,
            EAC=84000,
            PV=50000,
            EV=35000,
            SV=-15000,
            CV=-13000,
            open=18000,
            stock=12000,
            extra=6000,
        ),
    )
    verify(
        page,
        "DEMO-A",
        {
            "I1 أتعاب مستحقة": "1700.00",
            "I1 أتعاب ضمن الإصدار": "غير متاح",
            "I2 أتعاب ضمن الإصدار": "600.00",
        },
    )
    old = freeze(page)
    print_contention(page, db, old)
    before = files(page)
    reviewer = sign_in(browser, "checker")
    assert reviewer.goto(old).status == 403
    search(page, project="R")
    reviewed = freeze(page)
    assert reviewer.goto(reviewed).status == 200
    for cycle in ["week", "month", "week"]:
        reviewer.click(f"#review button[value={cycle}]")
    assert db.execute("SELECT count(*) FROM review54").fetchone() == (2,)
    assert "2026-W53" in reviewer.inner_text(
        "body"
    ) and "2026-12" in reviewer.inner_text("body")
    assert reviewer.request.get(reviewed + "pdf/").status == 403
    token = reviewer.locator("[name=csrfmiddlewaretoken]").input_value()
    assert (
        reviewer.request.post(
            reviewed, form={"csrfmiddlewaretoken": token, "cycle": "publish"}
        ).status
        == 409
    )
    cuts(page)
    search(page, project="DEMO-B", age="hide")
    freeze(page)
    assert "أيام التأخر" not in str(files(page))

    search(
        page,
        project="R",
        scope="ZONE-1",
        item="STD-01",
        material="أسمنت",
        vendor="V1",
        contractor="K1",
        start="2026-12-10",
        cut="2026-12-10",
    )
    verify(page, "R", {"كمية الصرف المرشحة": 10, "قيمة الصرف المرشحة": 1000})
    assert len(values(page)) == 3
    freeze(page)
    for href in page.locator("tbody a").evaluate_all("ns=>ns.map(n=>n.href)"):
        assert '"paid"' not in unescape(page.request.get(href).text())
    search(page, item="STD-01", vendor="V1", start="2026-12-12")
    assert "غير متاح" in page.inner_text("body")
    search(page, item="STD-01")
    for p in ("R", "S"):
        verify(page, p, {"كمية الصرف المرشحة": 15})
    search(page, template="operations")
    assert "الهامش" not in page.inner_text("body")
    assert page.goto("/").status == 200
    with db.transaction():
        original = read(db, "R")[1]
        register(db, "R", 2, revised(original))
    page.click("#save button")
    assert "غير متاح" in page.inner_text("body")
    search(page)
    verify(page, "R", {"الهامش بعد العام": 45000, "صافي الإتمام المتوقع": 49000})
    new = freeze(page)
    assert new != old
    search(page)
    assert freeze(page) == new
    assert page.goto(old).status == 200
    verify(page, "R", {"الهامش بعد العام": 46000, "صافي الإتمام المتوقع": 50000})
    assert before == files(page)
    restricted = sign_in(browser, "recorder")
    assert all(row[0] == "R" for row in values(restricted))
    assert (
        restricted.request.get("/?project=S").status
        == restricted.request.get(old).status
        == 403
    )
    limited = freeze(restricted)
    restricted_book = files(restricted)
    assert "الهامش" not in str(restricted_book)
    for link in restricted.locator("tbody a").evaluate_all(
        "nodes=>nodes.map(n=>n.href)"
    ):
        assert '"price"' not in unescape(restricted.request.get(link).text())
    db.execute("UPDATE scope54 SET download=false WHERE actor='recorder'")
    assert restricted.request.get(limited + "xlsx/").status == 403
    assert restricted.request.get(limited + "pdf/").status == 403
    db.execute("UPDATE scope54 SET detail=false WHERE actor='recorder'")
    assert restricted.request.get(link).status == 403
    db.execute("UPDATE scope54 SET archive=false WHERE actor='recorder'")
    assert restricted.request.get(limited).status == 403

    def revoke():
        with fin.connect() as controller, controller.transaction():
            controller.execute("DELETE FROM scope54 WHERE project='S'")
            ready.set()
            waiters(controller, 1)

    from threading import Event

    ready = Event()
    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(revoke)
        assert ready.wait(5)
        assert page.request.get(old + "xlsx/").status == 403
        worker.result()
    assert (
        page.request.get(old).status == 403
        and page.request.get(new + "pdf/").status == 403
    )
    search(page)
    assert not any(r[0] in ("S", "LAB") for r in values(page))
    db.execute("UPDATE scope54 SET finance=false WHERE project='R' AND actor='manager'")
    assert "الهامش" not in page.request.get("/?project=R").text()
    assert page.request.get(reviewed).status == 403
    assert page.request.get(reviewed + "xlsx/").status == 403
    db.execute("UPDATE signed54 SET enabled=false WHERE project='EP'")
    assert page.request.get("/?project=EP").status == 409
    print("PASS correction, current authorization after lock and restricted origins")


def overhead_cases():
    forecast = "صافي الإتمام المتوقع"
    margin = "الهامش بعد العام"
    total = "تكلفة الشركة المتبقية شاملة الالتزام"
    q = dict.fromkeys(FIELDS, "") | dict(start="2026-01-01", cut="2026-12-31")
    for mode, cost, expected in [
        ("separate", 16000, 50000),
        ("included", 16000, 50000),
        ("none", 14000, 52000),
        ("unknown", None, None),
    ]:
        packet = projects(mode)["R"]
        report = {}
        portfolio("R", packet, q, True, lambda k, v, docs: report.update({k: (v, docs)}))
        assert report[margin][0] == 46000 and report[total][0] == cost
        value, proof = report[forecast]
        assert value == expected
        assert proof["future_general"]["facts"]["estimate"] == proof["estimate"]["stamp"]
        print("HQ", mode, report[margin][0], cost, value)
    packet = projects()["R"]
    del packet["docs"]["future_general"]
    result = profit(validate("R", packet), 3000)
    assert result[forecast] is None and result[margin] == 46000
    for field, value in [
        ("coverage", "unknown"), ("amount", 0), ("after", "2026-12-30"),
        ("estimate", "old"), ("source", "S/HQ-next"), ("approved", None),
    ]:
        packet = projects()["R"]
        doc = packet["docs"]["future_general"]
        doc["facts"][field] = value
        del doc["stamp"]
        doc["stamp"] = seal(doc)
        result = profit(validate("R", packet), 3000)
        assert result[forecast] is None and result[margin] == 46000
    for field, value in [("amount", 1000), ("source", "HQ-12")]:
        f = validate("R", projects("included")["R"])
        f["estimate"]["overhead_slice"][field] = value
        assert profit(f, 3000)[forecast] is None
    f = validate("R", projects()["R"])
    f["estimate"]["overhead_slice"] = dict(source="R/HQ-next", amount=2000)
    assert profit(f, 3000)[forecast] is None
    f = validate("R", projects()["R"])
    f["general"]["coverage"] = "through-completion"
    result = profit(f, 3000)
    assert result[margin] is None and result[forecast] is None
    assert result["الهامش قبل العام"] == 50000


if __name__ == "__main__" and fin.VALUATION_SETUP and __debug__:
    overhead_cases()
    source = projects()["R"]
    f = validate("R", source)
    f["estimate"]["approved"] = False
    assert profit(f, 3000)["صافي الإتمام المتوقع"] is None
    with refused(ValueError):
        validate("R", source)
    f = validate("R", projects()["R"])
    f["cost"]["unresolved"] = True
    assert profit(f, 3000)["الهامش بعد العام"] is None
    f = validate("R", projects()["R"])
    del f["estimate"]["commitment"]
    assert profit(f, 3000)["صافي الإتمام المتوقع"] is None
    with (
        fin.connect() as db,
        sync_playwright() as pw,
        pw.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"]
        ) as browser,
    ):
        print(browser.version, db.info.server_version, db.info.dbname)
        audit(browser, db)
