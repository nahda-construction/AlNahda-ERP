"""Provision and verify one disposable C06-04 database from the test runner."""
import hashlib
import os
from pathlib import Path
import sys

import django
import psycopg
from psycopg import sql


def connect(*, web=False, autocommit=False):
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        port=os.environ["POSTGRES_PORT"],
        dbname=os.environ["POSTGRES_DB"],
        user="c604_web" if web else os.environ["POSTGRES_USER"],
        password=os.environ["C604_WEB_PASSWORD" if web else "POSTGRES_PASSWORD"],
        options="-c statement_timeout=15000",
        autocommit=autocommit,
    )


def revoke(actor):
    """Revoke a commissioned actor while its browser session is still open."""
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(60404)")
        result = db.execute("UPDATE c604_access SET enabled = false WHERE actor = %s", [actor])
        assert result.rowcount == 1


def _source_digest(db):
    """Digest the contents of the read-only source relations, independent of row order."""
    relations = sources()
    digest = hashlib.sha256()
    for relation in relations:
        contents = db.execute(sql.SQL("""
            SELECT count(*), coalesce(string_agg(row_data, E'\n' ORDER BY row_data), '')
            FROM (SELECT to_jsonb(row)::text AS row_data FROM {} AS row) AS source
            """).format(sql.Identifier(relation))).fetchone()
        assert contents[0] > 0, relation
        digest.update(f"{relation}:{contents[0]}:{contents[1]}\n".encode())
    return digest.hexdigest()


def sources():
    # Kept explicit so changes to the financial facts checked by the runner are reviewable.
    return ("c604_account", "c604_movement", "c604_instrument", "c604_manifest")


def seed():
    from django.contrib.auth import get_user_model

    from .service import seed as seed_sources

    for actor in ("reviewer", "reviewer2", "outsider"):
        get_user_model().objects.create_user(actor, password=os.environ["C604_PASSWORD"])

    with connect() as db:
        db.execute(sql.SQL("""
            CREATE ROLE c604_web LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE
              NOREPLICATION NOBYPASSRLS PASSWORD {}
        """).format(sql.Literal(os.environ["C604_WEB_PASSWORD"])))
        database = sql.Identifier(os.environ["POSTGRES_DB"])
        db.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database))
        db.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO c604_web").format(database))
        db.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        db.execute("GRANT SELECT ON TABLE auth_user TO c604_web")
        db.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE django_session TO c604_web")
        db.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        seed_sources(db)
        version, cluster = db.execute("""
            SELECT current_setting('server_version'), current_setting('cluster_name')
        """).fetchone()
        fingerprint = _source_digest(db)
    Path(os.environ["C604_LAB_DIR"], "source-sha256").write_text(fingerprint, encoding="ascii")
    print(f"Fresh PostgreSQL {version} / {cluster}; immutable source SHA-256 {fingerprint}")


def verify():
    original_digest = Path(os.environ["C604_LAB_DIR"], "source-sha256").read_text(encoding="ascii")
    with connect(web=True) as db:
        assert db.execute("SELECT current_user, session_user").fetchone() == ("c604_web", "c604_web")
        for relation in ("auth_user", "c604_access", *sources()):
            assert not db.execute("""
                SELECT has_table_privilege(%s, 'INSERT, UPDATE, DELETE, TRUNCATE')
            """, [relation]).fetchone()[0], relation
        assert not db.execute("""
            SELECT has_schema_privilege('public', 'CREATE')
                OR has_database_privilege(current_database(), 'CREATE, TEMP')
                OR EXISTS (SELECT FROM pg_auth_members
                           WHERE member = (SELECT oid FROM pg_roles WHERE rolname = current_user))
        """).fetchone()[0]
    with connect() as db:
        observed = _source_digest(db)
        assert observed == original_digest
        assert db.execute("SELECT count(*) FROM auth_user").fetchone()[0] == 3
        product_tables = db.execute("""
            SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'
                AND table_name NOT LIKE 'c604_%' AND table_name NOT LIKE 'auth_%'
                AND table_name NOT LIKE 'django_%'
        """).fetchone()[0]
        assert product_tables == 0
        assert db.execute("""SELECT movement,batch,version,row_id FROM c604_match
                             ORDER BY movement""").fetchall() == [
            ("REG-B113", "bank", 2, "B-CLEAR-OUT"),
            ("REG-B147", "bank", 2, "B-CLEAR-IN"),
            ("REG-B185", "bank", 2, "B-DIFF"),
            ("REG-C102", "cash", 1, "C-EXACT"),
        ]
        assert db.execute("""SELECT code,movement,batch,evidence_version,evidence_row
                             FROM c604_event WHERE movement IS NOT NULL ORDER BY code""").fetchall() == [
            ("IN-CLEAR", "REG-B147", "bank", 2, "B-CLEAR-IN"),
            ("OUT-CLEAR", "REG-B113", "bank", 1, "B-CLEAR-OUT"),
        ]
        assert db.execute("SELECT count(*) FROM c604_event").fetchone() == (12,)
        assert db.execute("SELECT count(*) FROM c604_revision").fetchone() == (4,)
        assert db.execute("SELECT count(*) FROM c604_archive").fetchone() == (5,)
    print("PASS four effective links, original check evidence, 12 events, four revisions and five originals")
    print(f"PASS independent source SHA-256 unchanged: {observed}; restricted web role; product tables absent")


if __name__ == "__main__":
    django.setup()
    {"seed": seed, "verify": verify}[sys.argv[1]]()
