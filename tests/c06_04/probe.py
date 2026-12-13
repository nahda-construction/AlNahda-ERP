"""Database checks for rollback and globally exclusive movement links."""

import os

import django
from django.db import IntegrityError
from psycopg import errors

from .fixtures import artifacts
from .setup import connect


def main():
    data = artifacts()["probe-v1.csv"]
    with connect(autocommit=True) as admin:
        os.environ.update(POSTGRES_USER="c604_web", POSTGRES_PASSWORD=os.environ["C604_WEB_PASSWORD"],
                          C604_SETUP="0")
        django.setup()
        from .service import ingest
        admin.execute("""
            CREATE FUNCTION c604_fail_archive() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.batch='probe' AND EXISTS
                    (SELECT FROM c604_revision WHERE batch='probe' AND version=NEW.version)
                    AND EXISTS (SELECT FROM c604_match WHERE batch='probe' AND movement='REG-P558')
                THEN RAISE EXCEPTION 'injected after revision' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END; $$;
            CREATE TRIGGER c604_fail_archive AFTER INSERT ON c604_archive
                FOR EACH ROW EXECUTE FUNCTION c604_fail_archive();
        """)
        try:
            ingest("reviewer", "probe-v1.csv", data, "")
        except IntegrityError as exc:
            assert isinstance(exc.__cause__, errors.CheckViolation)
            assert "injected after revision" in str(exc)
        else:
            raise AssertionError("Archive failure did not roll back")
        for table in ("c604_revision", "c604_archive", "c604_match"):
            assert admin.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        admin.execute("DROP TRIGGER c604_fail_archive ON c604_archive; DROP FUNCTION c604_fail_archive()")
        assert admin.execute("""SELECT count(*) FROM pg_index
                                WHERE indrelid='c604_match'::regclass AND indisunique AND indisvalid
                                AND indimmediate""").fetchone() == (2,)
    print("PASS atomic rollback after revision, link and archive INSERT; global movement and row uniqueness")


if __name__ == "__main__":
    main()
