"""Private C10-03 URLconf. No product URLs, user data, or publication transitions."""
import hashlib
import hmac
import os
import time
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.wsgi import get_wsgi_application

if os.environ.get("DJANGO_SETTINGS_MODULE") != "config.c10_03_lab_settings":
    raise ImproperlyConfigured("Disposable lab only")

application = get_wsgi_application()

from django.contrib.auth import authenticate, login, logout, user_logged_in
from django.db import connection, transaction
from django.http import HttpResponse, HttpResponseForbidden, HttpResponseRedirect
from django.middleware.csrf import get_token
from django.urls import path, re_path
from django.utils.html import format_html
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from psycopg import sql

from .private_png import TRUSTED, inspect_png, private_path, verified

# The lab records logins in the append-only decision table, not in auth_user.
user_logged_in.disconnect(dispatch_uid="update_last_login")


def seed():
    from tests.staging_progress_attachment_fixtures import PNG_FIXTURES

    if not settings.C03_SETUP:
        raise ImproperlyConfigured("Seed connection required")
    payload = PNG_FIXTURES["A-01"][0]
    if inspect_png(payload, "image/png") != "safe":
        raise ImproperlyConfigured("Fixture outside positive list")
    private_path(1).parent.mkdir(mode=0o700)
    with transaction.atomic(), connection.cursor() as db:
        db.execute(sql.SQL("CREATE ROLE c03_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["C03_WEB_PASSWORD"])))
        db.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(
            sql.Identifier(settings.DATABASES["default"]["NAME"])))
        db.execute(Path("tests/fixtures/c10_03.sql").read_text())
        for key, project, revision, released in [(1, "A", 1, True), (2, "B", 1, True), (3, "A", 2, False)]:
            private_path(key).write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            db.execute("INSERT INTO c03_file VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                       [key, project, revision, released, digest, inspect_png(payload, "image/png"),
                        project, revision, digest])


def record(db, actor, action, allowed, reason, resource=None, revision=None):
    db.execute("""INSERT INTO c03_audit(actor,action,resource,revision,allowed,reason)
                  VALUES (%s,%s,%s,%s,%s,%s)""",
               [actor, action, resource, revision, allowed, reason])


def consume(db, actor, value):
    if not (len(value) == 6 and value.isascii() and value.isdecimal()):
        return False
    key = hmac.digest(bytes.fromhex(os.environ["C03_KEY"]), actor.encode(), "sha256")
    tick = int(time.time()) // 30
    mac = hmac.digest(key, tick.to_bytes(8, "big"), "sha1")
    offset = mac[-1] & 15
    number = int.from_bytes(mac[offset:offset+4], "big") & 0x7fffffff
    if not hmac.compare_digest(value, f"{number % 1000000:06d}"):
        return False
    db.execute("""INSERT INTO c03_used VALUES (%s,%s) ON CONFLICT (username)
                  DO UPDATE SET tick=excluded.tick WHERE c03_used.tick < excluded.tick
                  RETURNING tick""", [actor, tick])
    return db.fetchone() is not None


def page(title, content):
    return HttpResponse(format_html(
        '<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><title>{}</title>'
        '<style>body{{font:18px/1.8 sans-serif;background:#eff6f6;color:#123940}}'
        'main{{max-width:30em;margin:6vh auto;background:white;padding:2em;border-radius:16px}}'
        'input,button{{display:block;font:inherit;padding:.3em .8em;border:1px solid #829999;'
        'border-radius:6px;margin-bottom:1em}}button{{background:#075e57;color:white}}'
        'a{{color:#075e57}}</style><main>مختبر النهضة · حسابات تجريبية<h1>{}</h1>{}</main></html>',
        title, title, content))


def deny():
    return HttpResponseForbidden("الوصول غير متاح")


@never_cache
@require_http_methods(["GET", "POST"])
@transaction.atomic
def sign_in(request):
    if request.method == "GET":
        return page("تسجيل الدخول", format_html(
            '<form method="post"><input type="hidden" name="csrfmiddlewaretoken" value="{}">'
            '<label>اسم الحساب<input name="username" required></label>'
            '<label>كلمة المرور<input type="password" name="password" required></label>'
            '<label>رمز التحقق للحساب المفعّل<input name="otp" type="password" inputmode="numeric"></label>'
            '<button>دخول</button></form>', get_token(request)))
    user = authenticate(request, username=request.POST.get("username", ""),
                        password=request.POST.get("password", ""))
    with connection.cursor() as db:
        actor = user.username if user else None
        db.execute("""SELECT i.kind,i.mfa,i.epoch FROM c03_identity i
                      JOIN auth_user u USING(username)
                      WHERE username=%s AND u.is_active AND u.password=%s""",
                   [actor, user.password if user else None])
        policy = db.fetchone()
        if not policy:
            record(db, actor, "login", False, "identity")
            return deny()
        kind, opted, epoch = policy
        required = opted or kind in ("manager", "sensitive")
        if required and not consume(db, actor, request.POST.get("otp", "")):
            record(db, actor, "login", False, "factor")
            return deny()
        request.session.flush()
        login(request, user)
        request.session["epoch"] = epoch
        record(db, actor, "login", True, "mfa" if required else "password")
    return HttpResponseRedirect("/")


@never_cache
@require_POST
@transaction.atomic
def sign_out(request):
    with connection.cursor() as db:
        record(db, request.user.get_username() or None, "logout", True, "exit")
        logout(request)
    return HttpResponseRedirect("/login/")


@never_cache
@require_GET
@transaction.atomic
def access(request, key=None):
    if key is not None:
        key = int(key)
    action = "list" if key is None else "download"
    actor = request.user.get_username() or None
    with connection.cursor() as db:
        # Identity epoch and live grants/publication share one PostgreSQL statement snapshot.
        db.execute("""
            SELECT i.epoch, permitted.id, permitted.revision, permitted.download,
                   permitted.project, permitted.checked
            FROM c03_identity i JOIN auth_user u USING(username)
            LEFT JOIN (
                SELECT g.username,f.id,f.revision,g.download,g.project,
                       (f.verdict='safe' AND f.checked_project=f.project
                        AND f.checked_revision=f.revision AND f.digest=f.checked_digest
                        AND f.digest=%s) AS checked
                FROM c03_grant g JOIN c03_file f USING(project)
                WHERE g.active AND f.published AND (%s::integer IS NULL OR f.id=%s)
            ) permitted ON permitted.username=i.username
            WHERE i.username=%s AND u.is_active ORDER BY permitted.id
        """, [TRUSTED, key, key, actor])
        rows = db.fetchall()
        if not rows or request.session.get("epoch") != rows[0][0]:
            record(db, actor, action, False, "session", key)
            request.session.flush()
            return deny()
        if key is not None:
            _, file_id, revision, download, _, checked = rows[0]
            if not file_id or not download or not checked:
                record(db, actor, action, False, "scope" if not download else "check", key, revision)
                return deny()
            data = verified(file_id)
            if data is None:
                record(db, actor, action, False, "content", key, revision)
                return deny()
            record(db, actor, action, True, "verified", file_id, revision)
            return HttpResponse(data, content_type="image/png", headers={
                "Content-Disposition": 'attachment; filename="sample.png"'})
        if not rows[0][1]:
            record(db, actor, action, False, "scope")
            return deny()
        content = format_html('<form method="post" action="/logout/">'
                              '<input type="hidden" name="csrfmiddlewaretoken" value="{}">'
                              '<button>خروج</button></form>', get_token(request))
        for _, file_id, revision, download, project, checked in rows:
            label = "عرض فقط" if not download else "غير متاح"
            if download and checked and verified(file_id):
                label = format_html('<a href="/file/{}/">تنزيل المرفق</a>', file_id)
            content = format_html('{}<p>مشروع {} · إصدار {} · {}</p>', content, project, revision, label)
        record(db, actor, action, True, "scope")
        return page("الملفات الخاصة", content)


urlpatterns = [path("login/", sign_in), path("logout/", sign_out),
               path("", access), re_path(r"^file/(?P<key>[1-9][0-9]{0,8})/$", access)]
