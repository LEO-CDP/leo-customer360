import csv
import gzip
import io
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from maintenance import persona_archive as pa

TENANT = "00000000-0000-0000-0000-000000000001"


def gz_csv(rows):
    text = io.StringIO()
    csv.writer(text).writerows([["persona_id", "note"], *rows])
    return gzip.compress(text.getvalue().encode("utf-8"))


class FakeS3:
    def __init__(self, fail_put=False, drop_row=False):
        self.objects, self.buckets = {}, set()
        self.fail_put, self.drop_row = fail_put, drop_row

    def head_bucket(self, Bucket):
        if Bucket not in self.buckets:
            error = Exception("missing")
            error.response = {"Error": {"Code": "404"}}
            raise error

    def create_bucket(self, Bucket):
        self.buckets.add(Bucket)

    def put_object(self, Bucket, Key, Body):
        if self.fail_put:
            raise OSError("upload failed")
        data = Body.read()
        if self.drop_row:
            records = list(csv.reader(io.StringIO(gzip.decompress(data).decode("utf-8"), newline="")))
            data = gz_csv(records[1:-1])
        self.objects[Key] = data

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}


class FakeConn:
    """Holds `eligible` rows; records every statement, commit and rollback in `events`."""

    def __init__(self, eligible=0, delete_short=0):
        self.eligible, self.delete_short = eligible, delete_short
        self.events, self.notices = [], []
        self.picked = 0
        self.autocommit = False

    def cursor(self):
        return FakeCursor(self)

    def set_client_encoding(self, encoding):
        pass

    def commit(self):
        self.events.append("COMMIT")

    def rollback(self):
        self.events.append("ROLLBACK")

    def sql(self, start):
        return [e for e in self.events if e.startswith(start)]


class FakeCursor:
    def __init__(self, conn):
        self.conn, self.rowcount, self.row = conn, -1, None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        conn = self.conn
        conn.events.append(sql)
        if sql.startswith("INSERT INTO persona_archive_batch"):
            self.rowcount = conn.picked = min(conn.eligible, params["batch"])
        elif sql.startswith("DELETE"):
            self.rowcount = conn.picked - conn.delete_short
            conn.eligible -= self.rowcount
        elif sql.startswith("SELECT count(*), min"):
            self.row = (conn.eligible, datetime(2020, 1, 2, tzinfo=timezone.utc))
        elif sql.startswith("SELECT count(*)"):
            self.row = (conn.picked,)

    def fetchone(self):
        return self.row

    def fetchall(self):
        return [(TENANT,)]

    def copy_expert(self, sql, file):
        self.conn.events.append(sql)
        file.write(gzip.decompress(gz_csv([[i, "line one\nline two"] for i in range(self.conn.picked)])))


def run(conn, s3, **kwargs):
    return pa.archive(conn, s3, "bucket", **{"execute": True, **kwargs})


def assert_nothing_deleted(conn):
    assert not conn.sql("DELETE")
    assert conn.events[-1] == "ROLLBACK"
    assert conn.events.count("COMMIT") == 1  # only the tenant listing


def test_dry_run_writes_nothing():
    conn, s3 = FakeConn(eligible=3), FakeS3()
    result = pa.archive(conn, s3, "bucket")
    assert result["eligible"] == 3
    assert result["tenants"] == [
        {"tenant": "...00000001", "eligible": 3, "oldest": "2020-01-02T00:00:00+00:00"}
    ]
    assert not s3.objects and not s3.buckets
    for word in ("DELETE", "VACUUM", "INSERT", "CREATE", "COPY"):
        assert not conn.sql(word)


def test_execute_archives_in_batches_then_vacuums():
    conn, s3 = FakeConn(eligible=5), FakeS3()
    result = run(conn, s3, batch_size=2)
    assert result["deleted"] == 5 and not result["stopped_by_time_limit"]
    assert s3.buckets == {"bucket"}
    assert len(s3.objects) == 3 * len(pa.TABLES)
    assert all(k.startswith(f"personas/tenant_id={TENANT}/dt=") for k in s3.objects)
    assert len(conn.sql("VACUUM (ANALYZE)")) == 4 and not conn.sql("VACUUM (FULL")
    assert conn.autocommit is False


def test_vacuum_full_runs_even_when_nothing_is_left():
    conn = FakeConn()
    run(conn, FakeS3(), vacuum_full=True)
    assert len(conn.sql("VACUUM (FULL, ANALYZE)")) == 4
    with pytest.raises(ValueError):
        pa.archive(FakeConn(), FakeS3(), "bucket", vacuum_full=True)


def test_wrong_file_with_the_same_row_count_deletes_nothing():
    conn, s3 = FakeConn(eligible=3), FakeS3()
    s3.get_object = lambda **_: {"Body": io.BytesIO(gz_csv([[i, "other"] for i in range(3)]))}
    with pytest.raises(pa.ArchiveError, match="differs"):
        run(conn, s3)
    assert_nothing_deleted(conn)


def test_selection_and_delete_exclude_active_and_current():
    conn = FakeConn(eligible=1)
    run(conn, FakeS3())
    for sql in (conn.sql("INSERT INTO persona_archive_batch")[0], conn.sql("DELETE")[0]):
        assert "p.is_active IS NOT TRUE" in sql
        assert "m.current_persona_id = p.persona_id" in sql
        assert "p.tenant_id = %(tenant)s" in sql
    assert "FOR UPDATE SKIP LOCKED" in conn.sql("INSERT INTO persona_archive_batch")[0]


@pytest.mark.parametrize("execute", [True, False])
def test_tenant_is_set_first_in_every_transaction(execute):
    conn = FakeConn(eligible=3)
    run(conn, FakeS3(), batch_size=2, execute=execute)
    transactions, current = [], []
    for event in conn.events:
        if event.startswith("VACUUM"):
            continue
        if event in ("COMMIT", "ROLLBACK"):
            transactions.append(current)
            current = []
        else:
            current.append(event)
    assert len(transactions) > 1
    for statements in transactions[1:]:  # [0] lists sys_tenant, which has no RLS
        assert statements[0] == pa.SET_TENANT


def test_failed_upload_deletes_nothing():
    conn = FakeConn(eligible=3)
    with pytest.raises(OSError):
        run(conn, FakeS3(fail_put=True))
    assert_nothing_deleted(conn)


def test_missing_row_in_the_stored_file_deletes_nothing():
    conn = FakeConn(eligible=3)
    with pytest.raises(pa.ArchiveError, match="differs"):
        run(conn, FakeS3(drop_row=True))
    assert_nothing_deleted(conn)


def test_count_mismatch_deletes_nothing(monkeypatch):
    short = gzip.decompress(gz_csv([[1, "a"], [2, "b"]]))
    monkeypatch.setattr(FakeCursor, "copy_expert", lambda self, sql, file: file.write(short))
    conn = FakeConn(eligible=3)
    with pytest.raises(pa.ArchiveError, match="archive has 2 rows, database has 3"):
        run(conn, FakeS3())
    assert_nothing_deleted(conn)


def test_wrong_delete_rowcount_rolls_back():
    conn = FakeConn(eligible=3, delete_short=1)
    with pytest.raises(pa.ArchiveError, match="DELETE matched 2"):
        run(conn, FakeS3())
    assert conn.events[-1] == "ROLLBACK"
    assert conn.events.count("COMMIT") == 1
    assert not conn.sql("VACUUM")


def test_time_limit_stops_between_batches(monkeypatch):
    clock = iter([0, 0, 61])  # start, before batch 1, before batch 2
    monkeypatch.setattr(pa.time, "monotonic", lambda: next(clock))
    conn = FakeConn(eligible=6)
    result = run(conn, FakeS3(), batch_size=2, max_minutes=1)
    assert result["stopped_by_time_limit"] is True
    assert result["deleted"] == 2 and conn.eligible == 4


@pytest.mark.parametrize("kwargs", [{"retention_days": 0}, {"batch_size": 0}])
def test_unsafe_arguments_are_refused(kwargs):
    conn = FakeConn(eligible=3)
    with pytest.raises(ValueError):
        run(conn, FakeS3(), **kwargs)
    assert conn.events == []


def test_command_line_refuses_bad_flags(monkeypatch):
    monkeypatch.delenv("PERSONA_ARCHIVE_BUCKET", raising=False)
    monkeypatch.delenv("MINIO_BUCKET", raising=False)
    for argv in (["--retention-days", "0"], ["--vacuum-full"], ["--execute"]):
        with pytest.raises(SystemExit):
            pa.main(argv)


def test_csv_values_with_newlines_are_one_record_each():
    rows = [["a", "one\ntwo\r\nthree"], ["b", 'quote " and, comma'], ["c", "x" * 200_000]]
    assert pa.count_csv_records(io.BytesIO(gz_csv(rows))) == 3
    assert pa.count_csv_records(io.BytesIO(gz_csv([]))) == 0
    cut_off = gzip.compress(b'persona_id,note\r\na,"one\n')
    with pytest.raises(csv.Error):
        pa.count_csv_records(io.BytesIO(cut_off))


# --- real Postgres ----------------------------------------------------------

POSTGRES_IMAGE = "postgres:15"  # the major version of the hosted database


@pytest.fixture(scope="module")
def database_url():
    """MAINTENANCE_TEST_DATABASE_URL if set, else a Postgres container (needs Docker)."""
    url = os.environ.get("MAINTENANCE_TEST_DATABASE_URL")
    if url:
        yield url
        return
    in_ci = bool(os.environ.get("CI"))  # there, a missing Docker must fail, not skip
    try:
        import docker
        from testcontainers.community.postgres import PostgresContainer

        docker.from_env().ping()
    except Exception as exc:  # noqa: BLE001
        if in_ci:
            raise
        pytest.skip(f"no Docker or testcontainers: {type(exc).__name__}")
    with PostgresContainer(POSTGRES_IMAGE, driver=None) as postgres:
        yield postgres.get_connection_url()


def schema_trigger_function():
    schema = Path(__file__).parents[3] / "customer360-database" / "database-schema.sql"
    return re.search(
        r"CREATE OR REPLACE FUNCTION customer360\.sync_persona_archetype_match_count\(\).*?"
        r"\$\$ LANGUAGE plpgsql;",
        schema.read_text(encoding="utf-8"),
        re.S,
    ).group(0)


SETUP = """
CREATE SCHEMA customer360 AUTHORIZATION {role};
SET ROLE {role};
CREATE TABLE customer360.sys_tenant (tenant_id uuid PRIMARY KEY);
CREATE TABLE customer360.cdp_persona_archetypes (
    persona_archetype_id uuid PRIMARY KEY, matched_profile_count int NOT NULL DEFAULT 0);
CREATE TABLE customer360.cdp_master_profiles (
    master_profile_id uuid PRIMARY KEY, tenant_id uuid NOT NULL, current_persona_id uuid);
CREATE TABLE customer360.cdp_customer_personas (
    persona_id uuid PRIMARY KEY, tenant_id uuid NOT NULL, master_profile_id uuid NOT NULL,
    persona_archetype_id uuid NOT NULL, is_active boolean, computed_at timestamptz, note text);
ALTER TABLE customer360.cdp_master_profiles ADD FOREIGN KEY (current_persona_id)
    REFERENCES customer360.cdp_customer_personas ON DELETE SET NULL;
CREATE TABLE customer360.cdp_persona_features (persona_id uuid NOT NULL
    REFERENCES customer360.cdp_customer_personas ON DELETE CASCADE, note text);
CREATE TABLE customer360.cdp_persona_score_details (LIKE customer360.cdp_persona_features);
CREATE TABLE customer360.cdp_persona_history (LIKE customer360.cdp_persona_features);
ALTER TABLE customer360.cdp_persona_score_details ADD FOREIGN KEY (persona_id)
    REFERENCES customer360.cdp_customer_personas ON DELETE CASCADE;
ALTER TABLE customer360.cdp_persona_history ADD FOREIGN KEY (persona_id)
    REFERENCES customer360.cdp_customer_personas ON DELETE CASCADE;
"""

TRIGGER_AND_RLS = """
CREATE TRIGGER trg_sync AFTER INSERT OR UPDATE OF persona_archetype_id, is_active OR DELETE
    ON customer360.cdp_customer_personas FOR EACH ROW
    EXECUTE FUNCTION customer360.sync_persona_archetype_match_count();
ALTER TABLE customer360.cdp_master_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE customer360.cdp_master_profiles FORCE ROW LEVEL SECURITY;
ALTER TABLE customer360.cdp_customer_personas ENABLE ROW LEVEL SECURITY;
ALTER TABLE customer360.cdp_customer_personas FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_policy ON customer360.cdp_master_profiles
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
CREATE POLICY tenant_policy ON customer360.cdp_customer_personas
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
"""


@pytest.fixture
def database(database_url):
    """A connection to a throwaway database, acting as a role that RLS applies to."""
    psycopg2 = pytest.importorskip("psycopg2")
    from psycopg2.extensions import make_dsn

    name = f"persona_archive_test_{uuid.uuid4().hex[:8]}"
    admin = psycopg2.connect(database_url)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f"CREATE DATABASE {name}")
        cur.execute(f"CREATE ROLE {name} NOSUPERUSER NOBYPASSRLS")
    conn = None
    try:
        conn = psycopg2.connect(make_dsn(database_url, dbname=name))
        with conn.cursor() as cur:
            cur.execute(SETUP.format(role=name))
            cur.execute(schema_trigger_function())
            cur.execute(TRIGGER_AND_RLS)
        conn.commit()
        yield conn
    finally:
        if conn is not None:
            conn.close()
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE {name}")
            cur.execute(f"DROP ROLE {name}")
        admin.close()


def test_real_postgres_archive_and_restore(database):
    conn = database
    tenant, unlisted, archetype = TENANT, str(uuid.uuid4()), str(uuid.uuid4())
    ids = {}

    def add(label, owner, is_active, age_days, current=False):
        persona, profile = str(uuid.uuid4()), str(uuid.uuid4())
        ids[label] = persona
        cur.execute(pa.SET_TENANT, (owner,))
        cur.execute(
            "INSERT INTO customer360.cdp_master_profiles VALUES (%s, %s, NULL)", (profile, owner)
        )
        cur.execute(
            "INSERT INTO customer360.cdp_customer_personas VALUES "
            "(%s, %s, %s, %s, %s, now() - make_interval(days => %s), %s)",
            (persona, owner, profile, archetype, is_active, age_days, "one\ntwo, \"three\""),
        )
        if current:
            cur.execute(
                "UPDATE customer360.cdp_master_profiles SET current_persona_id = %s "
                "WHERE master_profile_id = %s",
                (persona, profile),
            )
        for table in pa.TABLES[1:]:
            cur.execute(f"INSERT INTO customer360.{table} VALUES (%s, %s)", (persona, "a\nb"))

    with conn.cursor() as cur:
        cur.execute("INSERT INTO customer360.sys_tenant VALUES (%s)", (tenant,))
        cur.execute("INSERT INTO customer360.cdp_persona_archetypes VALUES (%s, 0)", (archetype,))
        # Added first: the trigger recounts the shared test archetype per tenant on every insert.
        add("other", unlisted, False, 90)
        add("old1", tenant, False, 90)
        add("old2", tenant, None, 90)
        add("old3", tenant, False, 90)
        add("recent", tenant, False, 1)
        add("active", tenant, True, 90)
        add("current", tenant, False, 90, current=True)
        add("undated", tenant, False, None)
    conn.commit()

    s3 = FakeS3()
    assert pa.archive(conn, s3, "bucket")["eligible"] == 3
    assert pa.archive(conn, s3, "bucket", batch_size=2, execute=True)["deleted"] == 3

    survivors = {ids[k] for k in ("recent", "active", "current", "undated")}
    with conn.cursor() as cur:
        for owner, expected in ((tenant, survivors), (unlisted, {ids["other"]})):
            cur.execute(pa.SET_TENANT, (owner,))
            cur.execute("SELECT persona_id::text FROM customer360.cdp_customer_personas")
            assert {row[0] for row in cur.fetchall()} == expected
        for table in pa.TABLES[1:]:
            cur.execute(f"SELECT persona_id::text FROM customer360.{table}")
            assert {row[0] for row in cur.fetchall()} == survivors | {ids["other"]}
        cur.execute("SELECT matched_profile_count FROM customer360.cdp_persona_archetypes")
        assert cur.fetchone()[0] == 1

        # Restore as the module docstring describes.
        cur.execute(pa.SET_TENANT, (tenant,))
        cur.execute(
            "CREATE TEMP TABLE r (LIKE customer360.cdp_customer_personas) ON COMMIT DROP"
        )
        for table in pa.TABLES:
            target = "r" if table == pa.PARENT else f"customer360.{table}"
            for key, data in s3.objects.items():
                if key.endswith(f"/{table}.csv.gz"):
                    text = gzip.decompress(data).decode("utf-8")
                    columns = text.split("\n", 1)[0].strip()
                    cur.copy_expert(
                        f"COPY {target} ({columns}) FROM STDIN WITH (FORMAT csv, HEADER)",
                        io.StringIO(text),
                    )
            if table == pa.PARENT:
                cur.execute(
                    "INSERT INTO customer360.cdp_customer_personas "
                    "SELECT * FROM r ON CONFLICT DO NOTHING"
                )
        cur.execute("SELECT count(*) FROM customer360.cdp_customer_personas")
        assert cur.fetchone()[0] == 7
    conn.rollback()
