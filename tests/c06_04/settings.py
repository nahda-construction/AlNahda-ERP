"""Django settings restricted to a commissioned C06-04 loopback cluster."""

import os
import re
from pathlib import Path

import psycopg
from django.core.exceptions import ImproperlyConfigured


def isolated_database():
    try:
        name = os.environ["POSTGRES_DB"]
        host = os.environ["POSTGRES_HOST"]
        port = int(os.environ["POSTGRES_PORT"])
        role = os.environ["POSTGRES_USER"]
        password = os.environ["POSTGRES_PASSWORD"]
        setup = os.environ["C604_SETUP"]
        suffix = re.fullmatch(r"erp_c604_([0-9a-f]{12})", name)
        expected_role = {"1": "erp_synthetic", "0": "c604_web"}.get(setup)
        if not (suffix and host == "127.0.0.1" and 0 < port <= 65535 and role == expected_role):
            raise ValueError("Invalid cluster configuration")
        with psycopg.connect(
            host=host, port=port, dbname=name, user=role, password=password, connect_timeout=3
        ) as connection:
            cluster = connection.execute(
                """
                SELECT current_database(), current_user, session_user,
                       host(inet_server_addr()), inet_server_port(),
                       current_setting('server_version_num')::integer / 10000,
                       current_setting('cluster_name')
                """
            ).fetchone()
            if cluster != (name, role, role, host, port, 18, f"nahda-c604-{suffix[1]}"):
                raise ValueError("Cluster identity mismatch")
            if setup == "0":
                restricted = connection.execute(
                    """
                    SELECT d.datdba <> r.oid
                           AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb
                                    OR r.rolreplication OR r.rolbypassrls OR r.rolinherit)
                           AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid)
                           AND NOT has_schema_privilege('public', 'CREATE')
                           AND NOT has_database_privilege(d.oid, 'CREATE,TEMP')
                           AND NOT EXISTS (
                               SELECT FROM pg_class t
                               WHERE t.relkind IN ('r', 'v', 'p', 'm', 'f')
                                 AND t.relnamespace = 'public'::regnamespace
                                 AND (
                                     has_table_privilege(t.oid, 'TRUNCATE')
                                     OR (t.relname <> 'django_session'
                                         AND has_any_column_privilege(t.oid, 'UPDATE'))
                                     OR (t.relname NOT IN ('django_session','c604_match')
                                         AND has_table_privilege(t.oid, 'DELETE'))
                                     OR (t.relname NOT IN ('django_session','c604_revision',
                                              'c604_archive','c604_match','c604_event')
                                         AND has_any_column_privilege(t.oid, 'INSERT'))
                                 )
                           )
                    FROM pg_database d JOIN pg_roles r ON r.rolname = current_user
                    WHERE d.datname = current_database()
                    """
                ).fetchone()
                if restricted != (True,):
                    raise ValueError("Web role is not restricted")
    except (KeyError, ValueError, psycopg.Error) as error:
        raise ImproperlyConfigured("C06-04 requires its isolated PostgreSQL 18 cluster") from error
    return setup == "1", {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": name,
        "HOST": host,
        "PORT": port,
        "USER": role,
        "PASSWORD": password,
        "OPTIONS": {"connect_timeout": 3},
    }


C604_SETUP, database = isolated_database()
DATABASES = {"default": database}
SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = False
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
ROOT_URLCONF = "tests.c06_04.web"
LOGIN_URL = "c604-login"
LOGIN_REDIRECT_URL = "c604-index"
LOGOUT_REDIRECT_URL = "c604-login"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
INSTALLED_APPS = ["django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "tests.c06_04.web.require_loopback",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [Path(__file__).parent],
    }
]
FILE_UPLOAD_HANDLERS = [
    "tests.c06_04.web.LimitArtifactUpload",
    "django.core.files.uploadhandler.MemoryFileUploadHandler",
]
C604_ARTIFACT_MAX_BYTES = 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = C604_ARTIFACT_MAX_BYTES + 16 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 16 * 1024
DATA_UPLOAD_MAX_NUMBER_FILES = 1
SECURE_CONTENT_TYPE_NOSNIFF = True
LANGUAGE_CODE = "ar"
TIME_ZONE = "Africa/Cairo"
USE_TZ = True

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False}},
}
