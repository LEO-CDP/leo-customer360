"""Nightly backup of the databases and the S3 files into the backup bucket.

  python -m maintenance.backup              # dry run: print what would be copied (default)
  python -m maintenance.backup --execute    # back up, then prune old backups

Objects: db/<UTC stamp>/<database>/<part>, db/<UTC stamp>/manifest.json (written last: a folder
without it is incomplete), s3/<bucket>/<key> (versioned) and s3-index/<bucket>.json (which
version of each file was copied).

A database with forced row security that the app user cannot bypass is dumped in parts:
main.dump (everything except the data of those tables) and one data-only tenant-<id>.dump per
tenant. All parts of a database use one exported snapshot.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

from maintenance import persona_archive, s3_lifecycle

log = logging.getLogger("maintenance.backup")

STAMP = "%Y%m%dT%H%M%SZ"
MANIFEST = "manifest.json"
MIN_RETENTION_DAYS = 7
KEEP_COMPLETE = 3
SKIP_MAIN_PREFIXES = (s3_lifecycle.LOG_PREFIX, "metrics/")
INDEX_PREFIX = "s3-index/"
INDEX_EVERY = 500  # copies between two index writes, so a killed first copy keeps its progress
# Tables whose rows the current user cannot all see. The flag says whether every policy filters by
# app.tenant_id and nothing else: otherwise the per-tenant dumps would silently miss rows.
ROW_SECURITY_TABLES = r"""SELECT n.nspname, c.relname,
       (SELECT coalesce(bool_and(coalesce(q.expr LIKE '%app.tenant_id%'
                                          AND q.expr !~* '\m(and|or|case)\M', false)), false)
          FROM (SELECT pg_get_expr(p.polqual, p.polrelid) AS expr
                  FROM pg_policy p WHERE p.polrelid = c.oid) q)
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.relkind IN ('r', 'p') AND row_security_active(c.oid)
 ORDER BY 1, 2"""


class BackupError(RuntimeError):
    """The message is safe to log: no secrets and no full tenant ids."""


def bucket_name() -> str:
    main_bucket = os.environ.get("MINIO_BUCKET")
    if not main_bucket:
        raise BackupError("MINIO_BUCKET is not set")
    return os.environ.get("BACKUP_S3_BUCKET") or f"{main_bucket}-backup"


def _archive_bucket() -> str:
    return os.environ.get("PERSONA_ARCHIVE_BUCKET") or f"{os.environ['MINIO_BUCKET']}-archive"


def _check_target() -> None:
    target = bucket_name()
    sources = {_archive_bucket()} | {
        os.environ.get(name)
        for name in ("MINIO_BUCKET", "MASTER_PROFILE_S3_BUCKET", "PRODUCT_IMPORT_S3_BUCKET",
                     "CONTENT_IMPORT_S3_BUCKET")
    }
    if os.environ["MINIO_BUCKET"].endswith("-backup"):  # copy_files would skip it
        raise BackupError("the main bucket's name ends in -backup, so it would not be backed up")
    if target in sources or "tfstate" in target:
        raise BackupError("the backup bucket is also a source bucket: set BACKUP_S3_BUCKET")


def make_backup_client():
    env = os.environ
    if env.get("BACKUP_S3_ENDPOINT_URL"):
        missing = [n for n in ("BACKUP_S3_ACCESS_KEY_ID", "BACKUP_S3_SECRET_ACCESS_KEY") if not env.get(n)]
        if missing:  # never send the main keys to another endpoint
            raise BackupError(f"BACKUP_S3_ENDPOINT_URL is set: also set {' and '.join(missing)}")
    return s3_lifecycle.make_client("BACKUP_")


def _same_region() -> bool:
    env = os.environ
    return all(
        (env.get(f"BACKUP_{name}") or env.get(name)) == env.get(name)
        for name in ("S3_ENDPOINT_URL", "S3_REGION")
    )


# -- database dumps ---------------------------------------------------------------------------


def _quoted(schema: str, table: str) -> str:
    """A pg_dump pattern matching exactly this table."""
    return ".".join('"' + part.replace('"', '""') + '"' for part in (schema, table))


def _db_settings() -> dict:
    return {
        "host": os.environ.get("DB_HOST", "127.0.0.1"),
        "port": os.environ.get("DB_PORT", "5432"),
        "user": os.environ.get("DB_USER", "postgres"),
        "password": os.environ.get("DB_PASSWORD", ""),
    }


def _connect(database: str):
    import psycopg2

    return psycopg2.connect(
        dbname=database, application_name="backup", keepalives_idle=60, **_db_settings()
    )


def database_names() -> list:
    names = os.environ.get("BACKUP_DATABASES") or f"{os.environ.get('DB_NAME', 'customer360')},db_keycloak"
    return [n.strip() for n in names.split(",") if n.strip()]


def plan_parts(cur) -> list:
    """[(part name, extra pg_dump arguments, PGOPTIONS or None)] for one database."""
    cur.execute(ROW_SECURITY_TABLES)
    tables = cur.fetchall()
    if not tables:
        return [("full.dump", [], None)]
    unfiltered = [f"{schema}.{table}" for schema, table, by_tenant in tables if not by_tenant]
    if unfiltered:
        raise BackupError(f"row security without a tenant-only policy: {', '.join(unfiltered)}")
    cur.execute("SELECT tenant_id FROM customer360.sys_tenant ORDER BY tenant_id")
    tenants = [str(uuid.UUID(str(row[0]))) for row in cur.fetchall()]
    if not tenants:
        raise BackupError("there are row-security tables but no tenants")
    # Partitions: a table is listed by its OWN row security. A partition without it is dumped
    # once, in main; one with it, once per tenant. A partitioned parent holds no data, and
    # pg_dump 15 patterns do not cascade to partitions.
    patterns = [_quoted(schema, table) for schema, table, _ in tables]
    main = [f"--exclude-table-data={p}" for p in patterns]
    data = ["--data-only", "--enable-row-security", *(f"--table={p}" for p in patterns)]
    return [("main.dump", main, None)] + [
        (f"tenant-{tenant}.dump", data, f"-c app.tenant_id={tenant}") for tenant in tenants
    ]


class _Counter:
    """Counts what upload_fileobj reads from a pipe."""

    def __init__(self, stream):
        self.stream, self.bytes = stream, 0

    def read(self, size=-1):
        data = self.stream.read(size)
        self.bytes += len(data)
        return data


def _last_error(stderr_file) -> str:
    stderr_file.seek(0)
    lines = stderr_file.read().decode("utf-8", "replace").strip().splitlines()
    errors = [line for line in lines if "error" in line.lower()] or lines or ["no output"]
    text = errors[0]
    for secret in (_db_settings()[k] for k in ("password", "host", "user")):
        if secret:
            text = text.replace(secret, "***")
    return text[:300]


def _dump(s3, bucket: str, key: str, database: str, extra: list, pgoptions) -> int:
    """Stream one pg_dump to S3. Returns the number of bytes stored."""
    db = _db_settings()
    env = {**os.environ, "PGPASSWORD": db["password"]}
    env.pop("PGOPTIONS", None)
    if pgoptions:
        env["PGOPTIONS"] = pgoptions
    args = ["pg_dump", "-Fc", "--no-password", "-h", db["host"], "-p", db["port"],
            "-U", db["user"], "-d", database, *extra]
    with tempfile.TemporaryFile() as errors:  # a file, so a chatty stderr cannot block pg_dump
        process = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=errors)
        try:
            counter = _Counter(process.stdout)
            s3.upload_fileobj(counter, bucket, key)
            process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
        if process.returncode:
            raise BackupError(f"pg_dump of {database} failed ({process.returncode}): {_last_error(errors)}")
    stored = s3.head_object(Bucket=bucket, Key=key)["ContentLength"]
    if not stored or stored != counter.bytes:
        raise BackupError(f"dump of {database}: sent {counter.bytes} bytes, stored {stored}")
    return stored


def _verify(s3, bucket: str, key: str, database: str) -> None:
    """Read the whole archive back through pg_restore, so a truncated one is caught."""
    body = s3.get_object(Bucket=bucket, Key=key)["Body"]
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            ["pg_restore", "-f", os.devnull], stdin=subprocess.PIPE, stderr=errors
        )
        try:
            while chunk := body.read(1024 * 1024):
                try:
                    process.stdin.write(chunk)
                except OSError:  # pg_restore stopped reading; its exit code says why
                    break
            try:
                process.stdin.close()
            except OSError:
                pass
            process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode:
            raise BackupError(f"stored dump of {database} does not read back: {_last_error(errors)}")


def dump_database(s3, bucket: str, stamp: str, database: str) -> list:
    log.info("database %s: starting", database)
    conn = _connect(database)
    try:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True)
        with conn.cursor() as cur:  # one open transaction holds the snapshot for every part
            cur.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
            cur.execute("SELECT pg_export_snapshot()")
            snapshot = cur.fetchone()[0]
            parts = plan_parts(cur)
        done = []
        for part, extra, pgoptions in parts:
            key = f"db/{stamp}/{database}/{part}"
            size = _dump(s3, bucket, key, database, [f"--snapshot={snapshot}", *extra], pgoptions)
            _verify(s3, bucket, key, database)
            done.append({"part": part, "bytes": size})
        log.info("database %s: %d parts, %d bytes", database, len(done), sum(p["bytes"] for p in done))
        return done
    finally:
        conn.close()


# -- S3 files ---------------------------------------------------------------------------------


def _list(client, bucket: str, prefix: str = ""):
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        yield from page.get("Contents", [])


def _error_code(exc):
    return getattr(exc, "response", {}).get("Error", {}).get("Code")


def _load_index(target, bucket: str, name: str) -> dict:
    """{key: [ETag of the source, ETag of its copy]}. Empty means: copy everything again."""
    try:
        body = target.get_object(Bucket=bucket, Key=f"{INDEX_PREFIX}{name}.json")["Body"].read()
    except Exception as exc:
        if _error_code(exc) in ("NoSuchKey", "NoSuchBucket"):
            return {}
        raise
    try:
        index = json.loads(body)
    except ValueError:
        index = None
    if not isinstance(index, dict):
        log.warning("index of bucket %s is damaged: every file is copied again", name)
        return {}
    return index


def _save_index(target, bucket: str, name: str, index: dict) -> None:
    target.put_object(Bucket=bucket, Key=f"{INDEX_PREFIX}{name}.json", Body=json.dumps(index).encode())


def _copy_bucket(source, target, name: str, bucket: str, stats: dict, execute: bool) -> None:
    main_bucket = os.environ["MINIO_BUCKET"]
    prefix = f"s3/{name}/"
    index = _load_index(target, bucket, name)
    try:
        have = {item["Key"]: item["ETag"] for item in _list(target, bucket, prefix)}
    except Exception as exc:
        if execute or _error_code(exc) != "NoSuchBucket":  # a dry run creates no bucket
            raise
        have = {}
    try:
        for item in _list(source, name):
            key = item["Key"]
            if name == main_bucket and key.startswith(SKIP_MAIN_PREFIXES):
                continue
            # ETags of both sides, not times: a file that changes during its copy, or a run that
            # stops before the index is saved, then always leads to a new copy.
            if index.get(key) == [item["ETag"], have.get(prefix + key)]:
                stats["unchanged"] += 1
                continue
            if execute:
                try:
                    found = source.get_object(Bucket=name, Key=key)
                    extra = {"ContentType": found["ContentType"]} if found.get("ContentType") else {}
                    target.upload_fileobj(found["Body"], bucket, prefix + key, ExtraArgs=extra)
                    copy = target.head_object(Bucket=bucket, Key=prefix + key)
                    index[key] = [found["ETag"], copy["ETag"]]
                except Exception as exc:  # noqa: BLE001
                    if _error_code(exc) == "NoSuchKey":  # deleted since it was listed
                        stats["vanished"] += 1
                    else:
                        stats["failed"] += 1
                        log.warning("bucket %s: one file not copied: %s", name, type(exc).__name__)
                    continue
            stats["copied"] += 1
            stats["bytes"] += item["Size"]
            if execute and stats["copied"] % INDEX_EVERY == 0:
                _save_index(target, bucket, name, index)
    finally:  # keep the progress of a bucket that failed halfway
        if execute and stats["copied"]:
            _save_index(target, bucket, name, index)


def copy_files(source, target, bucket: str, execute: bool) -> dict:
    """Copy new and changed objects of every source bucket. Never deletes."""
    excluded = {bucket, _archive_bucket()}
    result = {}
    for name in sorted(b["Name"] for b in source.list_buckets()["Buckets"]):
        if name in excluded or "tfstate" in name:  # Terraform state holds secrets
            continue
        if name.endswith("-backup"):  # an earlier backup bucket, after a rename
            log.warning("bucket %s is skipped: its name ends in -backup", name)
            continue
        stats = result[name] = {"copied": 0, "bytes": 0, "unchanged": 0, "vanished": 0, "failed": 0}
        try:
            _copy_bucket(source, target, name, bucket, stats, execute)
        except Exception as exc:  # noqa: BLE001
            stats["failed"] += 1
            log.warning("bucket %s not fully copied: %s", name, type(exc).__name__)
    return result


# -- backups already made ---------------------------------------------------------------------


def _stamp_time(text: str):
    try:
        return datetime.strptime(text, STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def latest_success(client, bucket: str):
    """Start time of the newest backup with a manifest, or None."""
    try:
        keys = [item["Key"].split("/") for item in _list(client, bucket, "db/")]
    except Exception as exc:
        if _error_code(exc) == "NoSuchBucket":
            return None
        raise
    times = [_stamp_time(k[1]) for k in keys if len(k) == 3 and k[2] == MANIFEST]
    return max(filter(None, times), default=None)


def last_success():
    """latest_success for the configured backup bucket."""
    return latest_success(make_backup_client(), bucket_name())


def _versions(client, bucket: str, prefix: str) -> dict:
    """{key: versions and delete markers, newest first}."""
    keys = {}
    for page in client.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=prefix):
        for entry in page.get("Versions", []) + page.get("DeleteMarkers", []):
            keys.setdefault(entry["Key"], []).append(entry)
    for entries in keys.values():
        entries.sort(key=lambda e: (e["IsLatest"], e["LastModified"]), reverse=True)
    return keys


def prune(client, bucket: str, retention_days: int, now: datetime) -> int:
    cutoff = now - timedelta(days=retention_days)
    folders, complete = {}, set()
    for key, entries in _versions(client, bucket, "db/").items():
        parts = key.split("/")
        if len(parts) < 3 or not _stamp_time(parts[1]):
            continue
        folders.setdefault(parts[1], []).extend(entries)
        # A current delete marker has no Size.
        if parts[2:] == [MANIFEST] and entries[0]["IsLatest"] and "Size" in entries[0]:
            complete.add(parts[1])
    keep = set(sorted(complete)[-KEEP_COMPLETE:])
    doomed = [
        entry
        for stamp, entries in folders.items()
        if stamp not in keep and _stamp_time(stamp) < cutoff
        for entry in entries
    ]
    # Manifests first: a prune that stops halfway must not leave a "complete" folder with parts gone.
    doomed.sort(key=lambda entry: not entry["Key"].endswith("/" + MANIFEST))
    # A version became noncurrent when the next newer one was written.
    for prefix in ("s3/", INDEX_PREFIX):
        for entries in _versions(client, bucket, prefix).values():
            doomed += [
                old for newer, old in zip(entries, entries[1:])
                if not old["IsLatest"] and newer["LastModified"] < cutoff
            ]
    # One call each: delete_objects needs a request checksum that some S3-compatible servers reject.
    for entry in doomed:
        client.delete_object(Bucket=bucket, Key=entry["Key"], VersionId=entry["VersionId"])
    return len(doomed)


# -- the run ----------------------------------------------------------------------------------


def _ensure_versioned(client, bucket: str) -> None:
    persona_archive._ensure_bucket(client, bucket)
    if client.get_bucket_versioning(Bucket=bucket).get("Status") == "Enabled":
        return
    client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    if client.get_bucket_versioning(Bucket=bucket).get("Status") != "Enabled":
        raise BackupError("versioning of the backup bucket could not be enabled")


def run(source, target, *, execute=False, retention_days=14, now=None) -> dict:
    if retention_days < MIN_RETENTION_DAYS:
        raise BackupError(f"refusing retention-days < {MIN_RETENTION_DAYS}")
    _check_target()
    bucket = bucket_name()
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime(STAMP)
    result = {"execute": execute, "stamp": stamp, "databases": database_names()}
    if execute:
        _ensure_versioned(target, bucket)
        result["databases"] = {db: dump_database(target, bucket, stamp, db) for db in database_names()}
    result["s3"] = copy_files(source, target, bucket, execute)
    failed = sum(s["failed"] for s in result["s3"].values())
    if failed:
        raise BackupError(f"{failed} S3 files or buckets failed; no manifest written, nothing pruned")
    if execute:
        result["finished"] = datetime.now(timezone.utc).isoformat()
        target.put_object(Bucket=bucket, Key=f"db/{stamp}/{MANIFEST}", Body=json.dumps(result).encode())
        result["pruned"] = prune(target, bucket, retention_days, now)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m maintenance.backup",
        description="Back up the databases and S3 files. Dry run by default.",
    )
    parser.add_argument("--retention-days", type=int, default=14)
    parser.add_argument("--execute", action="store_true", help="really back up, then prune")
    args = parser.parse_args(argv)
    if args.retention_days < MIN_RETENTION_DAYS:
        parser.error(f"--retention-days must be at least {MIN_RETENTION_DAYS}")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        target = make_backup_client()
        if _same_region():
            log.warning("backup is in the same region as the source: does not survive losing the region")
        result = run(
            s3_lifecycle.make_client(), target,
            execute=args.execute, retention_days=args.retention_days,
        )
    except Exception as exc:
        # Driver and S3 messages can carry hosts or row values: log codes only.
        code = getattr(exc, "pgcode", None) or _error_code(exc)
        detail = str(exc) if isinstance(exc, BackupError) else f"code={code}"
        log.error("backup failed: %s %s", type(exc).__name__, detail)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
