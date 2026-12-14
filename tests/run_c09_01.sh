#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
export CRM_CASE="${1:-standard}"
[[ $# -le 1 && "$CRM_CASE" =~ ^(standard|alternate)$ ]]
# Reuse the exact disposable database, converter server and acceptance of C09-02.
runner=tests/run_c09_02.sh
source <(sed -e '/^cd /d' -e '/^export CO_ISSUER=/,$d' "$runner")
export CO_ISSUER=$(openssl rand -hex 24)
"$ERP_PYTHON" -m tests.c09_02.seed
export CRM_SECRET=$(openssl rand -hex 24)
"$ERP_PYTHON" -m tests.c09_01.seed
(
    export POSTGRES_USER=crm_web POSTGRES_PASSWORD="$CRM_SECRET" CRM_LAB=1 CO_SETUP=0 DJANGO_SETTINGS_MODULE=tests.c09_01.settings
    unset CRM_SECRET CO_PASSWORD CO_ISSUER CO_DB_SECRET
    exec "$ERP_PYTHON" -m gunicorn tests.c09_01.web:application \
        --bind "127.0.0.1:$web_port" --workers 2 --preload --log-level warning
) &
web_pid=$!
unset CRM_SECRET
source <(sed -n '/^"\$ERP_PYTHON" - "\$web_port"/,/^PY$/p' "$runner")
"$ERP_PYTHON" -m tests.c09_01.browser
kill -TERM "$web_pid"
wait "$web_pid"
web_pid=
( export POSTGRES_USER=co_issuer POSTGRES_PASSWORD="$CO_ISSUER"; unset CO_ISSUER CO_DB_SECRET CO_PASSWORD DJANGO_SECRET_KEY; exec "$ERP_PYTHON" -m tests.c09_01.issue )
source <(sed -n '/^unset CO_ISSUER/,$p' "$runner")
"$ERP_PYTHON" -m tests.c09_01.verify
