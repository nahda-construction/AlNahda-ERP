"""Acceptance of the existing S1-11 API. No application routes or settings added."""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import socket
import ssl
import subprocess
import sys
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import django
from django.core.management import call_command
from django.db import connection
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_pilot_browser_acceptance import runtime_connection

STAFF = "integration.localhost"
OWNER = "owner-integration.localhost"
DOCS = "/api/v1/docs/"
SCHEMA = "/api/v1/openapi.json"
PROJECTS = "/api/v1/projects/"


def prepare():
    from django.conf import settings
    from apps.access_control.services import grant_project_access
    from apps.projects.models import Project
    from tests.test_s1_05_http import access_permission, make_employee, make_grantor

    db = settings.DATABASES["default"]
    name = db["NAME"]
    assert re.fullmatch("erp_api_[a-f0-9]{12}", name) and db["HOST"] == "127.0.0.1"
    with connection.cursor() as c:
        c.execute("""SELECT current_database(),pg_get_userbyid(datdba),host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::int/10000,current_setting('cluster_name'),
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        assert c.fetchone() == (name, "erp_synthetic", "127.0.0.1", int(db["PORT"]), 18, "c10-api-"+name[-12:], 0)
    print("Fresh PG", connection.pg_version, name, db["PORT"])
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    f = SimpleNamespace(project=Project.objects.get(code="DEMO-A"), password=token_hex(24),
                        grantor=make_grantor(), docs=access_permission("view_internal_api_docs"))
    for key, role in (("operator", "OPERATOR"), ("manager", "MANAGER"), ("viewer", "VIEWER"), ("author", None)):
        user = make_employee("integration-"+key)
        user.set_password(f.password)
        user.save(update_fields=["password"])
        if key in ("operator", "author", "viewer"):
            user.user_permissions.add(f.docs)
        if role:
            membership = grant_project_access(actor=f.grantor, user=user, project=f.project, role=role)
            setattr(f, key+"_membership", membership)
        setattr(f, key, user)
    password = token_hex(24)
    with connection.cursor() as c:
        c.execute(sql.SQL("CREATE ROLE api_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(password)))
    subprocess.run([str(Path(os.environ["PG_BIN"])/"psql"), "-Xq", "-v", "runtime_role=api_web",
                    "-h", db["HOST"], "-p", str(db["PORT"]), "-U", db["USER"], "-d", name,
                    "-f", "ops/postgres/s1_05_runtime_grants.sql"], check=True,
                   env=os.environ | {"PGPASSWORD": db["PASSWORD"]}, stdout=subprocess.DEVNULL)
    f.db = db
    with runtime_connection(db, "api_web", password) as web:
        assert web.execute("""SELECT current_user,rolsuper,pg_has_role(current_user,datdba,'MEMBER'),
            has_table_privilege('test_transactions_auditevent','UPDATE,DELETE'),
            has_table_privilege('accounting_ledgerposting','INSERT')
            FROM pg_roles, pg_database WHERE datname=current_database() AND rolname=current_user
        """).fetchone() == ("api_web", False, False, False, False)
    f.env = {k: os.environ[k] for k in ("PATH", "TMPDIR", "DJANGO_SECRET_KEY", "POSTGRES_HOST",
             "POSTGRES_PORT", "POSTGRES_DB", "ERP_PRIVATE_ROOT", "LD_LIBRARY_PATH") if k in os.environ}
    f.env.update(POSTGRES_USER="api_web", POSTGRES_PASSWORD=password,
                 DJANGO_SETTINGS_MODULE="config.staging_settings", ERP_STAGING_INTERNAL_HOST=STAFF,
                 ERP_STAGING_OWNER_HOST=OWNER, PYTHONDONTWRITEBYTECODE="1")
    return f


@contextmanager
def serve(f):
    root = Path(f.env["ERP_PRIVATE_ROOT"]).parent
    key, cert = root/"tls.key", root/"tls.crt"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-subj", "/CN="+STAFF, "-keyout", key, "-out", cert], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    command = [sys.executable, "-m", "gunicorn", "--no-control-socket", "--bind", f"127.0.0.1:{port}",
               "--certfile", cert, "--keyfile", key, "config.wsgi"]
    pub = subprocess.check_output(["openssl", "x509", "-in", cert, "-pubkey", "-noout"])
    der = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=pub)
    f.pin = b64encode(sha256(der).digest()).decode()
    with subprocess.Popen(command, env=f.env) as server:
        try:
            deadline = monotonic()+25
            context = ssl.create_default_context(cafile=str(cert))
            context.check_hostname = False  # loopback IP, ephemeral pinned lab certificate
            while True:
                client = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=2)
                try:
                    client.request("GET", "/healthz/", headers={"Host": STAFF})
                    assert client.getresponse().status == 200
                    break
                except OSError:
                    if server.poll() is not None or monotonic() >= deadline:
                        raise
                    sleep(.15)
                finally:
                    client.close()
            yield f"https://{STAFF}:{port}", f"https://{OWNER}:{port}"
        finally:
            server.terminate()
            server.wait(timeout=10)


def fetch(page, path, expected=200, payload=None, key=None):
    status, cache, result = page.evaluate("""async ([path, payload, key]) => {
        const options = payload ? {method:'POST', body:JSON.stringify(payload), headers:{
            'Content-Type':'application/json','Idempotency-Key':key,
            'X-CSRFToken':document.querySelector('[name=csrfmiddlewaretoken]').value
        }} : {};
        const response = await fetch(path, options);
        return [response.status,response.headers.get('Cache-Control'),await response.json()];
    }""", [path, payload, str(key)])
    assert status == expected and {"private", "no-store"} <= set(cache.split(", ")), (path, status, cache)
    if expected >= 400:
        assert result["code"] == {401:"authentication_required", 403:"forbidden", 404:"not_found",
                                  409:"conflict", 422:"validation_error"}[expected]
        UUID(result["correlation_id"])
    return result


def document(page, origin):
    with page.expect_response(origin+SCHEMA) as response:
        assert page.goto(origin+DOCS).status == 200
    expect(page.locator(".opblock")).to_have_count(4)
    spec = response.value.json()
    assert spec["openapi"].startswith("3.") and spec["info"]["version"] == "1.0"
    base = PROJECTS+"{project_id}/"
    collection = base+"test-transactions/"
    paths = spec["paths"]
    expected = {PROJECTS: "get", base+"work-nodes/": "get",
                collection: "post", collection+"{transaction_id}/": "get"}
    assert set(paths) == set(expected)
    for path, method in expected.items():
        assert set(paths[path]) == {method}
        op = paths[path][method]
        scheme, = op["security"][0]
        security = spec["components"]["securitySchemes"][scheme]
        assert security["in"] == "cookie" and security["name"] == "sessionid"
        good = op["responses"]["201" if method == "post" else "200"]
        model = "ProjectPage" if path == PROJECTS else "WorkNodePage" if "work-nodes" in path else "TransactionDetail"
        assert good["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/"+model
        assert set(op["responses"]) == ({"201","409"} if method == "post" else {"200"}) | {"401","403","404","422"}
    create = paths[collection]["post"]
    assert any(p["in"] == "header" and p["name"] == "Idempotency-Key" and p["required"]
               and p["schema"]["format"] == "uuid" for p in create["parameters"])
    assert create["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("/DraftInput")
    schemas = spec["components"]["schemas"]
    lines = schemas["DraftInput"]["properties"]["lines"]
    assert (lines["minItems"], lines["maxItems"]) == (1, 100)
    assert all(schemas["DraftLineInput"]["properties"][k]["type"] == "string" for k in ("qty", "unit_price"))
    assert set(schemas["TransactionDetail"]["properties"]) == {
        "id", "reference", "status", "title", "lines", "total", "created_at", "attachment_ids"}
    assets = page.locator("script[src],link[href]").evaluate_all("els=>els.map(e=>e.src||e.href)")
    assert assets and all(a.startswith(origin+DOCS+"assets/") for a in assets)
    print("PASS local Swagger, OpenAPI", spec["openapi"], "4 operations", len(assets), "assets")
    return [DOCS, SCHEMA, *(urlsplit(a).path for a in assets)]


def fixture_change(f, kind):
    """Separate setup connection. Neither privilege change is available through the API."""
    from apps.access_control.services import revoke_project_access

    try:
        if kind == "docs":
            f.operator.user_permissions.remove(f.docs)
        else:
            assert kind in ("operator", "viewer")
            membership = getattr(f, kind+"_membership")
            revoke_project_access(actor=f.grantor, membership_id=membership.pk)
    finally:
        connection.close()


def snapshot(db):
    return tuple(db.execute(sql.SQL("SELECT xmin::text,to_jsonb(t) FROM {} t ORDER BY id").format(
        sql.Identifier("test_transactions_"+table))).fetchall() for table in (
            "testtransaction", "testtransactionline", "idempotencyrecord", "auditevent", "attachment"))


def verify(db, f, node, key, payload, result):
    rows = snapshot(db)
    assert tuple(map(len, rows)) == (1, 1, 1, 1, 0)
    doc, line, receipt, event = [items[0][1] for items in rows[:4]]
    assert all(item["project_id"] == str(f.project.pk) for item in (doc, line, receipt, event))
    assert doc["id"] == result["id"] == line["transaction_id"] == receipt["test_transaction_id"] == event["test_transaction_id"]
    assert doc["document_no"] == result["reference"] and doc["title"] == payload["title"]
    assert doc["created_by_id"] == f.operator.pk == event["actor_id"] == receipt["actor_id"]
    assert event["event_type"] == "CREATED" and event["next_state"] == doc["status"] == result["status"] == "DRAFT"
    assert receipt["operation"] == "CREATE_TEST_DRAFT" and receipt["key"] == str(key)
    assert receipt["status"] == "COMPLETED" and receipt["response_status"] == 201 and receipt["response_body"] == result
    assert result["attachment_ids"] == [] and result["total"] == "37.04"
    assert line["work_node_id"] == node and line["line_no"] == 1
    assert db.execute("""SELECT qty,unit_price,amount FROM test_transactions_testtransactionline
        WHERE transaction_id=%s""", [doc["id"]]).fetchone() == (Decimal("3"), Decimal("12.345"), Decimal("37.04"))
    assert result["lines"] == [dict(line_no=1, work_node_id=node, description="API-04", qty="3.0000",
                                    unit_price="12.3450", amount="37.04")]
    canonical = dict(project_id=str(f.project.pk), title=payload["title"], attachment=None,
                     lines=[dict(work_node=node, description="API-04", qty="3.0000", unit_price="12.3450")])
    digest = sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert receipt["payload_sha256"] == digest
    print("PASS attributed", doc["id"], result["reference"], "receipt", receipt["id"],
          "created", event["correlation_id"], "SHA256", digest)
    return rows


def journey(browser, f, origin, owner, db, setup):
    outside = []

    def local(route):
        if urlsplit(route.request.url).netloc not in (urlsplit(origin).netloc, urlsplit(owner).netloc):
            outside.append(urlsplit(route.request.url).hostname)
            return route.abort()
        route.continue_()

    def staff(user):
        page = browser.new_context(service_workers="block").new_page()
        page.context.route("**/*", local)
        page.set_default_timeout(9000)
        assert page.goto(origin+"/employees/login/").status == 200
        fetch(page, PROJECTS, 401)
        page.locator("[name=username]").fill(user.username)
        page.locator("[name=password]").fill(f.password)
        page.locator("button[type=submit]").click()
        expect(page).to_have_url(origin+"/employees/projects/")
        return page

    operator, author, viewer, manager = [staff(user) for user in (f.operator, f.author, f.viewer, f.manager)]
    paths = document(operator, origin)
    operator.goto(origin+"/employees/projects/")
    assert not fetch(author, PROJECTS)["items"]

    def check(page, path, status):
        result, cache = page.evaluate("""async path=>{
            const r=await fetch(path);
            return [r.status,r.headers.get('Cache-Control')];
        }""", path)
        assert result == status and {"private","no-store"} <= set(cache.split(", ")), (path, result, cache)

    for path in paths:
        check(author, path, 200)
        check(manager, path, 403)
        check(viewer, path, 200)
    guest = browser.new_page()
    guest.context.route("**/*", local)
    for path in paths + [PROJECTS]:
        assert guest.goto(owner+path).status == 404

    def session():
        return next(c["value"] for c in operator.context.cookies() if c["name"] == "sessionid")

    initial = session()
    setup.submit(fixture_change, f, "docs").result()
    for path in paths:
        check(operator, path, 403)
    project, = fetch(operator, PROJECTS)["items"]
    assert project["id"] == str(f.project.pk)
    prefix = PROJECTS + project["id"] + "/"
    nodes = prefix+"work-nodes/"
    node, = fetch(operator, nodes+"?type=ITEM")["items"]
    scope, = fetch(operator, nodes+"?type=SCOPE")["items"]
    assert node["code"] == "A-ITEM" and node["parent_id"] == scope["id"]
    create = prefix+"test-transactions/"
    line = dict(work_node_id=node["id"], description="API-04", qty="3", unit_price="12.345")
    payload = dict(title="تكامل اصطناعي 04", lines=[line])
    key = uuid4()
    fetch(author, create, 404, payload, uuid4())
    fetch(viewer, create, 403, payload, uuid4())
    fetch(operator, create, 422, payload | {"lines": [line | {"work_node_id": scope["id"]}]}, uuid4())
    assert not any(snapshot(db))
    print("PASS docs withdrawal independent of use, viewer, docs only, owner, non-execution scope, no effects")

    result = fetch(operator, create, 201, payload, key)
    original = verify(db, f, node["id"], key, payload, result)
    detail = create+result["id"]+"/"
    assert fetch(viewer, detail) == result
    manager.get_by_role("link", name=re.compile("DEMO-A")).click()
    manager.get_by_role("link", name=re.compile(result["reference"])).click()
    expect(manager.locator("h1")).to_have_text(payload["title"])
    manager.locator("form[action$='/approve/'] button").click()
    expect(manager.locator("main")).to_contain_text("معتمدة")
    live = fetch(operator, detail)
    assert live == result | {"status": "APPROVED"}
    after = snapshot(db)
    assert tuple(map(len, after)) == (1, 1, 1, 2, 0)
    assert original[1:3] == after[1:3] and original[3] == after[3][:1]
    approval = after[3][1][1]
    assert approval["actor_id"] == f.manager.pk and approval["event_type"] == "APPROVED"
    assert approval["test_transaction_id"] == result["id"] and approval["project_id"] == project["id"]
    assert fetch(operator, create, 201, payload, key) == result
    fetch(operator, create, 409, payload | {"title":"عنوان آخر"}, key)
    assert snapshot(db) == after
    print("PASS manager web APPROVED", approval["correlation_id"], "current GET APPROVED, replay 201 DRAFT, conflict 409")

    setup.submit(fixture_change, f, "viewer").result()
    fetch(viewer, detail, 404)
    for path in paths:
        check(viewer, path, 200)
    print("PASS viewer project withdrawn, OpenAPI and local assets retained")
    setup.submit(fixture_change, f, "operator").result()
    assert not fetch(operator, PROJECTS)["items"]
    for path in (nodes, detail):
        fetch(operator, path, 404)
    fetch(operator, create, 404, payload, key)
    assert db.execute("""SELECT count(*) FROM access_control_projectaccessevent WHERE membership_id=%s
        AND actor_id=%s AND event_type='REVOKED'""", [f.operator_membership.pk, f.grantor.pk]).fetchone() == (1,)
    assert session() == initial and fetch(manager, detail) == live
    assert snapshot(db) == after and not outside
    assert not any(p.is_file() for p in Path(f.env["ERP_PRIVATE_ROOT"]).rglob("*"))
    print("PASS same session revoked, manager history intact, one document/line/receipt, two audit events, no file")


def run():
    django.setup()
    f = prepare()
    with (runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, ThreadPoolExecutor(1) as setup,
          serve(f) as (origin, owner), sync_playwright() as driver):
        db.autocommit = True
        browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=["--ignore-certificate-errors-spki-list="+f.pin, f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", browser.version)
        journey(browser, f, origin, owner, db, setup)
        browser.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    run()
