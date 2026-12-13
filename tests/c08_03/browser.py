"""C08-03 Arabic acceptance. Browser actions checked against an independent PG observer."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re

from playwright.sync_api import expect, sync_playwright

from .files import filename, samples
from .setup import C08_SETUP, connect

URL = os.environ["C08_URL"]
TODAY = datetime.now(timezone.utc).date()
DUE = (TODAY + timedelta(days=14)).isoformat()
QUESTION = "ما موضع الفاصل في المراجعة الأولى؟"
ANSWER = "يبعد الفاصل ثلاثين وحدة عن الحد الأيسر."
ROLES = ("maker", "reviewer", "approver", "issuer", "field", "outsider")


def login(browser, actor):
    page = browser.new_context(base_url=URL, locale="ar-EG").new_page()
    page.set_default_timeout(10000)
    assert page.goto("/login/").status == 200
    page.locator("[name=username]").fill(actor)
    page.locator("[name=password]").fill(os.environ["C08_PASSWORD"])
    page.locator("button").click()
    expect(page).to_have_url(URL + ("/Q/" if actor == "outsider" else "/P/"))
    return page


def visit(page):
    assert page.goto("/P/").status == 200


def read_history(db):
    return db.execute("""
        SELECT version, action, rev, doc, actor, token, receipt, data, at, fingerprint, xmin::text
        FROM draw_event WHERE project='P' ORDER BY version
    """).fetchall()


def stored_files(db):
    return db.execute("""
        SELECT rev,fmt,sha,content,xmin::text FROM draw_file WHERE project='P' ORDER BY rev,fmt
    """).fetchall()


def form(page, selector, values=None):
    visit(page)
    node = page.locator("#" + selector)
    expect(node).to_be_visible()
    for key, text in (values or {}).items():
        node.locator(f'[name="{key}"]').fill(text)
    return node


def submit(page, node, status):
    with page.expect_navigation() as navigation:
        node.locator("button").click()
    assert navigation.value.status == status, (navigation.value.status, status)


def accepted(db, page, node, actor, action, rev, doc):
    previous = read_history(db)
    token = node.locator("[name=token]").input_value()
    submit(page, node, 200)
    rows = read_history(db)
    assert len(rows) == len(previous) + 1 and previous == rows[:-1]
    version, name, revision, kind, who, key, receipt, data, at, fingerprint, _ = rows[-1]
    assert (name, revision, kind, who, str(key)) == (action, rev, doc, actor, token), rows[-1][:5]
    assert receipt and fingerprint and at
    assert data["المستند"] == {"drawing": "D01", "shop": "SD01", "method": "MS01", "rfi": "RFI01"}[doc]
    print("PASS", version, name, revision, kind, who, receipt)
    return data


def reject(db, page, node, status):
    previous = read_history(db), stored_files(db)
    submit(page, node, status)
    assert (read_history(db), stored_files(db)) == previous


def check_status(page, revision, ready=False):
    visit(page)
    expect(page.locator("#current")).to_have_text(revision)
    expect(page.locator("#ready")).to_have_text("نعم" if ready else "لا")


def plan(label):
    return {"stage": label, "start": TODAY.isoformat(), "due": DUE, "progress": "80"}


def upload(db, page, originals, rev, problem=None):
    values = plan("تصميم تفصيلي" if rev == "A" else "تصميم تنفيذي")
    node = form(page, "upload", values)
    for fmt in ("dwg", "pdf"):
        data = originals[rev, fmt]
        if fmt == "pdf":
            if problem == "missing":
                # Exercise the server's required-pair decision independently of HTML validation.
                node.evaluate("el => { el.noValidate = true; }")
                continue
            if problem == "mixed":
                data = originals["B", fmt]
            if problem == "changed":
                data += b" "
        node.locator(f'[name="{fmt}"]').set_input_files({
            "name": filename(rev, fmt), "buffer": data,
            "mimeType": "application/pdf" if fmt == "pdf" else "application/octet-stream",
        })
    if problem:
        reject(db, page, node, 400)
        return
    data = accepted(db, page, node, "maker", "upload", rev, "drawing")
    check_plan(data, values)
    for fmt in ("dwg", "pdf"):
        assert data[fmt] == sha256(originals[rev, fmt]).hexdigest()
    rows = stored_files(db)
    assert len(rows) == (2 if rev == "A" else 4)
    for revision, fmt, digest, content, _ in rows:
        assert bytes(content) == originals[revision, fmt] and sha256(content).hexdigest() == digest


def file_denied(page, rev):
    for fmt in ("dwg", "pdf"):
        status = page.evaluate("async url => (await fetch(url)).status", f"/P/file/{rev}/{fmt}/")
        assert status == 403, (rev, fmt, status)


def download(page, originals, rev):
    visit(page)
    for fmt in ("dwg", "pdf"):
        link = page.locator(f'#files a[data-rev="{rev}"][data-fmt="{fmt}"]')
        with page.expect_download() as saved:
            link.click()
        item = saved.value
        content = item.path().read_bytes()
        assert item.suggested_filename == filename(rev, fmt)
        assert content == originals[rev, fmt]
        print("PASS download", rev, fmt, len(content), sha256(content).hexdigest())


def step(db, pages, role, action, rev, doc="drawing", values=None):
    suffix = "-" + doc if action in ("review", "approve", "issue") else ""
    page = pages[role]
    node = form(page, action + suffix, values)
    return accepted(db, page, node, role, action, rev, doc)


def check_plan(data, values):
    assert data["المرحلة"] == values["stage"] and data["المسؤول"] == "maker"
    assert data["البداية"] == values["start"] and data["الموعد"] == values["due"]
    assert int(data["الإنجاز"]) == int(values["progress"]) and data["البند"] == "W1"


def replay_distribution(db, issuer, rev, expected):
    events = read_history(db)
    row, = [e for e in events if e[1:3] == ("distribute", rev)]
    visit(issuer)
    csrf = issuer.locator("input[name=csrfmiddlewaretoken]").first.input_value()
    response = issuer.request.post("/P/", max_redirects=0, form={
        "action": "distribute", "rev": rev, "doc": "drawing",
        "token": str(row[5]), "version": str(row[0]-1), "csrfmiddlewaretoken": csrf,
    })
    assert response.status == expected
    assert response.headers.get("x-receipt") == (str(row[6]) if expected == 302 else None)
    assert read_history(db) == events
    print("PASS distribution replay", rev, expected, "history unchanged")


def draw(db, pages, originals, rev):
    maker, reviewer, field = pages["maker"], pages["reviewer"], pages["field"]
    previous = "—" if rev == "A" else "A"
    upload(db, maker, originals, rev)
    check_status(maker, previous, ready=rev == "B")
    expect(maker.locator("#review-drawing")).to_have_count(0)
    file_denied(field, rev)
    step(db, pages, "reviewer", "review", rev)
    expect(reviewer.locator("#approve-drawing")).to_have_count(0)
    step(db, pages, "approver", "approve", rev)
    check_status(maker, previous, ready=rev == "B")
    if rev == "B":
        download(field, originals, "A")
    decision = step(db, pages, "issuer", "issue", rev)
    if rev == "B":
        assert decision["سحب التداول"] == "D01/A"
        replay_distribution(db, pages["issuer"], "A", 403)
    check_status(maker, rev)
    visit(field)
    expect(field.locator("#files a")).to_have_count(0)
    file_denied(field, rev)
    if rev == "B":
        file_denied(field, "A")
    distribution = step(db, pages, "issuer", "distribute", rev)
    assert distribution["المستلم"] == "field"
    replay_distribution(db, pages["issuer"], rev, 302)
    download(field, originals, rev)
    expect(field.locator("#files a")).to_have_count(2)
    expect(field.locator("#history")).to_have_count(0)
    if rev == "B":
        file_denied(field, "A")
        expect(field.locator('#files a[data-rev="A"]')).to_have_count(0)
    check_status(maker, rev)


def prerequisites(db, pages):
    maker = pages["maker"]
    other_tab = maker.context.new_page()
    stale = form(other_tab, "method", dict(plan("مرحلة التنفيذ"), body="طريقة العمل"))
    for doc, label, body in (("shop", "تفاصيل الورشة", "تقسيم الرسم إلى ألواح"),
                             ("method", "مرحلة التنفيذ", "تحديد المحور قبل تركيب الألواح")):
        values = dict(plan(label), body=body)
        data = step(db, pages, "maker", doc, "A", doc, values)
        check_plan(data, values)
        assert data["المحتوى"] == body
        if doc == "shop":
            reject(db, other_tab, stale, 409)
            other_tab.close()
        check_status(maker, "A")
        step(db, pages, "reviewer", "review", "A", doc)
        check_status(maker, "A")
        step(db, pages, "approver", "approve", "A", doc)
        check_status(maker, "A")
        step(db, pages, "issuer", "issue", "A", doc)
        check_status(maker, "A", ready=doc == "method")
    print("PASS independent W1 preparations, reviews, approvals, issues and stale tab rejected")


def question(db, pages):
    asked = step(db, pages, "maker", "ask", "A", "rfi", {"question": QUESTION, "due": DUE})
    assert asked["السؤال"] == QUESTION and asked["الموعد"] == DUE
    assert asked["المرسل"] == "maker" and asked["المستقبل"] == "reviewer"
    assert asked["المرفق"] == "A.pdf" and asked["البند"] == "W1"
    reply = step(db, pages, "reviewer", "answer", "A", "rfi", {"answer": ANSWER})
    assert reply["الإجابة"] == ANSWER and reply["المرفق"] == "A.dwg"


def verify_archive(db, pages, originals):
    maker = pages["maker"]
    draw_events = read_history(db)
    assert len(draw_events) == 21 == len({row[6] for row in draw_events})
    assert [(row[1], row[2]) for row in draw_events if row[3] == "rfi"] == [
        ("ask", "A"), ("answer", "A"), ("close", "A")]
    current_files = stored_files(db)
    assert len(current_files) == 4
    for rev in ("A", "B"):
        download(maker, originals, rev)
    expect(maker.locator("#history article")).to_have_count(len(draw_events))
    for _, action, rev, doc, actor, _, receipt, *_ in draw_events:
        node = maker.locator(f'#history article[data-receipt="{receipt}"]')
        expect(node).to_have_attribute("data-action", action)
        expect(node).to_have_attribute("data-rev", rev)
        expect(node).to_have_attribute("data-doc", doc)
        expect(node).to_contain_text(actor)
    expect(maker.locator("#history")).to_contain_text(QUESTION)
    expect(maker.locator("#history")).to_contain_text(ANSWER)
    for action, fmt in (("ask", "pdf"), ("answer", "dwg")):
        link = maker.locator(f'#history article[data-action="{action}"] a')
        with maker.expect_download() as attachment:
            link.click()
        assert attachment.value.path().read_bytes() == originals["A", fmt]
    print("PASS RFI question and answer links still return A after B")
    field = pages["field"]
    assert db.execute("UPDATE draw_access SET enabled=false WHERE actor='field' AND project='P'").rowcount == 1
    replay_distribution(db, pages["issuer"], "B", 403)
    file_denied(field, "B")
    assert field.goto("/P/").status == 403
    assert read_history(db) == draw_events and stored_files(db) == current_files
    print("PASS retained A RFI through B, 21 receipts, four originals, field withdrawal and archive isolation")


def journey(browser, db):
    originals = samples()
    pages = {actor: login(browser, actor) for actor in ROLES}
    assert read_history(db) == [] and stored_files(db) == []
    outsider, maker = pages["outsider"], pages["maker"]
    assert outsider.goto("/P/").status == 403
    expect(maker.locator("html")).to_have_attribute("lang", "ar")
    expect(maker.locator("html")).to_have_attribute("dir", "rtl")
    expect(maker.locator("body")).to_contain_text("ARC")
    expect(maker.locator("body")).to_contain_text("ENG")
    expect(maker.locator("#w2rules")).to_contain_text("لا يُشترط")
    for problem in ("missing", "mixed", "changed"):
        upload(db, maker, originals, "A", problem)
    print("PASS two packages, W2 unconditional, missing/changed/mixed pairs refused without writes")
    draw(db, pages, originals, "A")
    original_pair = stored_files(db)
    file_denied(outsider, "A")
    question(db, pages)
    prerequisites(db, pages)
    assert stored_files(db) == original_pair
    draw(db, pages, originals, "B")
    step(db, pages, "maker", "close", "A", "rfi")
    check_status(maker, "B")
    assert stored_files(db)[:2] == original_pair
    verify_archive(db, pages, originals)


if __name__ == "__main__":
    if not __debug__ or not C08_SETUP or not re.fullmatch(r"http://127\.0\.0\.1:\d+", URL):
        raise SystemExit("Use the isolated runner with assertions enabled")
    with connect() as observer, sync_playwright() as driver:
        with driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"],
            env={k: os.environ[k] for k in ("HOME", "PATH", "XDG_DATA_HOME", "LANG") if k in os.environ},
        ) as chromium:
            print("Arabic Chromium", chromium.version, "PostgreSQL", observer.info.server_version,
                  observer.info.dbname)
            journey(chromium, observer)
