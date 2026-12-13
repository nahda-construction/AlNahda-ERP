"""C04-03. Two real browser contexts on the same disposable signed progress fixture."""
from hashlib import sha256
import os
import re
from secrets import token_hex
from types import SimpleNamespace

import django
from django.core import signing
from django.core.management import call_command
from django.db import connection
from playwright.sync_api import expect, sync_playwright

from tests.c04a_owner_two_origins_browser import owner_login
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import OWNER, STAFF, PNG_FIXTURES, provision, staging
from tests.staging_progress_owner_current import fetch
from tests.staging_progress_owner_lifecycle import queued_exports
from tests.staging_progress_owner_pdf import check_pdf, probe_pdf_printer
from tests.staging_progress_owner_xlsx import inspect_workbook


def setup():
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from apps.progress_reports import models as progress
    from apps.projects.models import Project, WorkNode

    db = settings.DATABASES["default"]
    name = db["NAME"]
    assert db["HOST"] == "127.0.0.1" and re.fullmatch(r"erp_progress_stage_[a-f0-9]{12}", name)
    with connection.cursor() as cur:
        cur.execute("""SELECT oid,current_database(),pg_get_userbyid(datdba),host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::int,current_setting('cluster_name'),
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        oid, database, owner, host, port, pg, cluster, count = cur.fetchone()
    assert (database, owner, host, port, pg//10000, cluster, count) == (
        name, db["USER"], "127.0.0.1", 5432, 18, "c04c-"+name[-12:], 0)
    print("Fresh PG", pg, cluster, "OID", oid, "loopback, empty")
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    staff = Group.objects.get_or_create(name="ERP_EMPLOYEE")[0]
    f = SimpleNamespace(db=db, pw=token_hex(20), users={}, assignments={}, images={},
                        role="erp_progress_"+token_hex(5), secret=token_hex(22))
    duties = dict(author=None, reviewer=progress.SyntheticReviewer,
                  manager=progress.SyntheticApprovalEntitlement,
                  publisher=progress.SyntheticPublicationEntitlement,
                  withdraw=progress.SyntheticOwnerWithdrawalEntitlement)
    for duty in (*duties, "A", "B"):
        user = f.users[duty] = get_user_model().objects.create_user(username="syn-"+duty, password=f.pw)
        if duty in duties:
            user.groups.add(staff)
    for letter in ("A", "B"):
        project = Project.objects.get(code="DEMO-"+letter)
        node = WorkNode.objects.create(project=project, parent=WorkNode.objects.get(
            project=project, code=letter+"-SCOPE"), parent_type="SCOPE", node_type="ITEM",
            code="SYN-PORTAL-"+letter, name="داخلي")
        progress.SyntheticOwnerProjectGrant.objects.create(owner=f.users[letter], project=project)
        for duty, entitlement in duties.items():
            assigned = progress.SyntheticAssignment.objects.create(project=project, item=node, employee=f.users[duty])
            if entitlement:
                entitlement.objects.create(assignment=assigned)
            else:
                f.assignments[letter] = assigned.pk
        for code, (payload, digest) in PNG_FIXTURES.items():
            if code.startswith(letter):
                assert sha256(payload).hexdigest() == digest
                f.images[code] = progress.SyntheticFixtureImage.objects.create(
                    project=project, fixture_code=code, payload=payload).pk
    provision(db, f.role, f.secret)
    key = token_hex(48)
    scope = signing.dumps(dict(name=name, role=f.role, oid=oid), key=key, salt="erp.progress-drafts.synthetic")
    f.env = dict(DJANGO_SETTINGS_MODULE="tests.c04_03_portal.settings", DJANGO_SECRET_KEY=key,
                 ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER,
                 ERP_STAGING_PROGRESS_REPORTS="1", ERP_STAGING_PROGRESS_OWNER_PROJECTION="1",
                 POSTGRES_USER=f.role, POSTGRES_PASSWORD=f.secret, ERP_STAGING_PROGRESS_SCOPE=scope,
                 GUNICORN_CMD_ARGS="--workers 4")
    connection.close()
    return f


LABELS = {"A1": ("الأساسات", "الحفر"), "A2": ("الأعمدة", "الخرسانة"), "B1": ("الأسوار", "الطوب")}
PRIVATE = ["داخلي", "محجوب", "DEMO-A", "DEMO-B", "SYN-PORTAL", "2026-01-10"]


def publish(f, label, prior=None):
    """Fixture transitions via the restricted progress role and existing #82/#83 operations."""
    def step(query, duty, *args):
        return f.app.execute(query, (f.users[duty].pk, *args)).fetchone()[0]

    fields = ("داخلي "+label, "محجوب "+label)
    if prior:
        step("SELECT public.progress_review_write(%s,%s,'CHANGES_REQUESTED',%s)",
             "reviewer", prior.draft, "تصحيح داخلي")
        draft = step("SELECT public.progress_save_replacement(%s,%s,%s,%s)", "author", prior.draft, *fields)
    else:
        draft = step("SELECT public.progress_save_draft(%s,%s,'2026-01-10','2026-01-15',%s,%s)",
                     "author", f.assignments[label[0]], *fields)
    step("SELECT public.progress_review_write(%s,%s,'SUBMITTED','')", "author", draft)
    step("SELECT public.progress_complete_technical_review(%s,%s)", "reviewer", draft)
    step("SELECT public.progress_record_internal_approval(%s,%s)", "manager", draft)
    step("SELECT public.progress_register_publication(%s,%s)", "publisher", draft)
    title, summary = LABELS[label]
    code = label[0]+"-01"
    if prior:
        key = step("SELECT public.progress_release_owner_v2(%s,%s,%s,%s,NULL)", "publisher", draft, title, summary)
    else:
        key = step("SELECT public.progress_release_owner_projection_images(%s,%s,%s,%s,%s::uuid[])",
                   "publisher", draft, title, summary, [f.images[code]])
    return SimpleNamespace(label=label, title=title, summary=summary, key=key, draft=draft,
                           path=f"/reports/{key}/", image=f.images[code], code=code, inherited=bool(prior))


def clean(response, status=200):
    assert response.status == status and "no-store" in response.headers.get("cache-control", ""), response.status


def denied(page, *paths):
    for path in paths:
        status, cache, filename, _ = fetch(page, path)
        assert status == 404 and "no-store" in cache and not filename, (path, status)


def blocked(page, item):
    denied(page, item.path, item.path+"pdf/", item.path+"xlsx/", item.path+f"images/{item.image}/")


def listing(page, item=None):
    links = page.locator("#results a")
    expect(links).to_have_count(int(item is not None))
    if item:
        expect(links).to_have_text(item.title)
        expect(links).to_have_attribute("href", item.path)
    else:
        expect(page.locator("#results li")).to_have_text("لا توجد تقارير مطابقة.")
    html = page.locator("#results").inner_html()
    assert all(word not in html for word in PRIVATE + [s for _, s in LABELS.values()])


def search(page, query, item=None, revoked=False):
    page.fill("#q", query)
    button = page.locator("#search button")
    with page.expect_response("**/reports/search/") as ticket:
        button.click()
    clean(ticket.value, 404 if revoked else 200)
    expect(button).to_be_enabled()
    if revoked:
        expect(page.locator("#results")).to_have_text("تعذّر عرض التقارير.")
    else:
        listing(page, item)


def download(page, suffix):
    with page.expect_download() as file, page.expect_response("**/"+suffix) as result:
        page.locator(f'a[href$="/{suffix}"]').click()
    clean(result.value)
    return file.value.path().read_bytes()


def visible(f, page, item, other):
    clean(page.goto(f.owner+"/reports/"))
    listing(page, item)
    forbidden = PRIVATE + [str(item.draft), str(other.key)] + [
        word for label, fields in LABELS.items() if label != item.label for word in fields]
    assert all(word not in page.content() for word in forbidden)
    for term in (other.title, item.summary, PRIVATE[0]):
        search(page, term)
    search(page, item.title[1:], item)
    with page.expect_response(f.owner+item.path) as detail:
        page.locator("#results a").click()
    clean(detail.value)
    expect(page.locator("h1")).to_have_text(item.title)
    expect(page.locator("#summary")).to_have_text(item.summary)
    assert all(word not in page.content() for word in forbidden)
    blocked(page, other)
    denied(page, item.path+f"images/{f.images['A-02']}/", item.path+f"images/{other.image}/")
    expect(page.locator("#report_attachments a")).to_have_count(0 if item.inherited else 1)
    if item.inherited:
        denied(page, item.path+f"images/{item.image}/")
    else:
        png = download(page, f"images/{item.image}/")
        assert sha256(png).hexdigest() == PNG_FIXTURES[item.code][1]
    pdf = download(page, "pdf/")
    check_pdf(pdf, expected=[item.title, item.summary], forbidden=forbidden)
    book = download(page, "xlsx/")
    inspect_workbook(book, dict(safe_title=item.title, safe_summary=item.summary), forbidden)
    print(item.label, "title-only search, detail, PNG scope, cross-links, PDF + XLSX verified")


def run():
    if not __debug__:
        raise RuntimeError("Assertions required")
    django.setup()
    f = setup()
    with sync_playwright() as pw, probe_pdf_printer() as printer, \
            runtime_connection(f.db, f.role, f.secret) as app, \
            runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as fixture:
        f.app = app
        app.autocommit = fixture.autocommit = True
        f.browser = pw.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"], args=[
            f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", f.browser.version)
        with staging(f.env | dict(DJANGO_SETTINGS_MODULE="config.staging_settings",
                                  ERP_STAGING_PROGRESS_OWNER_PROJECTION="0")) as (_, owner):
            page = f.browser.new_page(ignore_https_errors=True)
            assert page.goto(owner+"/reports/search/").status == 404
            page.close()
        with staging(f.env | dict(ERP_PRINT_URL=printer["url"],
                                  FLOW_OWNER_LIFECYCLE_BARRIER=str(printer["pause"].parent))) as (f.staff, f.owner):
            journey(f, fixture, printer)
        f.browser.close()


def history(fixture):
    # Observe only. Include row versions to detect even same-value rewrites.
    return fixture.execute("""SELECT p.id, p.xmin::text, v.xmin::text, v.series_id,
        v.parent_projection_id, p.safe_title, p.safe_summary, i.image_id, i.xmin::text
        FROM progress_reports_syntheticownertextprojection p
        JOIN progress_owner_series_version v ON v.projection_id=p.id
        LEFT JOIN progress_reports_syntheticownerattachment i ON i.projection_id=p.id
        ORDER BY p.id""").fetchall()


def journey(f, fixture, printer):
    a, b = owner_login(f, "A"), owner_login(f, "B")
    listing(a)
    listing(b)
    assert a.url.startswith("https://") and b.url.startswith("https://")
    assert a.context != b.context
    a1, b1 = publish(f, "A1"), publish(f, "B1")
    original = history(fixture)
    assert len(original) == 2
    visible(f, a, a1, b1)
    visible(f, b, b1, a1)
    with queued_exports(a, a1.path, printer):
        a2 = publish(f, "A2", a1)
    versions = history(fixture)
    assert len(versions) == 3 and all(row in versions for row in original)
    assert [(row[3], row[4]) for row in versions if row[0] == a2.key] == [(a1.key, a1.key)]
    a.go_back()
    listing(a, a2)
    blocked(a, a1)
    search(a, a1.title)
    visible(f, a, a2, b1)
    blocked(b, a2)
    print("A1 replaced during export, Back refreshed A2 only")
    with queued_exports(a, a2.path, printer):
        f.app.execute("SELECT public.progress_owner_withdraw(%s,%s,%s)",
                      (f.users["withdraw"].pk, a2.key, "سحب داخلي"))
    clean(a.reload(), 404)
    assert a2.title not in a.content() and a2.summary not in a.content()
    blocked(a, a1)
    blocked(a, a2)
    clean(a.goto(f.owner+"/reports/"))
    listing(a)
    visible(f, b, b1, a2)
    print("Withdrawal during export, no A1 revival, B1 unchanged")
    b.go_back()
    listing(b, b1)
    with queued_exports(b, b1.path, printer):
        assert fixture.execute("""UPDATE progress_reports_syntheticownerprojectgrant
            SET active=false WHERE owner_id=%s AND active""", (f.users["B"].pk,)).rowcount == 1
    search(b, b1.title, revoked=True)
    assert b1.title not in b.content() and b1.path not in b.content()
    blocked(b, b1)
    clean(b.reload(), 404)
    assert versions == history(fixture)
    assert dict(fixture.execute("SELECT id,current_projection_id FROM progress_owner_series").fetchall()) == {
        a1.key: None, b1.key: b1.key}
    assert fixture.execute("SELECT projection_id FROM progress_reports_syntheticownerwithdrawal").fetchall() == [
        (a2.key,)]
    print("History intact: three projections, two attachments, A withdrawn once, B pointer unchanged")
    print("Grant revoked during export, same session denied")


if __name__ == "__main__":
    run()
