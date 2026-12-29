import io
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from maintenance import backup as b

NOW = datetime(2026, 12, 28, 0, 30, tzinfo=timezone.utc)
STAMP = "20261228T003000Z"
OLD = NOW - timedelta(days=100)
T1, T2 = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"


def s3_error(code):
    error = Exception(code)
    error.response = {"Error": {"Code": code}}
    return error


class S3:
    """{bucket: {key: (bytes, LastModified)}}; `writes` records every change."""

    def __init__(self, buckets, broken=(), versioning="Enabled", versions=()):
        self.buckets = {n: {k: (v, OLD) for k, v in objs.items()} for n, objs in buckets.items()}
        self.broken, self.versioning, self.versions = dict(broken), versioning, list(versions)
        self.writes, self.deleted = [], []

    def list_buckets(self):
        return {"Buckets": [{"Name": n} for n in self.buckets]}

    def get_paginator(self, name):
        s3 = self

        class Pages:
            def paginate(self, Bucket, Prefix=""):
                if Bucket not in s3.buckets:
                    raise s3_error("NoSuchBucket")
                if name == "list_object_versions":
                    found = [v for v in s3.versions if v["Key"].startswith(Prefix)]
                    return [{
                        "Versions": [v for v in found if "Size" in v],
                        "DeleteMarkers": [v for v in found if "Size" not in v],
                    }]
                return [{"Contents": [
                    {"Key": k, "Size": len(v), "LastModified": t, "ETag": repr(v)}
                    for k, (v, t) in s3.buckets[Bucket].items() if k.startswith(Prefix)
                ]}]

        return Pages()

    def head_bucket(self, Bucket):
        if Bucket not in self.buckets:
            raise s3_error("404")

    def create_bucket(self, Bucket):
        self.writes.append(("create", Bucket))
        self.buckets[Bucket] = {}

    def get_bucket_versioning(self, Bucket):
        return {"Status": self.versioning} if self.versioning else {}

    def put_bucket_versioning(self, Bucket, VersioningConfiguration):
        self.writes.append(("versioning", Bucket))
        self.versioning = VersioningConfiguration["Status"]

    def get_object(self, Bucket, Key):
        if Key in self.broken:
            raise self.broken[Key]
        if Key not in self.buckets.get(Bucket, {}):
            raise s3_error("NoSuchKey")
        data = self.buckets[Bucket][Key][0]
        return {"Body": io.BytesIO(data), "ContentType": "text/x", "ETag": repr(data)}

    def _store(self, bucket, key, data):
        self.writes.append(("put", key))
        self.buckets[bucket][key] = (data, NOW)

    def put_object(self, Bucket, Key, Body):
        self._store(Bucket, Key, Body)

    def upload_fileobj(self, stream, bucket, key, ExtraArgs=None):
        self._store(bucket, key, b"".join(iter(lambda: stream.read(3), b"")))

    def head_object(self, Bucket, Key):
        data = self.buckets[Bucket][Key][0]
        return {"ContentLength": len(data), "ETag": repr(data)}

    def delete_object(self, Bucket, Key, VersionId):
        self.deleted.append((Key, VersionId))


class Cursor:
    def __init__(self, tables, tenants):
        self.tables, self.tenants, self.sql = tables, tenants, ""

    def execute(self, sql, params=None):
        self.sql = sql

    def fetchall(self):
        return self.tables if "pg_class" in self.sql else [(t,) for t in self.tenants]

    def fetchone(self):
        return ["snap-1"]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Conn:
    def __init__(self, tables=(), tenants=()):
        self.args = (list(tables), list(tenants))

    def set_session(self, **kwargs):
        assert kwargs == {"isolation_level": "REPEATABLE READ", "readonly": True}

    def cursor(self):
        return Cursor(*self.args)

    def close(self):
        pass


class Popen:
    calls, dump, dump_code, restore_code = [], b"PGDMP-data", 0, 0

    def __init__(self, args, env=None, stdin=None, stdout=None, stderr=None):
        Popen.calls.append((args, env))
        dumping = args[0] == "pg_dump"
        self.stdout, self.stdin = io.BytesIO(Popen.dump), io.BytesIO()
        self.returncode = Popen.dump_code if dumping else Popen.restore_code

    def wait(self):
        return self.returncode

    def poll(self):
        return self.returncode


TABLES = [("customer360", "cdp_a", True), ("customer360", 'od"d', True)]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("BACKUP_", "S3_", "DB_")) or name == "PERSONA_ARCHIVE_BUCKET":
            monkeypatch.delenv(name)
    monkeypatch.setenv("MINIO_BUCKET", "main")
    monkeypatch.setenv("DB_PASSWORD", "s3cretpw")
    monkeypatch.setattr(b.subprocess, "Popen", Popen)
    Popen.calls, Popen.dump, Popen.dump_code, Popen.restore_code = [], b"PGDMP-data", 0, 0
    monkeypatch.setattr(
        b, "_connect", lambda db: Conn(TABLES, [T1, T2]) if db == "customer360" else Conn()
    )


def source():
    return S3({
        "main": {"a": b"1", "dagster-compute-logs/x": b"2", "metrics/y": b"3", "docs/z": b"45"},
        "main-archive": {"personas/p": b"1"},
        "infra-tfstate": {"state": b"secret"},
        "other": {"metrics/kept": b"1"},
        "main-backup": {},
    })


def manifests(s3):
    return [k for k in s3.buckets["main-backup"] if k.endswith("manifest.json")]


def test_full_run_parts_exclusions_and_manifest():
    s3 = source()
    s3.versioning = None
    result = b.run(s3, s3, execute=True, now=NOW)
    stored = s3.buckets["main-backup"]
    assert sorted(k for k in stored if k.startswith("s3/")) == ["s3/main/a", "s3/main/docs/z", "s3/other/metrics/kept"]
    assert sorted(k for k in stored if k.startswith("db/")) == [
        f"db/{STAMP}/customer360/main.dump",
        f"db/{STAMP}/customer360/tenant-{T1}.dump",
        f"db/{STAMP}/customer360/tenant-{T2}.dump",
        f"db/{STAMP}/db_keycloak/full.dump",
        f"db/{STAMP}/manifest.json",
    ]
    assert s3.writes[-1] == ("put", f"db/{STAMP}/manifest.json") and s3.versioning == "Enabled"
    assert json.loads(stored[f"db/{STAMP}/manifest.json"][0])["databases"]["db_keycloak"][0]["bytes"] == 10
    assert result["s3"]["main"]["copied"] == 2

    dumps = [(args, env) for args, env in Popen.calls if args[0] == "pg_dump"]
    assert all("s3cretpw" not in " ".join(args) and env["PGPASSWORD"] == "s3cretpw" for args, env in dumps)
    main_args, main_env = dumps[0]
    assert '--exclude-table-data="customer360"."cdp_a"' in main_args
    assert '--exclude-table-data="customer360"."od""d"' in main_args
    assert "--enable-row-security" not in main_args and "PGOPTIONS" not in main_env
    args, env = dumps[1]
    assert {"--data-only", "--enable-row-security", '--table="customer360"."cdp_a"', "--snapshot=snap-1"} <= set(args)
    assert env["PGOPTIONS"] == f"-c app.tenant_id={T1}"
    assert len([c for c in Popen.calls if c[0][0] == "pg_restore"]) == 4


def test_only_new_and_changed_files_are_copied():
    s3 = S3({"main": {"same": b"1", "edited": b"1", "lost": b"1"}, "main-backup": {}})
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["copied"] == 3
    s3.writes.clear()
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["unchanged"] == 3
    assert not s3.writes
    s3.buckets["main"]["edited"] = (b"2", OLD)
    del s3.buckets["main-backup"]["s3/main/lost"]
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["unchanged"] == 1
    assert [k for _, k in s3.writes] == ["s3/main/edited", "s3/main/lost", "s3-index/main.json"]


def test_vanished_file_is_skipped():
    s3 = S3({"main": {"gone": b"1"}, "main-backup": {}}, broken={"gone": s3_error("NoSuchKey")})
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["vanished"] == 1


def test_one_failed_file_means_no_manifest_and_no_pruning(monkeypatch):
    s3 = S3({"main": {"bad": b"1", "good": b"1"}, "main-backup": {}}, broken={"bad": OSError("x")})
    monkeypatch.setattr(b, "prune", lambda *a: pytest.fail("pruned"))
    with pytest.raises(b.BackupError, match="1 S3"):
        b.run(s3, s3, execute=True, now=NOW)
    assert "s3/main/good" in s3.buckets["main-backup"] and not manifests(s3)


@pytest.mark.parametrize(
    "attribute,value,match",
    [("dump_code", 1, "pg_dump of"), ("dump", b"", "stored 0"), ("restore_code", 1, "read back")],
)
def test_bad_dump_fails(attribute, value, match):
    s3 = source()
    setattr(Popen, attribute, value)
    with pytest.raises(b.BackupError, match=match):
        b.run(s3, s3, execute=True, now=NOW)
    assert not manifests(s3) and not s3.deleted


def test_row_security_needs_tenants_and_a_tenant_policy():
    with pytest.raises(b.BackupError, match="no tenants"):
        b.plan_parts(Cursor(TABLES, []))
    with pytest.raises(b.BackupError, match="without a tenant-only policy"):
        b.plan_parts(Cursor([("customer360", "t", False)], [T1]))
    with pytest.raises(ValueError):
        b.plan_parts(Cursor(TABLES, ["1; drop"]))
    assert b.plan_parts(Cursor([], [])) == [("full.dump", [], None)]


def test_endpoint_needs_its_own_keys(monkeypatch):
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "main-key")
    monkeypatch.setenv("BACKUP_S3_ENDPOINT_URL", "https://backup.example.com")
    monkeypatch.setenv("BACKUP_S3_ACCESS_KEY_ID", "k")
    with pytest.raises(b.BackupError, match="BACKUP_S3_SECRET_ACCESS_KEY"):
        b.make_backup_client()
    monkeypatch.setenv("BACKUP_S3_SECRET_ACCESS_KEY", "s")
    assert b.make_backup_client().meta.endpoint_url == "https://backup.example.com"
    assert not b._same_region()
    monkeypatch.delenv("BACKUP_S3_ENDPOINT_URL")
    assert b._same_region()


def test_backup_bucket_must_not_be_a_source(monkeypatch):
    for name in ("main", "main-archive"):
        monkeypatch.setenv("BACKUP_S3_BUCKET", name)
        with pytest.raises(b.BackupError, match="source bucket"):
            b.run(source(), source())
    with pytest.raises(b.BackupError, match="retention"):
        b.run(source(), source(), retention_days=6)


def test_dry_run_writes_nothing():
    s3 = source()
    del s3.buckets["main-backup"]
    result = b.run(s3, s3)
    assert not s3.writes and not s3.deleted and not Popen.calls
    assert result["databases"] == ["customer360", "db_keycloak"]
    assert result["s3"]["main"] == {"copied": 2, "bytes": 3, "unchanged": 0, "vanished": 0, "failed": 0}


def version(key, age_days, vid, latest=True, marker=False):
    entry = {"Key": key, "VersionId": vid, "IsLatest": latest, "LastModified": NOW - timedelta(days=age_days)}
    return entry if marker else {**entry, "Size": 1}


def test_prune():
    def folder(age, complete=True):
        stamp = (NOW - timedelta(days=age)).strftime(b.STAMP)
        names = ["db1/full.dump"] + (["manifest.json"] if complete else [])
        return [version(f"db/{stamp}/{n}", age, f"{age}-{n}") for n in names]

    versions = [
        *folder(1), *folder(20), *folder(30), *folder(40), *folder(50, False), *folder(2, False),
        version("s3/main/a", 100, "current"),
        version("s3/main/b", 1, "new", latest=True),
        version("s3/main/b", 60, "recently-replaced", latest=False),
        version("s3/main/c", 20, "c-now"),
        version("s3/main/c", 60, "c-old", latest=False),
        version("s3/main/d", 30, "d-marker", marker=True),
        version("s3/main/d", 40, "d-old", latest=False),
        version("metrics/x", 100, "outside", latest=False),
        version("db/notes.txt", 100, "stray"),
    ]
    s3 = S3({"main-backup": {}}, versions=versions)
    b.prune(s3, "main-backup", 14, NOW)
    gone = {vid for _, vid in s3.deleted}
    # newest 3 complete (1, 20, 30) stay; 40 and the old incomplete 50 go; the recent incomplete stays
    assert gone == {"40-db1/full.dump", "40-manifest.json", "50-db1/full.dump", "c-old", "d-old"}
    assert s3.deleted[0][1] == "40-manifest.json"


def test_latest_success():
    s3 = S3({"main-backup": {
        "db/20261226T003000Z/manifest.json": b"{}",
        "db/20261227T003000Z/x/full.dump": b"1",
    }})
    assert b.latest_success(s3, "main-backup") == datetime(2026, 12, 26, 0, 30, tzinfo=timezone.utc)
    assert b.latest_success(s3, "nope") is None


def test_file_changed_during_its_copy_is_copied_by_the_next_run(monkeypatch):
    s3 = S3({"main": {"a": b"v1"}, "main-backup": {}})
    upload = s3.upload_fileobj

    def change(stream, bucket, key, ExtraArgs=None):
        upload(stream, bucket, key, ExtraArgs)
        s3.buckets["main"]["a"] = (b"v2", OLD)  # same size, older than the copy

    monkeypatch.setattr(s3, "upload_fileobj", change)
    b.copy_files(s3, s3, "main-backup", True)
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["copied"] == 1
    assert s3.buckets["main-backup"]["s3/main/a"][0] == b"v2"
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["unchanged"] == 1


def test_copy_that_fails_after_its_upload_is_copied_again(monkeypatch):
    s3 = S3({"main": {"a": b"v1"}, "main-backup": {}})
    b.copy_files(s3, s3, "main-backup", True)
    upload = s3.upload_fileobj

    def late_failure(*args, **kwargs):
        upload(*args, **kwargs)
        raise OSError("lost connection")

    s3.buckets["main"]["a"] = (b"v2", NOW)
    with monkeypatch.context() as m:
        m.setattr(s3, "upload_fileobj", late_failure)
        assert b.copy_files(s3, s3, "main-backup", True)["main"]["failed"] == 1
    s3.buckets["main"]["a"] = (b"v1", OLD)  # back to the first content
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["copied"] == 1
    assert s3.buckets["main-backup"]["s3/main/a"][0] == b"v1"


def test_run_stopped_before_the_index_is_saved_then_file_reverted(monkeypatch):
    s3 = S3({"main": {"a": b"AAAA"}, "main-backup": {}})
    b.copy_files(s3, s3, "main-backup", True)
    s3.buckets["main"]["a"] = (b"BBBB", NOW)
    with monkeypatch.context() as m:
        m.setattr(b, "_save_index", lambda *a: None)
        b.copy_files(s3, s3, "main-backup", True)
    s3.buckets["main"]["a"] = (b"AAAA", OLD)
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["copied"] == 1
    assert s3.buckets["main-backup"]["s3/main/a"][0] == b"AAAA"


@pytest.mark.parametrize("damaged", [b"", b"{", b"[]", b"null", b"\xff\xfe"])
def test_damaged_index_copies_everything_again(damaged):
    s3 = S3({"main": {"a": b"1"}, "main-backup": {}})
    b.copy_files(s3, s3, "main-backup", True)
    s3.buckets["main-backup"]["s3-index/main.json"] = (damaged, NOW)
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["copied"] == 1
    assert b.copy_files(s3, s3, "main-backup", True)["main"]["unchanged"] == 1


def test_index_is_saved_during_a_long_copy(monkeypatch):
    monkeypatch.setattr(b, "INDEX_EVERY", 2)
    s3 = S3({"main": {k: b"1" for k in "abcde"}, "main-backup": {}})
    b.copy_files(s3, s3, "main-backup", True)
    assert [k for _, k in s3.writes].count("s3-index/main.json") == 3


def test_main_bucket_ending_in_backup_is_refused(monkeypatch):
    monkeypatch.setenv("MINIO_BUCKET", "prod-backup")
    with pytest.raises(b.BackupError, match="would not be backed up"):
        b.run(S3({}), S3({}))


def test_earlier_backup_bucket_is_not_a_source():
    s3 = S3({"main": {"a": b"1"}, "old-backup": {"s3/main/a": b"1"}, "new-name": {}})
    assert set(b.copy_files(s3, s3, "new-name", True)) == {"main"}
