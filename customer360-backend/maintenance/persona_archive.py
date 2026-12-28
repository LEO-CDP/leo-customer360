"""Archive old persona versions to S3, then delete them from Postgres.

Selected: versions older than the retention that are not active and are not any
profile's current persona. Dry run unless --execute. Each batch is one
transaction: lock, export four gzipped CSVs, upload, download again, compare
content and row counts, and only then delete (the child rows cascade).

Objects: personas/tenant_id=<id>/dt=<YYYY-MM-DD>/<batch>/<table>.csv.gz

To bring a batch back, in one transaction per batch:
  1. SELECT set_config('app.tenant_id', '<tenant id>', true);
  2. COPY FROM is refused on tables with row-level security, so for
     cdp_customer_personas first load the file into a temp table:
       CREATE TEMP TABLE r (LIKE customer360.cdp_customer_personas) ON COMMIT DROP;
       \\copy r (<columns from the CSV header>) FROM 'file.csv' WITH (FORMAT csv, HEADER)
       INSERT INTO customer360.cdp_customer_personas SELECT * FROM r ON CONFLICT DO NOTHING;
  3. Then \\copy cdp_persona_features, cdp_persona_score_details and
     cdp_persona_history (no row-level security) straight into their tables,
     with the header's column list.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import logging
import os
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone

from maintenance import s3_lifecycle

log = logging.getLogger("maintenance.persona_archive")

PARENT = "cdp_customer_personas"
TABLES = (PARENT, "cdp_persona_features", "cdp_persona_score_details", "cdp_persona_history")
SPOOL_BYTES = 8 * 1024 * 1024

# Long free-text columns exceed the csv module's 128 KiB default.
csv.field_size_limit(2**31 - 1)

SET_TENANT = "SELECT set_config('app.tenant_id', %s, true)"

# Shared by the dry-run count, the batch selection and the DELETE.
NOT_IN_USE = """p.is_active IS NOT TRUE
   AND NOT EXISTS (SELECT 1 FROM customer360.cdp_master_profiles m
                    WHERE m.current_persona_id = p.persona_id)"""
ELIGIBLE = f"""p.tenant_id = %(tenant)s
   AND p.computed_at < now() - make_interval(days => %(days)s)
   AND {NOT_IN_USE}"""

COUNT_ELIGIBLE = f"""SELECT count(*), min(p.computed_at)
  FROM customer360.{PARENT} p WHERE {ELIGIBLE}"""
CREATE_BATCH = "CREATE TEMP TABLE persona_archive_batch (persona_id uuid PRIMARY KEY) ON COMMIT DROP"
FILL_BATCH = f"""INSERT INTO persona_archive_batch
SELECT p.persona_id FROM customer360.{PARENT} p WHERE {ELIGIBLE}
 LIMIT %(batch)s FOR UPDATE SKIP LOCKED"""
DELETE_BATCH = f"""DELETE FROM customer360.{PARENT} p
 WHERE p.tenant_id = %(tenant)s
   AND p.persona_id IN (SELECT persona_id FROM persona_archive_batch)
   AND {NOT_IN_USE}"""


class ArchiveError(RuntimeError):
    """A safety check failed. The message holds only table names and counts."""


def _short(tenant_id: str) -> str:
    return "..." + tenant_id[-8:]


def _rows_of(table: str) -> str:
    return (
        f"FROM customer360.{table} "
        "WHERE persona_id IN (SELECT persona_id FROM persona_archive_batch)"
    )


def count_csv_records(binary_file) -> int:
    """Data records in a gzipped CSV with a header line; values may hold newlines."""
    with gzip.GzipFile(fileobj=binary_file, mode="rb") as unzipped:
        text = io.TextIOWrapper(unzipped, encoding="utf-8", newline="")
        # strict: a file cut off inside a quoted value raises instead of counting.
        return sum(1 for _ in csv.reader(text, strict=True)) - 1


def _sha256(stream) -> str:
    digest = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def _ensure_bucket(s3, bucket: str) -> None:
    try:
        s3.head_bucket(Bucket=bucket)
    except Exception as exc:
        code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if code not in ("404", "NoSuchBucket"):
            raise
        s3.create_bucket(Bucket=bucket)


def _export_and_verify(cur, s3, bucket: str, prefix: str) -> None:
    for table in TABLES:
        key = f"{prefix}/{table}.csv.gz"
        with tempfile.SpooledTemporaryFile(max_size=SPOOL_BYTES) as spool:
            with gzip.GzipFile(fileobj=spool, mode="wb") as zipped:
                cur.copy_expert(
                    f"COPY (SELECT * {_rows_of(table)}) TO STDOUT WITH (FORMAT csv, HEADER)", zipped
                )
            spool.seek(0)
            sent = _sha256(spool)
            spool.seek(0)
            archived = count_csv_records(spool)
            spool.seek(0)
            s3.put_object(Bucket=bucket, Key=key, Body=spool)

        if _sha256(s3.get_object(Bucket=bucket, Key=key)["Body"]) != sent:
            raise ArchiveError(f"{table}: the stored file differs from the export; nothing deleted")
        cur.execute(f"SELECT count(*) {_rows_of(table)}")
        expected = cur.fetchone()[0]
        if archived != expected:
            raise ArchiveError(
                f"{table}: archive has {archived} rows, database has {expected}; nothing deleted"
            )


def _archive_batch(conn, s3, bucket: str, tenant_id: str, retention_days: int, batch_size: int) -> int:
    """One transaction. Returns the number of versions deleted (0 = none left)."""
    params = {"tenant": tenant_id, "days": retention_days, "batch": batch_size}
    try:
        with conn.cursor() as cur:
            cur.execute(SET_TENANT, (tenant_id,))
            cur.execute(CREATE_BATCH)
            cur.execute(FILL_BATCH, params)
            picked = cur.rowcount
            if picked:
                cur.execute("ANALYZE persona_archive_batch")
                day = datetime.now(timezone.utc).date().isoformat()
                prefix = f"personas/tenant_id={tenant_id}/dt={day}/{uuid.uuid4()}"
                _export_and_verify(cur, s3, bucket, prefix)
                cur.execute(DELETE_BATCH, params)
                if cur.rowcount != picked:
                    raise ArchiveError(
                        f"DELETE matched {cur.rowcount} rows, batch has {picked}; rolled back"
                    )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return picked


def _vacuum(conn, full: bool) -> list:
    """Returns server warnings: VACUUM skips tables we do not own without failing."""
    options = "FULL, ANALYZE" if full else "ANALYZE"
    conn.autocommit = True
    try:
        del conn.notices[:]
        with conn.cursor() as cur:
            for table in TABLES:
                cur.execute(f"VACUUM ({options}) customer360.{table}")
        return [n.strip() for n in conn.notices if "WARNING" in n]
    finally:
        conn.autocommit = False


def archive(
    conn,
    s3,
    bucket,
    *,
    retention_days: int = 30,
    batch_size: int = 5000,
    max_minutes: float = 120,
    execute: bool = False,
    vacuum_full: bool = False,
) -> dict:
    """Archive and delete old persona versions for every tenant.

    `conn` is a psycopg2 connection with no open transaction; `s3` is a boto3 S3
    client (unused in a dry run).
    """
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    if vacuum_full and not execute:
        raise ValueError("vacuum_full needs execute")

    deadline = time.monotonic() + max_minutes * 60
    conn.autocommit = False
    conn.set_client_encoding("UTF8")
    with conn.cursor() as cur:
        cur.execute("SELECT tenant_id FROM customer360.sys_tenant ORDER BY tenant_id")
        tenants = [str(row[0]) for row in cur.fetchall()]
    conn.commit()

    result = {"execute": execute, "retention_days": retention_days, "tenants": []}
    if not execute:
        for tenant_id in tenants:
            with conn.cursor() as cur:
                cur.execute(SET_TENANT, (tenant_id,))
                cur.execute(COUNT_ELIGIBLE, {"tenant": tenant_id, "days": retention_days})
                eligible, oldest = cur.fetchone()
            conn.rollback()
            result["tenants"].append(
                {
                    "tenant": _short(tenant_id),
                    "eligible": eligible,
                    "oldest": oldest.isoformat() if oldest else None,
                }
            )
        result["eligible"] = sum(t["eligible"] for t in result["tenants"])
        return result

    _ensure_bucket(s3, bucket)
    deleted_total = 0
    stopped = False
    for tenant_id in tenants:
        deleted = 0
        while not stopped:
            if time.monotonic() >= deadline:
                stopped = True
                break
            count = _archive_batch(conn, s3, bucket, tenant_id, retention_days, batch_size)
            if not count:
                break
            deleted += count
            log.info("tenant %s: archived and deleted %d versions", _short(tenant_id), count)
        result["tenants"].append({"tenant": _short(tenant_id), "deleted": deleted})
        deleted_total += deleted

    result["deleted"] = deleted_total
    result["stopped_by_time_limit"] = stopped
    # --vacuum-full also runs when nothing was left, to reclaim space after earlier runs.
    if deleted_total or vacuum_full:
        result["vacuum_warnings"] = _vacuum(conn, vacuum_full)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m maintenance.persona_archive",
        description="Archive old persona versions to S3 and delete them. Dry run by default.",
    )
    parser.add_argument("--retention-days", type=int, default=30)
    parser.add_argument("--batch-size", type=int, default=5000)
    parser.add_argument("--max-minutes", type=float, default=120)
    parser.add_argument("--execute", action="store_true", help="upload, delete and vacuum")
    parser.add_argument(
        "--vacuum-full",
        action="store_true",
        help="with --execute: VACUUM FULL, which LOCKS the four persona tables (no reads or "
        "writes) until done and needs free disk for a copy of each",
    )
    args = parser.parse_args(argv)
    if args.retention_days < 1 or args.batch_size < 1:
        parser.error("--retention-days and --batch-size must be at least 1")
    if args.vacuum_full and not args.execute:
        parser.error("--vacuum-full is only valid with --execute")

    bucket = os.environ.get("PERSONA_ARCHIVE_BUCKET")
    if not bucket and os.environ.get("MINIO_BUCKET"):
        bucket = f"{os.environ['MINIO_BUCKET']}-archive"
    if args.execute and not bucket:
        parser.error("set PERSONA_ARCHIVE_BUCKET (or MINIO_BUCKET) before --execute")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        import psycopg2

        conn = psycopg2.connect(
            host=os.environ.get("DB_HOST", "127.0.0.1"),
            port=os.environ.get("DB_PORT", "5432"),
            dbname=os.environ.get("DB_NAME", "customer360"),
            user=os.environ.get("DB_USER", "postgres"),
            password=os.environ.get("DB_PASSWORD", ""),
            application_name="persona_archive",
        )
        try:
            result = archive(
                conn,
                s3_lifecycle.make_client() if args.execute else None,
                bucket,
                retention_days=args.retention_days,
                batch_size=args.batch_size,
                max_minutes=args.max_minutes,
                execute=args.execute,
                vacuum_full=args.vacuum_full,
            )
        finally:
            conn.close()
    except Exception as exc:
        # Driver and S3 messages can carry row values, tenant ids or hosts: log codes only.
        code = getattr(exc, "pgcode", None) or getattr(exc, "response", {}).get("Error", {}).get("Code")
        detail = str(exc) if isinstance(exc, ArchiveError) else f"code={code}"
        log.error("persona archive failed: %s %s", type(exc).__name__, detail)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
