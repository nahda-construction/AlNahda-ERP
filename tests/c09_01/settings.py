import os
import re
from pathlib import Path

import psycopg

if (
    os.getenv("CRM_LAB") != "1"
    or os.environ["POSTGRES_USER"] != "crm_web"
    or not re.fullmatch("erp_co_[a-f0-9]{12}", os.environ["POSTGRES_DB"])
):
    raise RuntimeError("Disposable offers only")
SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
ALLOWED_HOSTS = ["127.0.0.1"]
ROOT_URLCONF = "tests.c09_01.web"
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
]
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
TEMPLATES = [
    dict(
        BACKEND="django.template.backends.django.DjangoTemplates",
        DIRS=[Path(__file__).parent],
    )
]
USE_TZ = True
LANGUAGE_CODE = "ar"
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Strict"
db = dict(
    HOST="127.0.0.1",
    PORT=os.environ["POSTGRES_PORT"],
    NAME=os.environ["POSTGRES_DB"],
    USER="crm_web",
    PASSWORD=os.environ["POSTGRES_PASSWORD"],
)
with psycopg.connect(
    host=db["HOST"],
    port=db["PORT"],
    dbname=db["NAME"],
    user=db["USER"],
    password=db["PASSWORD"],
) as c:
    if not c.execute("""SELECT current_setting('cluster_name')='nahda-co-'||right(current_database(),12)
    AND NOT (rolsuper OR rolinherit OR rolcreatedb OR rolcreaterole)
    AND NOT has_any_column_privilege(current_user,'co_offer','INSERT,UPDATE')
    FROM pg_roles WHERE rolname=current_user""").fetchone()[0]:
        raise RuntimeError
DATABASES = {"default": dict(db, ENGINE="django.db.backends.postgresql")}
