#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
: "${ERP_PYTHON:=python}"
: "${ERP_PG_IMAGE:=postgres:18}"
git diff --check HEAD
git rev-parse HEAD HEAD^{tree}
docker image inspect "$ERP_PG_IMAGE" --format 'PG image={{.Id}}'
suffix=$(openssl rand -hex 6)
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=5432 POSTGRES_DB=erp_invoice_entry_policy_$suffix
export POSTGRES_USER=erp_synthetic POSTGRES_PASSWORD=$(openssl rand -hex 24)
export DJANGO_SECRET_KEY=$(openssl rand -hex 32) DJANGO_SETTINGS_MODULE=config.settings PYTHONUNBUFFERED=1
export FLOW_CHROMIUM="${FLOW_CHROMIUM:-/usr/bin/chromium}"
container=nahda-c01a-$suffix
scratch=$(mktemp -d)
cleanup() {
    if [[ ${started:-0} == 1 ]]; then docker stop "$container" >/dev/null; fi
    rm -f "$scratch/pg-loopback"
    rmdir "$scratch"
}
trap cleanup EXIT
cc -O2 -static -o "$scratch/pg-loopback" tests/fixtures/c01a_pg_loopback.c
docker run --pull never --rm -d --name "$container" -e POSTGRES_DB -e POSTGRES_USER -e POSTGRES_PASSWORD \
    --tmpfs /var/lib/postgresql:rw,size=1g -p 127.0.0.1:5432:5433 "$ERP_PG_IMAGE" \
    -c max_wal_size=128MB -c min_wal_size=32MB >/dev/null
started=1
test "$(docker port "$container" 5433/tcp)" = 127.0.0.1:5432
docker cp "$scratch/pg-loopback" "$container":/tmp/pg-loopback
docker exec -d -u postgres "$container" /tmp/pg-loopback
ready=0
for ((attempt=0; attempt<30; attempt++)); do
    if docker exec "$container" pg_isready -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null; then
        ready=1
        break
    fi
    sleep 1
done
test "$ready" = 1

if [[ ${C01A_DJANGO_TESTS:-0} == 1 ]]; then
    "$ERP_PYTHON" manage.py test --noinput \
        tests.test_s2_purchasing_match_01 tests.test_s2_purch_invoice_ready_01 \
        tests.test_s2_purch_invoice_approve_01 tests.test_s2_purch_invoice_payable_01 \
        tests.test_s2_purch_atomic_payable
fi
"$ERP_PYTHON" -m tests.invoice_review_cycle_browser
