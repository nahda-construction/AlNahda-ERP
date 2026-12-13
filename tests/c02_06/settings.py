"""Only the throwaway C02-06 runner uses these settings."""
import os
import re
from pathlib import Path

import psycopg
from django.core.exceptions import ImproperlyConfigured

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
ALLOWED_HOSTS = ["127.0.0.1"]
ROOT_URLCONF = "tests.c02_06.web"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [Path(__file__).resolve().parent],
}]
INSTALLED_APPS = ["django.contrib." + app for app in ("contenttypes", "auth", "sessions")]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Strict"
LANGUAGE_CODE = "ar"
RETURNS_SETUP = os.environ["RETURNS_SETUP"] == "1"
db = dict(HOST=os.environ["POSTGRES_HOST"], PORT=os.environ["POSTGRES_PORT"],
          NAME=os.environ["POSTGRES_DB"], USER=os.environ["POSTGRES_USER"],
          PASSWORD=os.environ["POSTGRES_PASSWORD"])
if not (db["HOST"] == "127.0.0.1" and re.fullmatch("erp_returns_[a-f0-9]{12}", db["NAME"])
        and db["PORT"].isdigit() and 1024 <= int(db["PORT"]) <= 65535
        and db["USER"] == ("erp_synthetic" if RETURNS_SETUP else "returns_web")):
    raise ImproperlyConfigured("Expected disposable C02-06 database")
with psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"],
                     user=db["USER"], password=db["PASSWORD"]) as conn:
    if not conn.execute("""
        SELECT current_database()=%s AND current_user=session_user AND session_user=%s
          AND inet_server_port()=%s AND host(inet_server_addr())='127.0.0.1'
          AND current_setting('cluster_name')='nahda-returns-'||right(current_database(),12)
          AND current_setting('server_version_num')::int/10000=18
          AND (%s OR (d.datdba<>r.oid AND NOT (rolsuper OR rolcreaterole OR rolcreatedb
                     OR rolreplication OR rolbypassrls OR rolinherit)
                     AND NOT has_database_privilege(d.oid,'CREATE,TEMP')
                     AND NOT has_schema_privilege('public','CREATE')
                     AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)))
        FROM pg_roles r, pg_database d WHERE r.rolname=current_user AND d.datname=current_database()
    """, (db["NAME"], db["USER"], int(db["PORT"]), RETURNS_SETUP)).fetchone()[0]:
        raise ImproperlyConfigured("Unexpected database or role")
DATABASES = {"default": dict(db, ENGINE="django.db.backends.postgresql")}
