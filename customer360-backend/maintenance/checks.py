"""Storage check: database size, S3 size, daily growth and freshness of the maintenance jobs.

The *_problems functions are pure and return [(level, message)]; run_storage_check gathers the
numbers and sends at most one alert.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

from dagster import DagsterRunStatus, RunsFilter
from dagster._core.definitions.run_request import InstigatorType
from dagster._core.scheduler.instigation import InstigatorStatus

from maintenance import alerts, backup, s3_lifecycle

log = logging.getLogger("maintenance.checks")

GB = 1024**3
MB = 1024**2
SNAPSHOT_PREFIX = "metrics/storage/"
STAMP = "%Y%m%dT%H%M%SZ"
MIN_SNAPSHOT_AGE = timedelta(hours=20)
FRESH_HOURS = 26
# schedule name -> job name
SCHEDULED_JOBS = {
    "dagster_cleanup_schedule": "dagster_cleanup_job",
    "persona_archive_schedule": "persona_archive_job",
    "s3_db_backup_schedule": "s3_db_backup_job",
}


def database_problems(total_bytes, volume_gb):
    pct = 100.0 * total_bytes / GB / volume_gb
    level = "critical" if pct >= 90 else "warning" if pct >= 70 else None
    if not level:
        return []
    return [(level, f"databases use {total_bytes / GB:.1f} GB of the {volume_gb:g} GB volume ({pct:.0f}%)")]


def mb_per_day(old_bytes, new_bytes, elapsed: timedelta):
    return (new_bytes - old_bytes) / MB / (elapsed / timedelta(days=1))


def growth_problems(old, new, elapsed, limit_mb, ignore=()):
    """`old` and `new` are snapshots; a value that could not be measured (None) is skipped."""
    pairs = []
    if old.get("database_bytes") is not None and new["database_bytes"] is not None:
        pairs.append(("database", old["database_bytes"], new["database_bytes"]))
    if old.get("buckets") is not None and new["buckets"] is not None:
        # A bucket unreadable last time would look like pure growth now.
        names = [n for n in new["buckets"] if n not in old.get("unreadable", []) and n not in ignore]
        pairs.append(
            (
                "S3",
                sum(old["buckets"].get(n, {}).get("bytes", 0) for n in names),
                sum(new["buckets"][n]["bytes"] for n in names),
            )
        )
    problems = []
    for name, before, after in pairs:
        rate = mb_per_day(before, after, elapsed)
        if rate > limit_mb:
            problems.append(("warning", f"{name} grew {rate:.0f} MB/day (limit {limit_mb:g})"))
    return problems


def freshness_problems(now_ts, jobs):
    """`jobs`: (job name, schedule on since (timestamp) or None if off, had a recent success)."""
    return [
        ("warning", f"{name}: no successful run in the last {FRESH_HOURS} hours")
        for name, on_since, succeeded in jobs
        if on_since is not None and now_ts - on_since > FRESH_HOURS * 3600 and not succeeded
    ]


def _database_bytes():
    import psycopg2

    conn = psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=os.environ.get("DB_PORT", "5432"),
        dbname="postgres",
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=15,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("select datname, pg_database_size(datname) from pg_database")
            return sum(size for _, size in cur.fetchall())
    finally:
        conn.close()


def _bucket_sizes(s3):
    """(sizes by bucket, unreadable bucket names)."""
    sizes, unreadable = {}, []
    for bucket in s3.list_buckets()["Buckets"]:
        name = bucket["Name"]
        try:
            total = count = 0
            for page in s3.get_paginator("list_objects_v2").paginate(Bucket=name):
                for item in page.get("Contents", []):
                    total += item["Size"]
                    count += 1
            sizes[name] = {"bytes": total, "objects": count}
        except Exception as exc:  # noqa: BLE001
            log.warning("bucket %s cannot be read: %s", name, type(exc).__name__)
            unreadable.append(name)
    return sizes, unreadable


def _old_snapshot(s3, bucket, now):
    """(snapshot, time taken) of the newest one at least 20 hours old, else None."""
    best = None
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=SNAPSHOT_PREFIX):
        for item in page.get("Contents", []):
            try:
                name = item["Key"][len(SNAPSHOT_PREFIX) :]
                taken = datetime.strptime(name, STAMP + ".json").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if now - taken >= MIN_SNAPSHOT_AGE and (best is None or taken > best[0]):
                best = (taken, item["Key"])
    if best is None:
        return None
    return json.loads(s3.get_object(Bucket=bucket, Key=best[1])["Body"].read()), best[0]


def _job_states(instance, now, last_backup):
    states = instance.all_instigator_state(instigator_type=InstigatorType.SCHEDULE)
    jobs = []
    for schedule, job_name in SCHEDULED_JOBS.items():
        on_since = [
            s.instigator_data.start_timestamp
            for s in states
            if s.instigator_name == schedule
            and s.status == InstigatorStatus.RUNNING
            and s.instigator_data.start_timestamp
        ]
        since = now - timedelta(hours=FRESH_HOURS)
        if not on_since:
            succeeded = False
        elif job_name == "s3_db_backup_job":  # a manual dry run is a successful run, not a backup
            last = last_backup()
            succeeded = bool(last) and last > since
        else:
            succeeded = bool(
                instance.get_runs(
                    RunsFilter(job_name=job_name, statuses=[DagsterRunStatus.SUCCESS], updated_after=since),
                    limit=1,
                )
            )
        jobs.append((job_name, min(on_since) if on_since else None, succeeded))
    return jobs


def run_storage_check(
    instance, *, s3=None, database_bytes=_database_bytes, now=None, send=alerts.send,
    last_backup=backup.last_success,
):
    """Measure, snapshot, and send one alert if anything is wrong. Returns what was found."""
    now = now or datetime.now(timezone.utc)
    volume_gb = float(os.environ.get("DB_VOLUME_GB") or 30)
    limit_mb = float(os.environ.get("STORAGE_GROWTH_ALERT_MB_PER_DAY") or 200)
    main_bucket = os.environ.get("MINIO_BUCKET")
    problems, notes = [], []

    def failed(what, exc):
        log.warning("%s failed: %s", what, type(exc).__name__)
        problems.append(("warning", f"{what} failed ({type(exc).__name__})"))

    snapshot = {"database_bytes": None, "buckets": None, "unreadable": []}
    try:
        snapshot["database_bytes"] = int(database_bytes())
        problems += database_problems(snapshot["database_bytes"], volume_gb)
    except Exception as exc:  # noqa: BLE001
        failed("database size check", exc)

    try:
        s3 = s3 or s3_lifecycle.make_client()
        snapshot["buckets"], snapshot["unreadable"] = _bucket_sizes(s3)
        problems += [("warning", f"bucket {n} cannot be read") for n in snapshot["unreadable"]]
    except Exception as exc:  # noqa: BLE001
        failed("S3 size check", exc)

    if not main_bucket or s3 is None:
        problems.append(("warning", "growth not checked: no S3 client or MINIO_BUCKET"))
    else:
        try:  # read before writing the new one
            old = _old_snapshot(s3, main_bucket, now)
            if old:  # a dump every night is not growth worth an alert
                ignore = {backup.bucket_name()}
                problems += growth_problems(old[0], snapshot, now - old[1], limit_mb, ignore)
            else:
                notes.append("no snapshot at least 20 hours old yet: growth not checked")
        except Exception as exc:  # noqa: BLE001
            failed("growth check", exc)
        try:
            s3.put_object(
                Bucket=main_bucket,
                Key=f"{SNAPSHOT_PREFIX}{now.strftime(STAMP)}.json",
                Body=json.dumps(snapshot).encode(),
            )
        except Exception as exc:  # noqa: BLE001
            failed("snapshot write", exc)

    try:
        problems += freshness_problems(now.timestamp(), _job_states(instance, now, last_backup))
    except Exception as exc:  # noqa: BLE001
        failed("job freshness check", exc)

    if problems:
        level = "critical" if any(lv == "critical" for lv, _ in problems) else "warning"
        send(level, "Storage check", "\n".join(f"- {message}" for _, message in problems))
    return {"snapshot": snapshot, "problems": problems, "notes": notes}
