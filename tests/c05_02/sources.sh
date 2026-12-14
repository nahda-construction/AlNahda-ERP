# Sourced by the disposable runner. Each source checks its own cluster name.
collect() (
    kind=$1
    dir=$(mktemp -d "/tmp/nahda-$kind.XXXXXXXX")
    cleanup_source() {
        if [[ -f $dir/db/postmaster.pid ]]; then
            "$PG_BIN/pg_ctl" -D "$dir/db" -m fast -w stop || exit 1
        fi
        rm -rf -- "$dir"
    }
    trap cleanup_source EXIT
    suffix=$(openssl rand -hex 6)
    export POSTGRES_HOST=127.0.0.1 POSTGRES_USER=erp_synthetic
    export POSTGRES_DB="erp_${kind}_$suffix" POSTGRES_PORT=$(local_port)
    export POSTGRES_PASSWORD=$(openssl rand -hex 24) DJANGO_SECRET_KEY=$(openssl rand -hex 32)
    cluster=nahda-$kind-$suffix
    case "$kind" in
        wage)
            export WAGE_DIR="$dir" WAGE_SETUP=1 WAGE_PASSWORD=$(openssl rand -hex 24)
            export WAGE_WEB_PASSWORD=$(openssl rand -hex 24) WAGE_URL="http://127.0.0.1:$(local_port)"
            module=tests.c08_05 ;;
        fleet)
            export FLEET_DIR="$dir" FLEET_SETUP=1 FLEET_PASSWORD=$(openssl rand -hex 24)
            export FLEET_WEB_PASSWORD=$(openssl rand -hex 24) FLEET_URL="http://127.0.0.1:$(local_port)"
            module=tests.c08_06 ;;
        assignment)
            cluster=c03b-$suffix
            export POSTGRES_DB=erp_technical_history_$suffix POSTGRES_PORT=5432
            module=config ;;
        *) exit 1 ;;
    esac
    export DJANGO_SETTINGS_MODULE=$module.settings
    printf '%s\n' "$POSTGRES_PASSWORD" > "$dir/pw"
    "$PG_BIN/initdb" -D "$dir/db" --username="$POSTGRES_USER" --pwfile="$dir/pw" -A scram-sha-256 --locale=C -E UTF8 >/dev/null
    rm "$dir/pw"
    "$PG_BIN/pg_ctl" -D "$dir/db" -l "$dir/server.log" -w \
        -o "-h 127.0.0.1 -p $POSTGRES_PORT -k $dir -c jit=off -c cluster_name=$cluster" start
    PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$dir" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" "$POSTGRES_DB"
    if [[ $kind != assignment ]]; then
        "$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
        "$ERP_PYTHON" -m "$module.setup"
    fi
    "$ERP_PYTHON" -m tests.c05_02.collect "$kind"
)
collect wage
collect fleet
collect assignment
